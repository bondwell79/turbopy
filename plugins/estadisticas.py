# -*- coding: utf-8 -*-
"""
Plugin de ejemplo para turbopy: «Estadísticas del proyecto»
============================================================

Usa el analizador de turbopy para mostrar estadísticas del proyecto
abierto: número de ficheros, funciones, clases, librerías más usadas y
las funciones más complejas.

Demuestra también el registro de comandos (``commands``) y el uso del
dict ``plugin_data`` para guardar estado entre invocaciones.
"""

plugin_data = {"visitas": 0}

_api = None  # referencia a la API de turbopy, se asigna en init()


def _mostrar_estadisticas():
    plugin_data["visitas"] += 1
    pa = _api.analyze_project()
    if pa is None:
        _api.messagebox("Estadísticas",
                        "Abre primero una carpeta de proyecto "
                        "(Archivo ▸ Abrir carpeta…).")
        return

    # funcionas más complejas del proyecto
    todas = []
    for fa in pa.files:
        for fn in fa.definitions:
            todas.append((fn.complexity, fn))
    todas.sort(key=lambda t: -t[0])

    libs = sorted(pa.libraries.items(), key=lambda kv: -kv[1])[:8]

    lineas = [
        f"Proyecto: {pa.root}",
        "",
        f"Ficheros Python : {len(pa.files)}",
        f"Funciones/métodos: {pa.total_functions}",
        f"Clases           : {pa.total_classes}",
        f"Visitas a este plugin: {plugin_data['visitas']}",
        "",
        "Librerías más usadas:",
    ]
    lineas += [f"  · {name} (×{count})" for name, count in libs] or ["  (ninguna)"]
    lineas.append("")
    lineas.append("Funciones más complejas:")
    lineas += [f"  · {fn.qualified_name} — complejidad {c} ({fn.filename})"
               for c, fn in todas[:5]]
    _api.messagebox("Estadísticas del proyecto", "\n".join(lineas))


def init(api):
    global _api
    _api = api  # el módulo guarda referencia a la API para los callbacks
    api.register_menu_item("Estadísticas del proyecto", _mostrar_estadisticas)
    api.log("plugin «estadisticas» cargado")


# Comandos declarativos: accesibles también desde la API interna.
commands = [
    ("Estadísticas del proyecto (comando)", _mostrar_estadisticas),
]