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
    import re
    texto = _api.open_text()
    editor = _api.get_editor()
    if editor is None:
        return
    linea, _, col = editor.index("insert").partition(".")
    linea = int(linea)
    lineas = texto.split("\n")
    # buscar hacia atrás la firma de función
    firma = None
    for i in range(linea - 1, -1, -1):
        if lineas[i].lstrip().startswith(("def ", "async def ")):
            firma = lineas[i].strip()
            break
    if firma is None:
        _api.status("No se encontró una firma de función encima del cursor")
        return
    m = re.match(r"(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\((.*)\)", firma)
    if not m:
        return
    nombre, args = m.group(1), m.group(2)
    nombres = [a.split(":")[0].split("=")[0].strip()
               for a in args.split(",") if a.strip() and a.strip() != "*"]
    doc = ['"""', f"    {nombre}", ""]
    for n in nombres:
        doc.append(f"    {n}: ...")
    doc.append("")
    doc.append("    Devuelve: ...")
    doc.append('    """')
    editor.insert("insert", "\n".join(doc) + "\n")
    api.status("Docstring insertado")


def _resumen_fichero():
    """Muestra un resumen del fichero abierto en el editor."""
    fa = _api.analyze_current_file()
    if fa is None:
        _api.messagebox("Herramientas", "No hay ningún fichero abierto.")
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