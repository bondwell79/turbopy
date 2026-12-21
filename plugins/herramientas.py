# -*- coding: utf-8 -*-
"""
Plugin de ejemplo para turbopy: «Herramientas»
==============================================

Demuestra cómo escribir un plugin:

  * define la función obligatoria ``init(api)``;
  * registra entradas de menú con ``api.register_menu_item(label, callback)``;
  * usa la API para leer el editor, insertar texto y analizar el proyecto.

Coloca tus propios plugins en la carpeta ``plugins/`` (esta carpeta o
``~/.turbopy/plugins``) y reinicia turbopy, o usa
«Plugins ▸ Recargar plugins…».
"""


_api = None  # referencia a la API de turbopy, se asigna en init()


def _plantilla_funcion():
    """Inserta en el cursor una plantilla de función documentada."""
    plantilla = (
        "def nombre_funcion(param1, param2=None):\n"
        '    """\n'
        "    Describe aquí lo que hace la función.\n"
        "\n"
        "    Parámetros:\n"
        "        param1: descripción.\n"
        "        param2: descripción (opcional).\n"
        "\n"
        "    Devuelve:\n"
        "        descripción del valor devuelto.\n"
        '    """\n'
        "    ...\n"
    )
    _api.insert_text(plantilla)
    _api.status("Plantilla de función insertada")


def _docstring():
    """Genera un docstring a partir de la firma de la función actual."""
    import ast
    texto = _api.open_text()
    editor = _api.get_editor()
    if editor is None:
        return
    linea = int(editor.index("insert").split(".")[0])
    lineas = texto.split("\n")
    try:
        tree = ast.parse(texto)
    except SyntaxError:
        _api.status("No se puede analizar el fichero; corrige primero su sintaxis")
        return
    functions = [node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.lineno <= linea <= node.end_lineno]
    if not functions:
        _api.status("No se encontró una firma de función encima del cursor")
        return
    funcion = max(functions, key=lambda node: node.lineno)
    nombre = funcion.name
    argumentos = funcion.args
    nombres = [arg.arg for arg in (
        argumentos.posonlyargs + argumentos.args
        + ([argumentos.vararg] if argumentos.vararg else [])
        + argumentos.kwonlyargs
        + ([argumentos.kwarg] if argumentos.kwarg else []))]
    firma_linea = lineas[funcion.lineno - 1]
    indentacion = firma_linea[:len(firma_linea) - len(firma_linea.lstrip())]
    inicio_linea = editor.index("insert linestart")
    fin_linea = editor.index("insert lineend")
    prefijo = editor.get(inicio_linea, "insert")
    sufijo = editor.get("insert", fin_linea)
    if prefijo.strip() or sufijo.strip():
        _api.status("Coloca el cursor en una línea vacía del cuerpo de la función")
        return

    sangria = indentacion + "    "
    doc = [f'{sangria}"""', f"{sangria}    {nombre}", f"{sangria}"]
    for n in nombres:
        doc.append(f"{sangria}    {n}: ...")
    doc.extend([f"{sangria}", f"{sangria}    Devuelve: ...",
                f'{sangria}"""'])
    editor.delete(inicio_linea, fin_linea)
    editor.insert(inicio_linea, "\n".join(doc) + "\n")
    _api.status("Docstring insertado")


def _resumen_fichero():
    """Muestra un resumen del fichero abierto en el editor."""
    fa = _api.analyze_current_file()
    if fa is None:
        if _api.get_editor() is None:
            mensaje = "No hay ningún fichero abierto."
        else:
            mensaje = "Guarda el fichero actual antes de analizarlo."
        _api.messagebox("Herramientas", mensaje)
        return
    lineas = [f"Fichero: {fa.relpath}"]
    if fa.error:
        lineas.append(f"ERROR: {fa.error}")
    else:
        lineas.append(f"Imports: {', '.join(sorted(fa.imports)) or '(ninguno)'}")
        lineas.append(f"Clases: {len(fa.classes)}")
        lineas.append(f"Funciones/métodos: {len(fa.definitions)}")
        for fn in fa.definitions[:15]:
            lineas.append(f"  · {fn.qualified_name} (línea {fn.lineno})")
    _api.messagebox("Resumen del fichero actual", "\n".join(lineas))


def init(api):
    """Punto de entrada obligatorio del plugin."""
    global _api
    _api = api
    api.register_menu_item("Herramientas ▸ Insertar plantilla de función",
                           _plantilla_funcion)
    api.register_menu_item("Herramientas ▸ Insertar docstring", _docstring)
    api.register_menu_item("Herramientas ▸ Resumen del fichero actual",
                           _resumen_fichero)
    api.log("plugin «herramientas» cargado")


def shutdown(api):
    api.log("plugin «herramientas» descargado")
