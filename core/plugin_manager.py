# -*- coding: utf-8 -*-
"""
turbopy.core.plugin_manager
===========================

Sistema de plugins de turbopy.

Un plugin es un módulo Python cualquiera (`.py`) situado en la carpeta
`plugins/` del usuario (o en la carpeta `plugins/` incluida con turbopy).
Cada plugin debe definir una función::

    def init(api):
        ...

y opcionalmente::

    def shutdown(api):
        ...

`api` es una instancia de `TurboPyAPI` (ver más abajo) que ofrece al plugin:

    api.register_menu_item(label, callback)      -> añade entrada al menú Plugins
    api.register_command(name, callback)         -> comando invocable
    api.get_editor()                             -> objeto editor (Text del widget)
    api.open_text()                              -> contenido del fichero activo ("")
    api.insert_text(texto)                       -> inserta en el cursor del editor
    api.add_editor_bottom_panel(widget, weight)   -> añade un panel redimensionable
    api.remove_editor_bottom_panel(widget)        -> retira ese panel
    api.get_cursor() / api.replace_selection(t)  -> posición / reemplazo
    api.analyze_current_file()                   -> FileAnalysis del fichero activo
    api.analyze_project()                        -> ProjectAnalysis del proyecto
    api.get_project_path()                       -> ruta de la carpeta abierta
    api.log(mensaje) / api.status(mensaje)       -> registro y barra de estado
    api.messagebox(titulo, mensaje)              -> diálogo
    api.plugin_data                              -> dict privado del plugin

Los plugins pueden, además, exponer una lista opcional `commands` en su
módulo: lista de tuplas `(nombre, callable)` que quedarán disponibles.
"""
from __future__ import annotations

import importlib.util
import inspect
import os
import sys
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

try:  # tkinter solo hace falta en entornos con GUI
    import tkinter as _tk  # noqa: F401
except ImportError:  # pragma: no cover (uso sin GUI)
    pass


@dataclass
class PluginInfo:
    name: str
    path: str
    module: object = None
    error: Optional[str] = None
    commands: Dict[str, Callable] = field(default_factory=dict)
    menu_entries: List[tuple] = field(default_factory=list)  # (label, callback)


class TurboPyAPI:
    """Fachada estable que se entrega a cada plugin."""

    def __init__(self, app=None):
        self._app = app

    # --- registro ---------------------------------------------------------
    def register_menu_item(self, label: str, callback: Callable) -> None:
        if self._app is not None:
            self._app.register_plugin_menu_item(label, callback)

    def register_command(self, name: str, callback: Callable) -> None:
        if self._app is not None:
            self._app.register_plugin_command(name, callback)

    def add_editor_bottom_panel(self, widget, weight: int = 2) -> None:
        if self._app is not None:
            self._app.editor.add_bottom_panel(widget, weight)

    def remove_editor_bottom_panel(self, widget) -> None:
        if self._app is not None:
            self._app.editor.remove_bottom_panel(widget)

    # --- acceso al editor ---------------------------------------------------
    def get_editor(self):
        if self._app is None:
            return None
        return self._app.editor.current()

    def open_text(self) -> str:
        editor = self.get_editor()
        return editor.get("1.0", "end-1c") if editor is not None else ""

    def current_file(self) -> Optional[str]:
        if self._app is None:
            return None
        path = self._app.editor.current_path
        return path if path and not path.startswith("<sin título") else None

    def get_cursor(self):
        editor = self.get_editor()
        return editor.index("insert") if editor is not None else None

    def insert_text(self, text: str) -> None:
        editor = self.get_editor()
        if editor is not None:
            editor.insert("insert", text)
            self._app.update_cursor_position()

    def replace_selection(self, text: str) -> None:
        editor = self.get_editor()
        if editor is not None:
            try:
                start = editor.index("sel.first")
                end = editor.index("sel.last")
            except _tk.TclError:
                start = editor.index("insert")
            else:
                editor.delete(start, end)
            editor.insert(start, text)
            editor.mark_set("insert", f"{start}+{len(text)}c")
            self._app.update_cursor_position()

    # --- análisis -----------------------------------------------------------
    def analyze_current_file(self):
        if self._app is None:
            return None
        path = self.current_file()
        if not path or not os.path.isfile(path):
            return None
        from . import analyzer
        return analyzer.analyze_file(path)

    def analyze_project(self):
        if self._app is None:
            return None
        root = self.get_project_path()
        if not root:
            return None
        from . import analyzer
        return analyzer.analyze_project(root)

    def get_project_path(self) -> Optional[str]:
        return self._app.project_path if self._app else None

    # --- utilidades ---------------------------------------------------------
    def log(self, message: str) -> None:
        if self._app is not None:
            self._app.log_plugin_message(message)

    def status(self, message: str) -> None:
        if self._app is not None:
            self._app.set_status(message)

    def messagebox(self, title: str, message: str) -> None:
        if self._app is not None:
            self._app.show_info(title, message)

    @property
    def app_version(self) -> str:
        return getattr(self._app, "VERSION", "1.0")


class PluginManager:
    """Descubre, carga y gestiona los plugins en Python."""

    def __init__(self, app=None, plugin_dirs: Optional[List[str]] = None):
        self.app = app
        self.api = TurboPyAPI(app)
        self.plugins: Dict[str, PluginInfo] = {}
        self.plugin_dirs: List[str] = list(plugin_dirs or [])
        self._loading_info: Optional[PluginInfo] = None

    def add_plugin_dir(self, path: str) -> None:
        if path not in self.plugin_dirs:
            self.plugin_dirs.append(path)

    # -- descubrimiento ----------------------------------------------------
    def discover(self) -> List[str]:
        """Devuelve la lista de ficheros .py encontrados en las carpetas."""
        found: List[str] = []
        for directory in self.plugin_dirs:
            if not os.path.isdir(directory):
                continue
            for name in sorted(os.listdir(directory)):
                if name.endswith(".py") and not name.startswith("_"):
                    found.append(os.path.join(directory, name))
        return found

    # -- carga ---------------------------------------------------------------
    def load_file(self, path: str) -> PluginInfo:
        name = os.path.splitext(os.path.basename(path))[0]
        if name in self.plugins:
            return self.plugins[name]

        info = PluginInfo(name=name, path=path)
        self._loading_info = info
        try:
            spec = importlib.util.spec_from_file_location(f"turbopy_plugin_{name}", path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)

            init = getattr(module, "init", None)
            if not callable(init):
                raise AttributeError("el plugin no define la función init(api)")
            init(self.api)

            # comandos declarativos opcionales: commands = [("nombre", fn), ...]
            commands = getattr(module, "commands", None)
            if isinstance(commands, (list, tuple)):
                for cname, cb in commands:
                    info.commands[cname] = cb

            info.module = module
        except Exception as exc:
            info.error = f"{type(exc).__name__}: {exc}"
            info.error += "\n" + traceback.format_exc(limit=3)
            info.menu_entries.clear()
            info.commands.clear()
        finally:
            self._loading_info = None
        self.plugins[name] = self.api._app._on_plugin_loaded(name, info) \
            if self.api._app else info
        return self.plugins[name]

    def load_all(self) -> List[PluginInfo]:
        return [self.load_file(p) for p in self.discover()]

    def unload(self, name: str) -> bool:
        info = self.plugins.pop(name, None)
        if info is None:
            return False
        module = info.module
        if module is not None:
            shutdown = getattr(module, "shutdown", None)
            if callable(shutdown):
                try:
                    shutdown(self.api)
                except Exception:
                    pass
            sys.modules.pop(getattr(module, "__name__", ""), None)
        return True

    def load_all_at_startup(self) -> Dict[str, PluginInfo]:
        return self.plugins
