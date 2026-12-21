# -*- coding: utf-8 -*-
"""Mapa visual del flujo de un proyecto Python."""

import ast
import json
import os
import pathlib
import tempfile
import webbrowser


_api = None


def _dotted_name(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _unparse(node, limit=100):
    try:
        text = ast.unparse(node).replace("\n", " ")
    except Exception:
        text = type(node).__name__
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _calls_in(node):
    calls = []
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, ast.Call):
            name = _dotted_name(current.func)
            if name and name not in calls:
                calls.append(name)
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef,
                                ast.ClassDef, ast.Lambda)) and current is not node:
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(current))))
    return calls


def _simple_line(node):
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        return "Llamar a " + _dotted_name(node.value.func)
    if isinstance(node, ast.Return):
        return "Devolver " + _unparse(node.value) if node.value else "Devolver"
    if isinstance(node, ast.Raise):
        return "Lanzar excepción: " + _unparse(node.exc) if node.exc else "Relanzar excepción"
    if isinstance(node, ast.Break):
        return "Salir del bucle (break)"
    if isinstance(node, ast.Continue):
        return "Siguiente iteración (continue)"
    if isinstance(node, ast.Pass):
        return "Sin operación (pass)"
    if isinstance(node, ast.Assign):
        targets = ", ".join(_unparse(target, 35) for target in node.targets)
        return "Asignar: " + targets + " = " + _unparse(node.value, 55)
    if isinstance(node, ast.AnnAssign):
        return "Asignar: " + _unparse(node.target, 40) + " = " + _unparse(node.value, 55)
    if isinstance(node, ast.AugAssign):
        return "Actualizar: " + _unparse(node, 90)
    return _unparse(node, 90)


def _flow_sequence(statements):
    """Convierte sentencias en pasos ordenados y bloques de control anidados."""
    result = []
    pending = []

    def flush():
        if pending:
            result.append({"type": "actions", "lines": list(pending)})
            pending.clear()

    for statement in statements:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant) and isinstance(statement.value.value, str):
            continue  # docstring
        item = None
        if isinstance(statement, ast.If):
            item = {"type": "branch", "label": _unparse(statement.test),
                    "calls": _calls_in(statement.test),
                    "yes": _flow_sequence(statement.body),
                    "no": _flow_sequence(statement.orelse)}
        elif isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
            if isinstance(statement, ast.While):
                label = "Mientras " + _unparse(statement.test)
            else:
                label = "Por cada " + _unparse(statement.target) + " en " + _unparse(statement.iter)
            item = {"type": "loop", "label": label,
                    "calls": _calls_in(
                        statement.test if isinstance(statement, ast.While)
                        else statement.iter),
                    "body": _flow_sequence(statement.body),
                    "else": _flow_sequence(statement.orelse)}
        elif isinstance(statement, (ast.With, ast.AsyncWith)):
            label = ", ".join(_unparse(part.context_expr) for part in statement.items)
            item = {"type": "scope", "label": "Abrir contexto: " + label,
                    "calls": list(dict.fromkeys(call for part in statement.items
                                                 for call in _calls_in(part.context_expr))),
                    "body": _flow_sequence(statement.body)}
        elif isinstance(statement, ast.Try):
            handlers = [{"label": "except " + (_unparse(handler.type) if handler.type else "cualquier excepción"),
                         "flow": _flow_sequence(handler.body)} for handler in statement.handlers]
            item = {"type": "try", "body": _flow_sequence(statement.body),
                    "handlers": handlers, "else": _flow_sequence(statement.orelse),
                    "final": _flow_sequence(statement.finalbody)}
        elif hasattr(ast, "Match") and isinstance(statement, ast.Match):
            cases = [{"label": "Caso " + _unparse(case.pattern),
                      "flow": _flow_sequence(case.body)} for case in statement.cases]
            item = {"type": "cases", "label": _unparse(statement.subject),
                    "calls": _calls_in(statement.subject), "cases": cases}
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        else:
            pending.append({"text": _simple_line(statement), "calls": _calls_in(statement),
                            "line": getattr(statement, "lineno", 0)})
            if len(pending) < 3:
                continue
        flush()
        if item is not None:
            result.append(item)
    flush()
    return result


def _is_main_guard(node):
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    test = node.test
    return (
        len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
        and isinstance(test.left, ast.Name) and test.left.id == "__name__"
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def _build_map(project):
    files = []
    processes = []
    by_name = {}

    for analyzed in sorted(project.files, key=lambda item: item.relpath.lower()):
        file_data = {"path": analyzed.relpath, "imports": sorted(analyzed.imports),
                     "processIds": [], "error": analyzed.error}
        files.append(file_data)
        if analyzed.error:
            continue
        try:
            with open(analyzed.path, "r", encoding="utf-8", errors="replace") as src:
                tree = ast.parse(src.read(), filename=analyzed.path)
        except (OSError, SyntaxError):
            continue

        def add_process(name, kind, lineno, body):
            process_id = "p{}".format(len(processes))
            data = {
                "id": process_id, "file": analyzed.relpath, "name": name,
                "kind": kind, "line": lineno, "flow": _flow_sequence(body),
                "calls": list(dict.fromkeys(call for node in body for call in _calls_in(node))),
                "targets": {},
            }
            processes.append(data)
            file_data["processIds"].append(process_id)
            for key in {name.split(".")[-1], name}:
                by_name.setdefault(key, []).append(data)

        def visit_definitions(body, parent=""):
            module_statements = []
            for statement in body:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = (parent + "." if parent else "") + statement.name
                    kind = "async def" if isinstance(statement, ast.AsyncFunctionDef) else "def"
                    add_process(name, kind, statement.lineno, statement.body)
                elif isinstance(statement, ast.ClassDef):
                    visit_definitions(statement.body, statement.name)
                elif _is_main_guard(statement) and not parent:
                    add_process("__main__", "entrada", statement.lineno, statement.body)
                elif not isinstance(statement, (ast.Import, ast.ImportFrom)):
                    module_statements.append(statement)
            if not parent and module_statements:
                add_process("Inicialización del módulo", "inicio", 1, module_statements)

        visit_definitions(tree.body)

    # Enlaza llamadas a definiciones locales solo cuando el destino es claro.
    for process in processes:
        for call in process["calls"]:
            candidates = by_name.get(call, [])
            if not candidates:
                candidates = by_name.get(call.split(".")[-1], [])
            same_file = [target for target in candidates if target["file"] == process["file"]]
            if len(same_file) == 1:
                target = same_file[0]
            elif len(candidates) == 1:
                target = candidates[0]
            else:
                continue
            process["targets"][call] = target["id"]

    return {"root": project.root, "files": files, "processes": processes,
            "errors": project.errors}


_HTML = r'''<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mapa del proyecto</title>
<style>
:root{color-scheme:dark;--bg:#101820;--panel:#172630;--card:#203541;--ink:#e7f0ef;--muted:#9bb0b5;--line:#38545e;--accent:#70dfbd;--loop:#f5c46b;--branch:#95b9ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 "Segoe UI",sans-serif}button,input{font:inherit}
header{padding:15px 20px;border-bottom:1px solid var(--line);background:#121e27}h1{margin:0;font-size:20px}#root{margin:2px 0 0;color:var(--muted);font-size:13px;overflow-wrap:anywhere}
.layout{display:grid;grid-template-columns:300px minmax(0,1fr);min-height:calc(100vh - 70px)}aside{padding:14px;border-right:1px solid var(--line);background:#14212a;max-height:calc(100vh - 70px);overflow:auto;position:sticky;top:0}
aside input{width:100%;padding:8px 10px;border:1px solid #405b65;border-radius:7px;background:var(--bg);color:var(--ink);margin-bottom:12px}.nav-file{margin-bottom:14px}.nav-title,.process-link,.back{width:100%;text-align:left;border:0;background:none;color:var(--ink);cursor:pointer}.nav-title{padding:6px 5px;color:var(--accent);font-weight:650;overflow-wrap:anywhere}.process-link{padding:5px 8px 5px 14px;color:#b8c8ca;font-size:13px;border-left:1px solid #405b65}.process-link:hover,.process-link.active{color:var(--ink);background:#233640;border-left:2px solid var(--accent)}
main{min-width:0;padding:24px clamp(16px,4vw,48px);max-width:1180px;width:100%;margin:0 auto}.eyebrow{color:var(--accent);font-size:12px;text-transform:uppercase;letter-spacing:.12em}.page-title{margin:4px 0 3px;font-size:24px;overflow-wrap:anywhere}.subtle{color:var(--muted)}.crumbs{display:flex;align-items:center;gap:8px;margin-bottom:20px;color:var(--muted);font-size:13px}.back{width:auto;padding:0;color:var(--accent)}
.stats{display:flex;gap:10px;flex-wrap:wrap;margin:20px 0}.stat{padding:10px 13px;border:1px solid var(--line);border-radius:8px;background:var(--panel)}.stat b{color:var(--accent);font-size:18px;margin-right:5px}
.file-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:12px}.file-card,.process-card{padding:14px;border:1px solid var(--line);border-radius:9px;background:var(--panel)}.file-card h3,.process-card h3{margin:0 0 4px;font-size:15px;overflow-wrap:anywhere}.file-card p,.process-card p{margin:4px 0;color:var(--muted);font-size:13px}.open-file,.open-process{margin-top:9px;padding:6px 10px;border:1px solid #496872;border-radius:6px;background:#203541;color:var(--ink);cursor:pointer}.open-file:hover,.open-process:hover{border-color:var(--accent)}
.chips{display:flex;gap:5px;flex-wrap:wrap;margin-top:8px}.chip{padding:2px 7px;border-radius:99px;background:#293f49;color:#b9cbca;font:12px ui-monospace,monospace}
.flow{max-width:880px;margin:20px auto}.sequence{display:flex;flex-direction:column;align-items:center;gap:0}.flow-item{width:min(100%,680px);display:flex;flex-direction:column;align-items:center}.down{height:28px;display:grid;place-items:center;color:#71909a;font-size:20px;line-height:1}.action{width:min(100%,600px);padding:12px 15px;border:1px solid #45636d;border-left:4px solid var(--accent);border-radius:8px;background:var(--card)}.action-title{margin:0 0 6px;color:var(--muted);font-size:11px;letter-spacing:.08em;text-transform:uppercase}.action-line{padding:3px 0;overflow-wrap:anywhere}.action-line+.action-line{border-top:1px solid #344d56}.line-no{display:inline-block;min-width:38px;color:#81989e;font:12px ui-monospace,monospace}.call-link{display:block;margin:4px 0 2px 38px;padding:0;border:0;background:none;color:var(--accent);font-size:12px;text-align:left;cursor:pointer}.call-link:hover{text-decoration:underline}
.control{width:min(100%,740px);padding:12px;border:1px solid var(--line);border-radius:10px;background:#172630}.control-title{margin:0 0 4px;font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}.decision{width:fit-content;max-width:100%;margin:0 auto 12px;padding:9px 16px;border:2px solid var(--branch);border-radius:8px;background:#1a2c3b;text-align:center;overflow-wrap:anywhere}.decision b{display:block;color:var(--branch);font-size:10px;letter-spacing:.1em;text-transform:uppercase}.lanes{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.lane{min-width:0;padding:10px;border:1px solid #384f59;border-radius:8px;background:#14212a}.lane-label{display:block;margin-bottom:7px;color:var(--accent);font-size:12px;font-weight:650}.lane .sequence{align-items:stretch}.lane .flow-item{width:100%}.lane .action{width:100%;padding:9px 10px}.lane .control{width:100%}
.loop{border:2px dashed #9d7c3b;background:#282719}.loop .control-title{color:var(--loop)}.loop .decision{border-color:var(--loop);background:#312c1b}.loop .decision b{color:var(--loop)}.loop-body{padding:10px;border:1px solid #76683d;border-radius:8px;background:#211f18}.repeat-note{margin:9px 0 0;color:var(--loop);text-align:center;font-size:12px}.exit-note{margin:7px 0 0;color:var(--muted);text-align:center;font-size:12px}
.empty{padding:14px;border:1px dashed #49616a;border-radius:8px;color:var(--muted);text-align:center}.errors{margin-top:24px;padding:12px;border:1px solid #76504c;border-radius:8px;color:#f0b4a9}.errors li{margin-top:5px}
@media(max-width:760px){.layout{grid-template-columns:1fr}aside{position:static;max-height:230px;border-right:0;border-bottom:1px solid var(--line)}main{padding:18px}.lanes{grid-template-columns:1fr}.page-title{font-size:21px}}
</style></head><body>
<header><h1>Mapa de procesos</h1><p id="root"></p></header>
<div class="layout"><aside><input id="filter" type="search" placeholder="Buscar fichero o función"><nav id="nav"></nav></aside><main id="main"></main></div>
<script id="map-data" type="application/json">__DATA__</script>
<script>
const data=JSON.parse(document.getElementById('map-data').textContent),main=document.getElementById('main'),nav=document.getElementById('nav'),processById=new Map(),fileByPath=new Map();let activeProcess=null;
for(const file of data.files)fileByPath.set(file.path,file);for(const process of data.processes)processById.set(process.id,process);
document.getElementById('root').textContent=data.root;
function el(tag,cls,text){const node=document.createElement(tag);if(cls)node.className=cls;if(text!==undefined)node.textContent=text;return node}
function button(cls,text,action){const node=el('button',cls,text);node.type='button';node.addEventListener('click',action);return node}
function chips(parent,values){const row=el('div','chips');for(const value of values){row.append(el('span','chip',value))}parent.append(row)}
function buildNav(){nav.replaceChildren();for(const file of data.files){const group=el('section','nav-file'),title=button('nav-title',file.path,()=>showFile(file.path));group.append(title);for(const id of file.processIds){const process=processById.get(id);const link=button('process-link',process.name,()=>showProcess(id));link.dataset.search=(file.path+' '+process.name).toLowerCase();link.dataset.id=id;group.append(link)}nav.append(group)}}
function showOverview(){main.replaceChildren();main.append(el('div','eyebrow','Proyecto completo'),el('h2','page-title','Ficheros y procesos'),el('p','subtle','Selecciona un fichero y después un proceso para seguir su flujo paso a paso. Las flechas solo aparecen dentro de cada proceso, no cruzan el mapa.'));
const stats=el('div','stats');stats.append(stat(data.files.length,'ficheros'),stat(data.processes.length,'procesos'),stat(data.errors.length,'errores de análisis'));main.append(stats);
const grid=el('div','file-grid');for(const file of data.files){const card=el('article','file-card');card.append(el('h3','',file.path),el('p','',file.processIds.length+' procesos detectados'));if(file.imports.length)chips(card,file.imports.slice(0,6).concat(file.imports.length>6?['+'+(file.imports.length-6)]:[]));card.append(button('open-file','Ver procesos',()=>showFile(file.path)));grid.append(card)}main.append(grid);showErrors()}
function stat(number,label){const box=el('div','stat');box.append(el('b','',String(number)),document.createTextNode(label));return box}
function crumbs(items){const row=el('div','crumbs');row.append(button('back','Vista general',showOverview));for(const [label,action] of items){row.append(document.createTextNode(' / '));if(action)row.append(button('back',label,action));else row.append(document.createTextNode(label))}main.append(row)}
function showFile(path){const file=fileByPath.get(path);if(!file)return;main.replaceChildren();crumbs([[path,null]]);main.append(el('div','eyebrow','Fichero'),el('h2','page-title',path),el('p','subtle',file.processIds.length+' procesos · imports analizados a continuación'));
if(file.imports.length)chips(main,file.imports.slice(0,12).concat(file.imports.length>12?['+'+(file.imports.length-12)]:[]));else main.append(el('p','subtle','Sin imports detectados.'));
const grid=el('div','file-grid');for(const id of file.processIds){const process=processById.get(id),card=el('article','process-card');card.append(el('h3','',process.name),el('p','',process.kind+' · línea '+process.line),button('open-process','Seguir flujo',()=>showProcess(id)));grid.append(card)}if(!file.processIds.length)grid.append(el('div','empty','No se detectaron procesos ejecutables en este fichero.'));main.append(grid);showErrors()}
function renderSequence(parent,items){if(!items.length){parent.append(el('div','empty','Continúa al siguiente paso.'));return}items.forEach((item,index)=>{parent.append(renderItem(item));if(index<items.length-1)parent.append(el('div','down','↓'))})}
function lane(label,flow){const box=el('div','lane');box.append(el('span','lane-label',label));renderSequence(box,flow);return box}
function renderItem(item){
if(item.type==='actions'){const box=el('div','action');box.append(el('div','action-title',item.lines.length===1?'Paso':'Pasos en orden'));for(const line of item.lines){const row=el('div','action-line');row.append(el('span','line-no','L'+line.line),document.createTextNode(line.text));box.append(row);appendCallLinks(box,line.calls)}return box}
if(item.type==='branch'){const box=el('section','control');box.append(el('div','control-title','Decisión'),decision(item.label,'CONDICIÓN',item.calls));const lanes=el('div','lanes');lanes.append(lane('Sí · se cumple',item.yes),lane('No · no se cumple',item.no));box.append(lanes);return box}
if(item.type==='loop'){const box=el('section','control loop');box.append(el('div','control-title','Bucle'),decision(item.label,'¿condición?',item.calls));const body=el('div','loop-body');renderSequence(body,item.body);box.append(body,el('div','repeat-note','↶ Fin de vuelta: volver a evaluar la condición'));if(item.else.length){box.append(el('div','exit-note','Al terminar el bucle:'));renderSequence(box,item.else)}else box.append(el('div','exit-note','Si ya no se cumple / no quedan elementos: salir del bucle'));return box}
if(item.type==='scope'){const box=el('section','control');box.append(el('div','control-title','Contexto'),decision(item.label,'ENTRAR',item.calls));renderSequence(box,item.body);return box}
if(item.type==='try'){const box=el('section','control');box.append(el('div','control-title','Control de excepciones'),el('div','lane-label','Intentar'));renderSequence(box,item.body);if(item.handlers.length){const lanes=el('div','lanes');for(const handler of item.handlers)lanes.append(lane(handler.label,handler.flow));box.append(el('div','exit-note','Si falla el bloque, se sigue la rama correspondiente:'),lanes)}if(item.else.length){box.append(el('div','lane-label','Si termina sin excepción'));renderSequence(box,item.else)}if(item.final.length){box.append(el('div','lane-label','Siempre (finally)'));renderSequence(box,item.final)}return box}
if(item.type==='cases'){const box=el('section','control');box.append(el('div','control-title','Selección de caso'),decision(item.label,'ELEGIR',item.calls));const lanes=el('div','lanes');for(const entry of item.cases)lanes.append(lane(entry.label,entry.flow));box.append(lanes);return box}
return el('div','action','Paso no representado')}
function appendCallLinks(parent,calls=[]){for(const call of calls){const target=activeProcess.targets[call];if(target){const destination=processById.get(target);parent.append(button('call-link','↳ abrir '+destination.file+' · '+destination.name,()=>showProcess(target)))}}}
function decision(text,label='CONDICIÓN',calls=[]){const box=el('div','decision');box.append(el('b','',label),document.createTextNode(text));appendCallLinks(box,calls);return box}
function showProcess(id){const process=processById.get(id);if(!process)return;activeProcess=process;main.replaceChildren();crumbs([[process.file,()=>showFile(process.file)],[process.name,null]]);main.append(el('div','eyebrow',process.kind+' · línea '+process.line),el('h2','page-title',process.name),el('p','subtle','Lee de arriba hacia abajo. En una decisión, sigue Sí/No; en un bucle, el marco indica cuándo se repite y cuándo termina.'));
const flow=el('div','flow');renderSequence(flow,process.flow);main.append(flow);if(!process.flow.length)main.append(el('div','empty','Este proceso no contiene sentencias ejecutables.'));showErrors();document.querySelectorAll('.process-link').forEach(link=>link.classList.toggle('active',link.dataset.id===id))}
function showErrors(){if(!data.errors.length)return;const box=el('section','errors');box.append(el('b','','Ficheros que no se pudieron analizar'));const list=el('ul','');for(const error of data.errors)list.append(el('li','',error));box.append(list);main.append(box)}
buildNav();showOverview();document.getElementById('filter').addEventListener('input',event=>{const query=event.target.value.toLowerCase();for(const group of nav.querySelectorAll('.nav-file')){const title=group.querySelector('.nav-title');let visible=title.textContent.toLowerCase().includes(query);for(const link of group.querySelectorAll('.process-link')){const match=link.dataset.search.includes(query);link.hidden=!match;visible=visible||match}group.hidden=!visible}});
</script></body></html>'''


def _mostrar_mapa():
    project = _api.analyze_project()
    if project is None:
        _api.messagebox("Mapa del proyecto",
                        "Abre primero una carpeta de proyecto (Archivo ▸ Abrir carpeta…).")
        return
    data = _build_map(project)
    safe_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = _HTML.replace("__DATA__", safe_json)
    try:
        fd, path = tempfile.mkstemp(prefix="turbopy-mapa-", suffix=".html")
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(html)
        if not webbrowser.open(pathlib.Path(path).as_uri()):
            raise OSError("No se pudo abrir el navegador predeterminado")
    except (OSError, webbrowser.Error) as exc:
        _api.messagebox("Mapa del proyecto", f"No se pudo abrir el mapa: {exc}")
        return
    _api.status(f"Mapa generado: {len(data['files'])} ficheros y {len(data['nodes'])} procesos")


def init(api):
    global _api
    _api = api
    api.register_menu_item("Mapa visual del proyecto", _mostrar_mapa)
    api.log("plugin «mapa» cargado")


def shutdown(api):
    api.log("plugin «mapa» descargado")
