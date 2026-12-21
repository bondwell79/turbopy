# -*- coding: utf-8 -*-
"""
turbopy — editor de desarrollo para Python
==========================================

Aplicación principal: GUI construida sobre tkinter.

Ejecución::

    python turbopy.py [carpeta]        # abre la GUI (opcionalmente con proyecto)
    python turbopy.py --analyze DIR [-o informe.txt]   # modo CLI del analizador

Características del editor (estilo VSCode):
  * Pestañas de ficheros con marca de modificados.
  * Números de línea, resaltado de sintaxis Python, indentación automática.
  * Buscar, buscar/reemplazar, buscar en todo el proyecto, ir a línea.
  * Atajos de teclado (Ctrl+N/S/O/F/H/G/W/B…), zoom con Ctrl+rueda.
  * Barra de estado con posición del cursor y mensajes.
  * Explorador de proyecto + panel de análisis (árbol de ficheros, clases,
    funciones y descripción de lo que hace cada función).
  * Sistema de plugins en Python (carpeta `plugins/`).
"""
from __future__ import annotations

import ast
import json
import os
import queue
import re
import sys
import textwrap
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import analyzer
from core.plugin_manager import PluginManager, PluginInfo, TurboPyAPI
from core.python_runtime import PythonRuntime

APP_NAME = "turbopy"
APP_VERSION = "1.0.0"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
PYTHON_DIR = os.path.join(APP_DIR, "python")
PYTHON_EXECUTABLE = os.path.join(PYTHON_DIR, "python.exe")
LIBRARIES_DIR = os.path.join(APP_DIR, "librerias")

# ---------------------------------------------------------------------------
# Resaltado de sintaxis (implementación sencilla, sin dependencias externas)
# ---------------------------------------------------------------------------

KEYWORDS = {
    "and", "as", "assert", "async", "await", "break", "class", "continue",
    "def", "del", "elif", "else", "except", "False", "finally", "for",
    "from", "global", "if", "import", "in", "is", "lambda", "None",
    "nonlocal", "not", "or", "pass", "raise", "return", "True", "try",
    "while", "with", "yield", "match", "case",
}
BUILTINS = {
    "abs", "all", "any", "bool", "breakpoint", "bytearray", "bytes", "callable",
    "chr", "classmethod", "compile", "complex", "delattr", "dict", "dir",
    "enumerate", "eval", "exec", "filter", "float", "format", "frozenset",
    "getattr", "globals", "hasattr", "hash", "help", "hex", "id", "input",
    "int", "isinstance", "issubclass", "iter", "len", "list", "locals", "map",
    "max", "min", "next", "object", "oct", "open", "ord", "pow", "print",
    "property", "range", "repr", "reversed", "round", "set", "setattr",
    "slice", "sorted", "staticmethod", "str", "sum", "super", "tuple", "type",
    "vars", "zip",
}

TOKEN_RE = re.compile(
    r"""
    (?P<comment>\#.*)
    | (?P<triple>""" + '"' * 3 + r'|' + "'" * 3 + r""")
    | (?P<string>(?:[bBrRuUfF]{0,2})'(?:\\.|[^'\\])*'|(?:[bBrRuUfF]{0,2})"(?:\\.|[^"\\])*")
    | (?P<decorator>@[A-Za-z_][A-Za-z0-9_.]*)
    | (?P<defname>(?<=def\s)[A-Za-z_][A-Za-z0-9_]*)
    | (?P<classname>(?<=class\s)[A-Za-z_][A-Za-z0-9_]*)
    | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<number>\b\d[\d_]*\.?[\d_]*(?:[eE][+-]?\d+)?[jJ]?\b)
    | (?P<operator>[-+*/%@&|^~<>!=]=?|//=?|\*\*=?|->|:=)
    """,
    re.VERBOSE,
)

STYLE_COLORS = {
    "keyword": ("#0000FF", {}),
    "builtin": ("#007088", {}),
    "comment": ("#3F7F5F", {"font": "italic"}),
    "string": ("#267F99", {}),
    "decorator": ("#795E26", {}),
    "defname": ("#791818", {"font": "bold"}),
    "classname": ("#267F9F", {"font": "bold"}),
    "number": ("#098658", {}),
    "operator": ("#68717A", {}),
}


def tokenize_python(source: str):
    """Yields (kind, text) para el resaltado. `kind=None` => texto normal."""
    pos = 0
    n = len(source)
    while pos < n:
        m = TOKEN_RE.match(source, pos)
        if not m:
            yield None, source[pos]
            pos += 1
            continue
        kind = m.lastgroup
        text = m.group()
        if kind == "name":
            if text in KEYWORDS:
                kind = "keyword"
            elif text in BUILTINS:
                kind = "builtin"
            else:
                kind = None
        elif kind == "triple":
            kind = "string"
        yield kind, text
        pos = m.end()


class PythonText(tk.Text):
    """Widget de texto con números de línea y resaltado de sintaxis."""

    def __init__(self, master, app, **kw):
        super().__init__(master, undo=True, wrap="none",
                         font=("Consolas", 11), tabs=("4c",), **kw)
        self.app = app
        # Fuentes compartidas (permiten cambiar el tamaño con el zoom).
        import tkinter.font as tkfont
        self._fonts = {
            key: tkfont.Font(family="Consolas", size=11, weight=weight,
                             slant=slant)
            for key, (weight, slant) in {
                "normal": ("normal", "roman"),
                "bold": ("bold", "roman"),
                "italic": ("normal", "italic"),
                "bolditalic": ("bold", "italic"),
            }.items()
        }
        self.configure(font=self._fonts["normal"])
        self._line_numbers = tk.Text(master, width=4, padx=6, pady=2,
                                     background="#f3f3f3", foreground="#8a8a8a",
                                     font=self._fonts["normal"], takefocus=0,
                                     border=0, state="disabled",
                                     highlightthickness=0, wrap="none")
        self._line_number_state = None
        self._updating = False

        self.tag_configure("sel", background="#add6ff")
        self.tag_configure("search-match", background="#ffd866",
                           foreground="#202124")
        self.tag_configure("code-jump", background="#fff0a8")
        named = self._fonts
        for name, (color, extra) in STYLE_COLORS.items():
            cfg = {"foreground": color}
            font_key = extra.get("font")
            if font_key:
                cfg["font"] = named.get(font_key, named["normal"])
            self.tag_configure(name, **cfg)
        self.tag_raise("search-match")

        vsb = ttk.Scrollbar(master, orient="vertical", command=self.yview)
        hsb = ttk.Scrollbar(master, orient="horizontal", command=self.xview)
        self._y_scrollbar_cmd = vsb.set
        self.configure(yscrollcommand=self._on_yscroll,
                       xscrollcommand=hsb.set)
        self._vsb = vsb

        self._line_numbers.configure(yscrollcommand=None)
        self._line_numbers.grid(in_=master, row=0, column=0, sticky="ns")
        self.grid(in_=master, row=0, column=1, sticky="nsew")
        vsb.grid(in_=master, row=0, column=2, sticky="ns")
        hsb.grid(in_=master, row=1, column=1, sticky="ew")
        master.rowconfigure(0, weight=1)
        master.columnconfigure(1, weight=1)

        self.bind("<KeyRelease>", self._on_key_release)
        self.bind("<ButtonRelease-1>", self._on_button_release)
        self.bind("<MouseWheel>", self._on_wheel)          # Windows
        self.bind("<Button-4>", self._on_wheel_linux)      # Linux
        self.bind("<Button-5>", self._on_wheel_linux)
        self.bind("<<Modified>>", self._on_modified)
        self._dirty = False

    def set_font_size(self, size: int):
        """Cambia el tamaño de fuente del editor y sus números de línea."""
        for font in self._fonts.values():
            font.configure(size=size)
        self._refresh_line_numbers()

    def highlight_range(self, start_line: int, end_line: int):
        """Resalta un bloque y lleva el cursor a su primera línea."""
        start_line = max(1, start_line)
        end_line = max(start_line, end_line)
        self.tag_remove("code-jump", "1.0", "end")
        self.tag_add("code-jump", f"{start_line}.0",
                     f"{end_line}.0 lineend +1c")
        self.tag_raise("code-jump")
        self.mark_set("insert", f"{start_line}.0")
        self.see(f"{start_line}.0")
        self.focus_set()

    # -- números de línea ---------------------------------------------------
    @staticmethod
    def _parse_frac(value):
        """Convierte el valor de posición en float.

        Tk puede pasar un float, un string suelto ("0.5") o incluso la
        pareja completa "primero último" ("0.5 0.6"); en este último caso
        se toma el primer valor.
        """
        if value is None:
            return 0.0
        text = str(value).split()[0] if str(value).split() else "0"
        try:
            return float(text)
        except (TypeError, ValueError):
            return 0.0

    def _refresh_line_numbers(self):
        """Mantiene el margen completo y sincroniza su posición vertical."""
        first_f = self._parse_frac(self.yview()[0])
        content = self.get("1.0", "end-1c")
        total = content.count("\n") + 1
        current_line = self._current_line() if self._dirty else None
        state = (total, self._dirty, current_line)
        previous = self._line_number_state
        if previous is None or previous[:2] != state[:2]:
            self._line_numbers.configure(width=max(4, len(str(total))) + 2)
            lines = []
            for i in range(1, total + 1):
                marker = " ●" if self._dirty and i == current_line else ""
                lines.append(f"{i:>4}{marker}")
            self._line_numbers.configure(state="normal")
            self._line_numbers.delete("1.0", "end")
            self._line_numbers.insert("1.0", "\n".join(lines))
            self._line_numbers.configure(state="disabled")
        elif state != previous and self._dirty:
            self._line_numbers.configure(state="normal")
            for line in {previous[2], current_line}:
                if line is not None and 1 <= line <= total:
                    self._line_numbers.delete(f"{line}.0", f"{line}.end")
                    marker = " ●" if line == current_line else ""
                    self._line_numbers.insert(f"{line}.0", f"{line:>4}{marker}")
            self._line_numbers.configure(state="disabled")
        self._line_number_state = state
        self._line_numbers.yview_moveto(first_f)

    def _schedule_line_numbers(self):
        """Garantiza que los números de línea se dibujen aunque el widget
        todavía no estuviera mapeado (el Text sin mapear no renderiza)."""
        self.after_idle(self._refresh_line_numbers)
        self.after(80, self._refresh_line_numbers)

    def _current_line(self) -> int:
        try:
            return int(self.index("insert").split(".")[0])
        except (tk.TclError, ValueError):
            return -1

    def _on_yscroll(self, first, last):
        self._schedule_line_numbers()
        self._y_scrollbar_cmd(first, last)
        # sincronizar la posición vertical de la barra de números
        frac = self._parse_frac(first)
        self._line_numbers.yview_moveto(frac)

    def _on_vscroll(self, *args):
        """Callback de la scrollbar vertical: redibuja números y delega."""
        self._refresh_line_numbers()
        return self._y_scrollbar_cmd(*args)

    def set_yscrollcommand(self, cmd):
        """Permite a la aplicación interceptar el scroll (teclado, ratón…)."""
        self._y_scrollbar_cmd = cmd

    def _on_key_release(self, event=None):
        if event and event.keysym == "Return":
            self._auto_indent()
        self.app.update_cursor_position()

    def _auto_indent(self):
        """Mantiene la indentación al pulsar Intro."""
        previous_line = self.get("insert -1line linestart",
                                 "insert -1line lineend")
        indent = re.match(r"[ \t]*", previous_line).group()
        if previous_line.rstrip().endswith(":"):
            indent += "    "
        if indent:
            self.insert("insert", indent)

    def _on_modified(self, event=None):
        if not self.edit_modified():
            return
        self._dirty = True
        self.edit_modified(False)
        self.highlight_async()
        self.app.editor_modified_changed()

    def _on_button_release(self, event=None):
        self.app.update_cursor_position()

    def _on_wheel(self, event):
        if event.state & 0x0004:  # Ctrl => zoom
            self.app.zoom(-1 if event.delta < 0 else 1)
            return "break"
        return

    def _on_wheel_linux(self, event):
        if event.state & 0x0004:
            self.app.zoom(-1 if event.num == 4 else 1)
            return "break"

    # -- resaltado ------------------------------------------------------------
    def highlight_async(self):
        self.after_idle(self.highlight)

    def highlight(self):
        if self._updating:
            return
        self._updating = True
        try:
            content = self.get("1.0", "end-1c")
            self.tag_remove("keyword", "1.0", "end")
            self.tag_remove("builtin", "1.0", "end")
            self.tag_remove("comment", "1.0", "end")
            self.tag_remove("string", "1.0", "end")
            self.tag_remove("decorator", "1.0", "end")
            self.tag_remove("defname", "1.0", "end")
            self.tag_remove("classname", "1.0", "end")
            self.tag_remove("number", "1.0", "end")
            self._highlight_source(content)
        finally:
            self._updating = False

    def _highlight_source(self, content):
        pos = 0
        for kind, text in tokenize_python(content):
            end = pos + len(text)
            if kind in STYLE_COLORS:
                self.tag_add(kind, f"1.0+{pos}c", f"1.0+{end}c")
            pos = end


# ---------------------------------------------------------------------------
# Editor de pestañas
# ---------------------------------------------------------------------------


class NotebookEditor(ttk.Frame):
    """Gestiona las pestañas de ficheros abiertos."""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True)
        self.nb.bind("<<NotebookTabChanged>>", self._tab_changed)
        self.nb.bind("<Button-1>", self._on_tab_click, add="+")
        self.nb.bind("<Button-3>", self._on_tab_context_menu)
        self.pages: dict[str, PythonText] = {}   # ruta -> widget
        self.diagram_pages: dict[str, tuple[ttk.Frame, str]] = {}
        self._context_tab: str | None = None
        self._tab_context_menu = tk.Menu(self, tearoff=0)
        self._tab_context_menu.add_command(
            label="Cerrar pestaña", command=self._close_context_tab)
        self._tab_context_menu.add_command(
            label="Guardar", command=self._save_context_tab)
        self._tab_context_menu.add_separator()
        self._tab_context_menu.add_command(
            label="Cerrar submenú", command=self._tab_context_menu.unpost)
        self.current_path: str | None = None
        self._last_index: int | None = None      # índice de la última pestaña
        self._welcome = self._build_welcome()

    # -- estado de pestañas ----------------------------------------------------
    def _sync_selection(self):
        """Mantiene coherente `self.current_path` con la pestaña activa.

        Se apoya en el índice de la pestaña (`nb.index("current")`) porque el
        nombre devuelto por `nb.tab()` es un dict y varía entre versiones de
        Tk, y el evento <<NotebookTabChanged>> se genera DESPUÉS de que el
        usuario ya haya pulsado otra pestaña.
        """
        try:
            idx = self.nb.index("current")
        except (tk.TclError, AttributeError):
            return
        if idx is None or idx == self._last_index:
            return
        self._last_index = idx
        text = self.current()
        self.current_path = self._path_of(text) if text else None

    # -- pestaña de bienvenida ------------------------------------------------
    def _build_welcome(self):
        frame = ttk.Frame(self.nb)
        lbl = ttk.Label(frame, text="turbopy — editor Python",
                        font=("Segoe UI", 18, "bold"), foreground="#333")
        lbl.pack(pady=(40, 6))
        hints = [
            "Abre una carpeta:  Archivo ▸ Abrir carpeta…",
            "Nuevo fichero:  Ctrl+N     Guardar:  Ctrl+S",
            "Buscar:  Ctrl+F     Reemplazar:  Ctrl+H",
            "Ir a línea:  Ctrl+G     Buscar en proyecto:  Ctrl+Shift+F",
            "Analizar proyecto:  panel «Análisis» (barra lateral derecha)",
            "Plugins:  menú «Plugins» — colócalos en la carpeta plugins/",
        ]
        for h in hints:
            ttk.Label(frame, text=h, foreground="#666").pack(pady=1)
        self.nb.add(frame, text="Bienvenida")
        return frame

    def _remove_welcome(self):
        if self._welcome.winfo_exists():
            try:
                self.nb.forget(self._welcome)
            except tk.TclError:
                pass
            self._welcome.destroy()

    # -- API ------------------------------------------------------------------
    def open_file(self, path: str, focus: bool = True) -> PythonText:
        path = os.path.abspath(path)
        existing_path = next((opened for opened in self.pages
                              if os.path.normcase(opened)
                              == os.path.normcase(path)), None)
        if existing_path is not None:
            if focus:
                self.nb.select(self.pages[existing_path].master)
            return self.pages[existing_path]
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"No se pudo abrir:\n{exc}",
                                 parent=self.app.root)
            raise
        # Cada fichero vive en su propio frame-página dentro del Notebook:
        # grid() sólo funciona correctamente sobre un frame normal, no sobre
        # el ttk.Notebook directamente (provoca descuadres y scroll inicial).
        page = ttk.Frame(self.nb)
        text = PythonText(page, self.app)
        text.insert("1.0", content)
        text._dirty = False
        text.edit_modified(False)
        self.pages[path] = text
        name = os.path.basename(path)
        self.nb.add(page, text=name)
        self._remove_welcome()
        if focus:
            self.nb.select(page)
        self._sync_selection()
        self.current_path = path
        text.highlight()
        # evitar desplazamiento horizontal inicial fantasma
        text.xview_moveto(0.0)
        self._set_modified_marker()
        return text

    def jump_to(self, path: str, start_line: int, end_line: int):
        text = self.open_file(path)
        self.nb.select(text.master)
        text.highlight_range(start_line, end_line)
        self.app.update_cursor_position()
        return text

    def open_diagram(self, title: str) -> tk.Canvas:
        page = ttk.Frame(self.nb)
        canvas = tk.Canvas(page, background="#f7f8fa", highlightthickness=0)
        xscroll = ttk.Scrollbar(page, orient="horizontal", command=canvas.xview)
        yscroll = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        canvas.configure(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        page.rowconfigure(0, weight=1)
        page.columnconfigure(0, weight=1)
        self.nb.add(page, text=f"Conexiones: {title}  x")
        self.diagram_pages[str(page)] = (page, title)
        self.nb.select(page)
        return canvas

    def new_file(self) -> PythonText:
        page = ttk.Frame(self.nb)
        text = PythonText(page, self.app)
        key = "<sin título>"
        suffix = 2
        while key in self.pages:
            key = f"<sin título {suffix}>"
            suffix += 1
        self.pages[key] = text
        self.nb.add(page, text="Sin título")
        self._remove_welcome()
        self.nb.select(page)
        self._sync_selection()
        text.xview_moveto(0.0)
        self._set_modified_marker()
        return text

    def current(self) -> PythonText | None:
        """Devuelve el editor de la pestaña activa comparando índices."""
        try:
            selected = self.nb.index("current")
        except (tk.TclError, AttributeError):
            return None
        if selected is None:
            return None
        for text in self.pages.values():
            try:
                if self.nb.index(text.master) == selected:
                    return text
            except tk.TclError:
                continue
        return None

    def _tab_name(self, widget: PythonText) -> str:
        """Nombre de la pestaña asociada a un editor (robusto entre versiones)."""
        path = self._path_of(widget)
        if path is not None:
            return ("Sin título" if path.startswith("<sin título")
                    else os.path.basename(path))
        try:
            return (self.nb.tab(widget.master, "text") or "").removesuffix("  x")
        except tk.TclError:
            return ""

    def close_current(self):
        selected = self.nb.select()
        if selected:
            self.close_tab(selected)

    def close_tab(self, tab_id: str):
        diagram = self.diagram_pages.pop(tab_id, None)
        if diagram:
            page, _ = diagram
            self.nb.forget(page)
            page.destroy()
            self._after_tab_closed()
            return
        widget = self._text_for_tab(tab_id)
        if widget is None:
            return
        self.nb.select(widget.master)
        name = self._tab_name(widget)
        if widget._dirty:
            answer = messagebox.askyesnocancel(
                APP_NAME, f"¿Guardar cambios de {name}?",
                parent=self.app.root)
            if answer is None:
                return
            if answer:
                widget = self.save(widget)
                if widget is None:
                    return
        page = widget.master
        for path, text in list(self.pages.items()):
            if text is widget:
                del self.pages[path]
        self.nb.forget(page)
        page.destroy()
        self._after_tab_closed()

    def _after_tab_closed(self):
        self._last_index = None
        self._sync_selection()
        if (not self.pages and not self.diagram_pages
                and not self._welcome.winfo_exists()):
            self._welcome = self._build_welcome()
        self._set_modified_marker()
        self.app._set_window_title()

    def _text_for_tab(self, tab_id: str) -> PythonText | None:
        return next((text for text in self.pages.values()
                     if str(text.master) == tab_id), None)

    def _tab_at(self, x: int, y: int) -> int | None:
        try:
            if not self.nb.identify(x, y):
                return None
            return int(self.nb.index(f"@{x},{y}"))
        except (tk.TclError, ValueError):
            return None

    def _tab_bounds(self, x: int, y: int):
        index = self._tab_at(x, y)
        if index is None:
            return None
        left, right = x, x
        while left > 0 and self._tab_at(left - 1, y) == index:
            left -= 1
        while (right + 1 < self.nb.winfo_width()
               and self._tab_at(right + 1, y) == index):
            right += 1
        return index, left, right

    def _on_tab_click(self, event):
        bounds = self._tab_bounds(event.x, event.y)
        if bounds is None:
            return
        index, _, right = bounds
        tab_id = self.nb.tabs()[index]
        if (event.x >= right - 21
                and (self._text_for_tab(tab_id) is not None
                     or tab_id in self.diagram_pages)):
            self.close_tab(tab_id)
            return "break"

    def _on_tab_context_menu(self, event):
        bounds = self._tab_bounds(event.x, event.y)
        if bounds is None:
            return "break"
        index, _, _ = bounds
        tab_id = self.nb.tabs()[index]
        self._context_tab = tab_id
        self.nb.select(tab_id)
        closable = (self._text_for_tab(tab_id) is not None
                    or tab_id in self.diagram_pages)
        self._tab_context_menu.entryconfigure(
            0, state="normal" if closable else "disabled")
        self._tab_context_menu.entryconfigure(
            1, state="normal" if self._text_for_tab(tab_id) is not None
            else "disabled")
        try:
            self._tab_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._tab_context_menu.grab_release()
        return "break"

    def _close_context_tab(self):
        if self._context_tab:
            self.close_tab(self._context_tab)

    def _save_context_tab(self):
        if not self._context_tab:
            return
        widget = self._text_for_tab(self._context_tab)
        if widget is not None:
            self.nb.select(widget.master)
            self.save(widget)

    def close_all(self):
        for text in list(self.pages.values()):
            tab_id = str(text.master)
            self.close_tab(tab_id)
            if tab_id in self.nb.tabs():
                return
        for page, _title in list(self.diagram_pages.values()):
            tab_id = str(page)
            self.close_tab(tab_id)

    def save(self, text: PythonText | None = None, save_as: bool = False):
        """Guarda un fichero y devuelve su widget o None si no se guardó."""
        if text is None:
            text = self.current()
        if text is None:
            return None
        path = self._path_of(text)
        if not path or save_as:
            initial_path = path if path and not path.startswith("<sin título") else None
            options = {
                "defaultextension": ".py",
                "filetypes": [("Python", "*.py"), ("Todos", "*.*")],
                "initialfile": os.path.basename(initial_path)
                if initial_path else "sin_titulo.py",
            }
            if initial_path:
                options["initialdir"] = os.path.dirname(initial_path)
            path = filedialog.asksaveasfilename(parent=self.app.root, **options)
            if not path:
                return None
        path = os.path.abspath(path)
        normalized_path = os.path.normcase(path)
        already_open = next((other for other, widget in self.pages.items()
                             if widget is not text
                             and os.path.normcase(os.path.abspath(other))
                             == normalized_path), None)
        if already_open:
            messagebox.showerror(
                APP_NAME, f"El fichero ya está abierto en otra pestaña:\n{already_open}",
                parent=self.app.root)
            return None
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text.get("1.0", "end-1c"))
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"No se pudo guardar:\n{exc}",
                                 parent=self.app.root)
            return None
        text._dirty = False
        text.edit_modified(False)
        self._replace_path(text, path)
        self.app.log_status(f"Guardado: {os.path.basename(path)}")
        self.app.refresh_analysis()
        return text

    def _path_of(self, text: PythonText) -> str | None:
        for path, t in self.pages.items():
            if t is text:
                return path
        return None

    def _replace_path(self, text: PythonText, new_path: str):
        old = self._path_of(text)
        if old != new_path:
            if old:
                del self.pages[old]
            self.pages[new_path] = text
        self.nb.tab(text.master, text=f"{os.path.basename(new_path)}  x")
        if self.current() is text:
            self.current_path = new_path
        self.app._set_window_title()
        self._set_modified_marker()
        text._schedule_line_numbers()

    def _tab_changed(self, event=None):
        text = self.current()
        self.current_path = self._path_of(text) if text else None
        self.app.on_tab_changed()

    def _set_modified_marker(self):
        for path, text in self.pages.items():
            base = ("Sin título" if path.startswith("<sin título")
                    else os.path.basename(path))
            marker = " ●" if text._dirty else ""
            try:
                self.nb.tab(text.master, text=f"{base}{marker}  x")
            except tk.TclError:
                continue
        for page, title in self.diagram_pages.values():
            try:
                self.nb.tab(page, text=f"Conexiones: {title}  x")
            except tk.TclError:
                continue

    def editor_modified_changed(self):
        self._set_modified_marker()


# ---------------------------------------------------------------------------
# Panel de análisis (árbol de proyecto + detalle de funciones)
# ---------------------------------------------------------------------------


class AnalysisPanel(ttk.Frame):
    """Árbol de ficheros/clases/funciones y descripción de cada función."""

    def __init__(self, master, app):
        super().__init__(master, width=380)
        self.app = app
        self.pack_propagate(False)
        self.project_analysis: analyzer.ProjectAnalysis | None = None

        paned = ttk.PanedWindow(self, orient="vertical")
        paned.pack(fill="both", expand=True)

        # -- árbol del proyecto --
        tree_frame = ttk.Frame(paned)
        self.tree = ttk.Treeview(tree_frame, selectmode="browse")
        self.tree.heading("#0", text="Proyecto")
        vsb = ttk.Scrollbar(tree_frame, orient="vertical",
                            command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Button-3>", self._on_context_menu)
        self._context_item: str | None = None
        self._context_menu = tk.Menu(self, tearoff=0)
        self._context_menu.add_command(
            label="Saltar al código", command=self._jump_context_item)
        self._context_menu.add_command(
            label="Dibujar conexiones", command=self._draw_context_item)
        self._context_menu.add_separator()
        self._context_menu.add_command(
            label="Desplegar todas las ramas",
            command=self._expand_all_branches)
        self._context_menu.add_separator()
        self._context_menu.add_command(
            label="Cerrar", command=self._context_menu.unpost)
        paned.add(tree_frame, weight=3)

        # -- detalle de la función --
        detail_frame = ttk.LabelFrame(paned, text="Detalle de la función/bloque")
        self.detail = tk.Text(detail_frame, height=12, wrap="word",
                              state="disabled", font=("Segoe UI", 9))
        dscroll = ttk.Scrollbar(detail_frame, orient="vertical",
                                command=self.detail.yview)
        self.detail.configure(yscrollcommand=dscroll.set)
        self.detail.pack(side="left", fill="both", expand=True)
        dscroll.pack(side="right", fill="y")
        paned.add(detail_frame, weight=2)

        self._nodes: dict[str, tuple] = {}

    # -- construcción del árbol ---------------------------------------------
    def rebuild(self):
        root = self.app.project_path
        if not root or not os.path.isdir(root):
            self.tree.delete(*self.tree.get_children())
            self._show_placeholder("Abre una carpeta de proyecto para analizarla.")
            return
        self.project_analysis = analyzer.analyze_project(root)
        self._nodes.clear()
        self.tree.delete(*self.tree.get_children())
        pa = self.project_analysis

        lib_folder = self.tree.insert("", "end",
                                      text=f"Librerías ({len(pa.libraries)})",
                                      values=("libraries", ""))
        self._nodes[lib_folder] = ("libraries", None)
        for name, count in sorted(pa.libraries.items(),
                                  key=lambda kv: (-kv[1], kv[0])):
            tipo = "stdlib" if analyzer.standard_library_usage(name) else "externa/propia"
            item = self.tree.insert(lib_folder, "end",
                                    text=f"{name}  (×{count})",
                                    values=("library", name))
            self._nodes[item] = ("library", name)

        for fa in sorted(pa.files, key=lambda f: f.relpath):
            node = self.tree.insert("", "end", text=f"📄 {fa.relpath}",
                                    values=("file", fa.relpath))
            self._nodes[node] = ("file", fa.relpath)
            if fa.error:
                self.tree.insert(node, "end", text=f"⚠ {fa.error}")
            for cls in fa.classes:
                bases = f"({', '.join(cls.bases)})" if cls.bases else ""
                cnode = self.tree.insert(
                    node, "end", text=f"class {cls.name}{bases}",
                    values=("class", fa.relpath, cls.name))
                self._nodes[cnode] = ("class", fa.relpath, cls.name)
                for fn in fa.functions:
                    if fn.parent == cls.name:
                        self._add_function_node(cnode, fa.relpath, fn)
            for fn in fa.definitions:
                if fn.parent is None:
                    self._add_function_node(node, fa.relpath, fn)
            for blk in fa.blocks:
                bnode = self.tree.insert(
                    node, "end", text=f"if {blk.name}:  ▸ bloque",
                    values=("block", fa.relpath, blk.lineno))
                self._nodes[bnode] = ("block", fa.relpath, blk.lineno)

        self._show_placeholder(
            f"{len(pa.files)} ficheros · {pa.total_functions} funciones · "
            f"{pa.total_classes} clases · selecciona un elemento para ver el detalle.")

    def _add_function_node(self, parent, relpath, fn: analyzer.FunctionInfo):
        icon = "ƒ" if fn.kind == "función" else "Ⓜ"
        item = self.tree.insert(
            parent, "end",
            text=f"{icon} {fn.name}({', '.join(fn.args)})",
            values=("function", fn.qualified_name, fn.lineno))
        self._nodes[item] = ("function", fn)

    def _show_placeholder(self, message: str):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", message)
        self.detail.configure(state="disabled")

    # -- selección ------------------------------------------------------------
    def _expand_all_branches(self):
        pending = list(self.tree.get_children(""))
        while pending:
            item = pending.pop()
            children = self.tree.get_children(item)
            if children:
                self.tree.item(item, open=True)
                pending.extend(children)

    def _on_context_menu(self, event):
        item = self.tree.identify_row(event.y)
        if not item or item not in self._nodes:
            return "break"
        self._context_item = item
        self.tree.focus(item)
        self.tree.selection_set(item)
        kind = self._nodes[item][0]
        self._context_menu.entryconfigure(
            0, state="normal" if kind in {"file", "class", "function", "block"}
            else "disabled")
        self._context_menu.entryconfigure(
            1, state="normal" if kind in {"function", "block"} else "disabled")
        try:
            self._context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._context_menu.grab_release()
        return "break"

    def _jump_context_item(self):
        if self._context_item not in self._nodes:
            return
        node = self._nodes[self._context_item]
        kind = node[0]
        if kind == "file":
            relpath, start, end = node[1], 1, 1
        elif kind == "function":
            fn = node[1]
            relpath, start, end = fn.filename, fn.lineno, fn.end_lineno
        elif kind == "block":
            relpath, start = node[1], node[2]
            fa = self._find_file(relpath)
            block = next((f for f in fa.blocks if f.lineno == start), None) if fa else None
            end = block.end_lineno if block else start
        elif kind == "class":
            relpath, class_name = node[1], node[2]
            fa = self._find_file(relpath)
            cls = next((c for c in fa.classes if c.name == class_name), None) if fa else None
            if cls is None:
                return
            start, end = cls.lineno, cls.end_lineno
        else:
            return
        self.app.editor.jump_to(
            os.path.join(self.app.project_path, relpath), start, end)

    def _draw_context_item(self):
        if self._context_item not in self._nodes:
            return
        node = self._nodes[self._context_item]
        if node[0] == "function":
            target = node[1]
        elif node[0] == "block":
            fa = self._find_file(node[1])
            target = next((f for f in fa.blocks if f.lineno == node[2]), None) if fa else None
        else:
            return
        if target is not None:
            self._show_connections(target)

    def _show_connections(self, target: analyzer.FunctionInfo):
        pa = self.project_analysis
        if pa is None:
            return
        functions = [fn for fa in pa.files for fn in fa.definitions]
        target_names = {target.name, target.qualified_name}

        def matches(call: str) -> bool:
            return call in target_names or call.rsplit(".", 1)[-1] == target.name

        callers = [fn for fn in functions
                   if any(matches(call) for call in fn.calls)]
        callees = [fn for fn in functions if fn is not target
                   and any(matches(call) for call in target.calls)]
        canvas = self.app.editor.open_diagram(target.qualified_name)
        self._draw_connections_canvas(canvas, target, callers, callees)

    def _draw_connections_canvas(self, canvas, target, callers, callees):
        width = 1040
        box_width = 280
        positions = {}

        def add_box(key, x, y, title, body, fill, outline="#65758b",
                    text_color="#202938"):
            lines = []
            for line in (title, *body):
                lines.extend(textwrap.wrap(
                    str(line), width=34, break_long_words=True,
                    break_on_hyphens=False) or [""])
            height = max(76, 28 + 20 * len(lines))
            positions[key] = (x, y, box_width, height)
            canvas.create_rectangle(
                x, y, x + box_width, y + height, fill=fill,
                outline=outline, width=2, tags=("diagram-node",))
            canvas.create_text(
                x + box_width / 2, y + height / 2,
                text="\n".join(lines), width=box_width - 24,
                justify="center", fill=text_color,
                font=("Segoe UI", 10), tags=("diagram-node",))
            return height

        canvas.create_text(
            32, 18,
            text="Relaciones estáticas por llamadas; tipos según anotaciones y valores literales",
            anchor="nw", fill="#46556a", font=("Segoe UI", 10, "italic"))
        top_y = 52
        params = [f"{name}: {type_name}"
                  for name, type_name in target.parameter_types.items()]
        if not params:
            params = ["(sin parámetros detectados)"]
        input_height = add_box("input", 24, top_y, "ENTRADAS", params,
                               "#e8f3ff", "#5c8db8")
        signature = target.signature
        function_height = add_box(
            "target", 380, top_y, "FUNCIÓN OBJETIVO",
            [signature, f"{target.filename}:{target.lineno}"],
            "#fff3d6", "#bd8a29")
        return_height = add_box(
            "return", 736, top_y, "RETORNO", [target.return_type],
            "#eaf6eb", "#5b9860")

        def connect(source, destination, color="#526579"):
            sx, sy, sw, sh = positions[source]
            dx, dy, _, dh = positions[destination]
            canvas.create_line(
                sx + sw, sy + sh / 2, dx, dy + dh / 2,
                fill=color, width=2, arrow=tk.LAST)

        connect("input", "target")
        connect("target", "return")
        canvas.create_text(340, top_y + max(input_height, function_height) / 2,
                           text="pasa", fill="#526579", font=("Segoe UI", 9))
        canvas.create_text(704, top_y + max(return_height, function_height) / 2,
                           text="devuelve", fill="#526579", font=("Segoe UI", 9))

        relations_y = top_y + max(input_height, function_height, return_height) + 82
        canvas.create_text(24, relations_y - 26, text="LLAMADA DESDE",
                           anchor="nw", fill="#46556a",
                           font=("Segoe UI", 10, "bold"))
        canvas.create_text(736, relations_y - 26, text="LLAMA A",
                           anchor="nw", fill="#46556a",
                           font=("Segoe UI", 10, "bold"))

        def relation_body(fn):
            args = ", ".join(
                f"{name}: {type_name}"
                for name, type_name in fn.parameter_types.items()) or "sin parámetros"
            return [f"{fn.qualified_name}({args})",
                    f"retorno: {fn.return_type}",
                    f"{fn.filename}:{fn.lineno}"]

        relation_bottom = relations_y
        caller_y = relations_y
        for index, fn in enumerate(callers):
            y = caller_y
            key = f"caller-{index}"
            height = add_box(key, 24, y, "LLAMADOR", relation_body(fn),
                             "#f0edff", "#8474b8")
            sx, sy, sw, sh = positions[key]
            tx, ty, _, th = positions["target"]
            canvas.create_line(sx + sw, sy + sh / 2, tx, ty + th / 2,
                               fill="#8474b8", width=2, arrow=tk.LAST)
            caller_y += height + 28
            relation_bottom = max(relation_bottom, y + height)
        callee_y = relations_y
        for index, fn in enumerate(callees):
            y = callee_y
            key = f"callee-{index}"
            height = add_box(key, 736, y, "DEPENDENCIA", relation_body(fn),
                             "#e9f5f2", "#539484")
            sx, sy, sw, sh = positions["target"]
            dx, dy, _, dh = positions[key]
            canvas.create_line(sx + sw, sy + sh / 2, dx, dy + dh / 2,
                               fill="#539484", width=2, arrow=tk.LAST)
            callee_y += height + 28
            relation_bottom = max(relation_bottom, y + height)

        if not callers:
            height = add_box("no-callers", 24, relations_y, "LLAMADORES",
                             ["No detectados"], "#f4f4f4")
            relation_bottom = max(relation_bottom, relations_y + height)
        if not callees:
            height = add_box("no-callees", 736, relations_y, "DEPENDENCIAS",
                             ["No detectadas"], "#f4f4f4")
            relation_bottom = max(relation_bottom, relations_y + height)

        anomaly_y = relation_bottom + 48
        anomaly_body = target.anomalies or [
            "No se detectaron incompatibilidades estáticas claras."]
        add_box("anomalies", 24, anomaly_y, "ANOMALÍAS / VALIDACIÓN",
                anomaly_body,
                "#ffe8e8" if target.anomalies else "#edf6ed",
                "#c43d3d" if target.anomalies else "#5b9860",
                "#a52020" if target.anomalies else "#285c32")
        canvas.tag_lower("all")
        canvas.tag_raise("diagram-node")
        canvas.configure(scrollregion=(0, 0, width, anomaly_y + 100))

    def _on_select(self, event=None):
        item = self.tree.focus()
        if not item or item not in self._nodes:
            return
        kind, *data = self._nodes[item]
        if kind == "function":
            self._show_function(data[0])
        elif kind == "class":
            self._show_class(data[0], data[1])
        elif kind == "library":
            self._show_library(data[0])
        elif kind == "block":
            self._show_block(data[0], data[1])
        elif kind == "file":
            self.app.open_file(os.path.join(self.app.project_path, data[0]))

    def _show_function(self, fn: analyzer.FunctionInfo):
        lines = []
        title = f"{'async def ' if fn.is_async else 'def '}{fn.qualified_name}"
        lines.append(title)
        lines.append("─" * 48)
        lines.append(f"Fichero:   {fn.filename}  (líneas {fn.lineno}–{fn.end_lineno})")
        lines.append(f"Tipo:      {fn.kind}" + ("  [asíncrona]" if fn.is_async else ""))
        lines.append(f"Argumentos: {', '.join(fn.args) if fn.args else '(ninguno)'}")
        lines.append(f"Docstring: {fn.docstring or '(sin docstring)'}")
        lines.append(f"Complejidad estimada: {fn.complexity} "
                     f"· sentencias: {fn.statements} · devuelve valor: {'sí' if fn.returns else 'no'}")
        if fn.categories:
            lines.append("Categorías: " + ", ".join(fn.categories))
        if fn.calls:
            lines.append("Llama a: " + ", ".join(fn.calls[:12]))
        lines.append("")
        lines.append("¿Qué hace?")
        lines.append("  " + analyzer.describe_function(fn))
        self._set_detail("\n".join(lines))

    def _show_class(self, relpath: str, class_name: str):
        fa = self._find_file(relpath)
        if fa is None:
            return
        cls = next((c for c in fa.classes if c.name == class_name), None)
        if cls is None:
            return
        methods = [f for f in fa.functions if f.parent == class_name]
        lines = [f"class {class_name}", "─" * 48,
                 f"Fichero: {cls.filename}  (líneas {cls.lineno}–{cls.end_lineno})"]
        if cls.bases:
            lines.append("Herencia: " + ", ".join(cls.bases))
        lines.append(f"Docstring: {cls.docstring or '(sin docstring)'}")
        lines.append(f"Métodos: {len(methods)}")
        for m in methods:
            lines.append(f"  · {m.name}({', '.join(m.args)})  -> {analyzer.describe_function(m)}")
        self._set_detail("\n".join(lines))

    def _show_library(self, name: str):
        pa = self.project_analysis
        if pa is None or name not in pa.libraries:
            return
        tipo = "librería estándar" if analyzer.standard_library_usage(name) \
            else "externa o propia del proyecto"
        files = pa.library_files.get(name, [])
        lines = [f"import {name}", "─" * 48,
                 f"Tipo: {tipo}",
                 f"Usos: {pa.libraries[name]} en {len(set(files))} fichero(s)",
                 "Ficheros que la importan:"]
        lines.extend(f"  · {f}" for f in sorted(set(files)))
        self._set_detail("\n".join(lines))

    def _show_block(self, relpath: str, lineno: int):
        fa = self._find_file(relpath)
        if fa is None:
            return
        blk = next((f for f in fa.blocks if f.lineno == lineno), None)
        if blk is None:
            return
        lines = [f"if {blk.name}:", "─" * 48,
                 f"Fichero: {blk.filename}  (línea {blk.lineno})",
                 analyzer.describe_function(blk)]
        self._set_detail("\n".join(lines))

    def _find_file(self, relpath):
        if self.project_analysis is None:
            return None
        return next((f for f in self.project_analysis.files
                     if f.relpath == relpath), None)

    def _set_detail(self, text: str):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    # -- exportación ------------------------------------------------------------
    def export_report(self):
        if self.project_analysis is None:
            messagebox.showinfo(APP_NAME, "No hay proyecto analizado.",
                                parent=self.app.root)
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Texto", "*.txt"), ("JSON", "*.json"), ("Todos", "*.*")],
            parent=self.app.root)
        if not path:
            return
        if path.lower().endswith(".json"):
            data = {
                "root": self.project_analysis.root,
                "files": [{
                    "path": f.relpath,
                    "error": f.error,
                    "imports": sorted(f.imports),
                    "classes": [{"name": c.name, "lineno": c.lineno,
                                 "docstring": c.docstring, "bases": c.bases,
                                 "methods": [{"name": m.name, "lineno": m.lineno,
                                              "signature": m.signature,
                                              "docstring": m.docstring,
                                              "description": analyzer.describe_function(m),
                                              "complexity": m.complexity,
                                              "calls": m.calls}
                                             for m in f.functions if m.parent]}
                                for c in f.classes],
                    "functions": [{"name": m.name, "lineno": m.lineno,
                                   "end_lineno": m.end_lineno,
                                   "signature": m.signature,
                                   "docstring": m.docstring,
                                   "description": analyzer.describe_function(m),
                                   "complexity": m.complexity,
                                   "statements": m.statements,
                                   "returns": m.returns,
                                   "categories": m.categories,
                                   "calls": m.calls}
                                  for m in f.definitions],
                } for f in self.project_analysis.files],
                "libraries": self.project_analysis.libraries,
            }
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        else:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(analyzer.tree_text(self.project_analysis))
        self.app.log_status(f"Informe exportado a {path}")


# ---------------------------------------------------------------------------
# Búsqueda en el proyecto y diálogos
# ---------------------------------------------------------------------------


class SearchDialog(tk.Toplevel):
    """Buscar / reemplazar dentro del editor."""

    def __init__(self, master, app, mode: str):
        super().__init__(master)
        self.app = app
        self.api = app.plugin_manager.api
        self.mode = mode
        self.title("Buscar y reemplazar" if mode == "replace" else "Buscar")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self._matched_editor = None

        frm = ttk.Frame(self, padding=10)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="Buscar:").grid(row=0, column=0, sticky="w")
        self.find_var = tk.StringVar(value=app.get_selection() or "")
        ttk.Entry(frm, textvariable=self.find_var, width=36).grid(
            row=0, column=1, columnspan=2, sticky="ew", pady=2)

        self.replace_row = ttk.Frame(frm)
        if mode == "replace":
            self.replace_row.grid(row=1, column=0, columnspan=3, sticky="ew")
            ttk.Label(self.replace_row, text="Reemplazar:").pack(side="left")
            self.replace_var = tk.StringVar()
            ttk.Entry(self.replace_row, textvariable=self.replace_var, width=30
                      ).pack(side="left", fill="x", expand=True, padx=4)

        opts = ttk.Frame(frm)
        opts.grid(row=2, column=0, columnspan=3, sticky="w")
        self.case_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Coincidir mayúsculas",
                        variable=self.case_var).grid(row=0, column=0)
        self.word_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Palabra completa",
                        variable=self.word_var).grid(row=0, column=1, padx=8)

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=3, sticky="e", pady=(6, 0))
        ttk.Button(btns, text="Buscar siguiente",
                   command=self.find_next).pack(side="left")
        if mode == "replace":
            ttk.Button(btns, text="Reemplazar",
                       command=self.replace_one).pack(side="left", padx=4)
            ttk.Button(btns, text="Reemplazar todo",
                       command=self.replace_all).pack(side="left")
        ttk.Button(btns, text="Cerrar", command=self.destroy).pack(side="left", padx=(4, 0))
        self.find_var.trace_add("write", self._query_changed)
        self.bind("<Return>", lambda e: self.find_next())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        app._center_popup(self)

    def _query_changed(self, *_):
        self._clear_search_match()

    def _clear_search_match(self):
        if self._matched_editor is not None:
            self._matched_editor.tag_remove("search-match", "1.0", "end")
            self._matched_editor.tag_remove("sel", "1.0", "end")
            self._matched_editor = None

    def _pattern(self):
        text = self.find_var.get()
        if not text:
            return None
        flags = 0 if self.case_var.get() else re.IGNORECASE
        if self.word_var.get():
            text = r"\b" + re.escape(text) + r"\b"
        else:
            text = re.escape(text)
        return re.compile(text, flags)

    def find_next(self):
        editor = self.app.editor.current()
        if editor is None:
            return
        pat = self._pattern()
        if pat is None:
            return
        content = editor.get("1.0", "end-1c")
        if self._matched_editor is not None and self._matched_editor is not editor:
            self._clear_search_match()
        matches = editor.tag_ranges("search-match")
        if matches:
            start = editor.index("search-match.last")
        else:
            try:
                start = editor.index("sel.last")
            except tk.TclError:
                start = editor.index("insert")
        pos = self._find_in_text(pat, content, start)
        if pos is None:  # volver a empezar desde el inicio
            pos = self._find_in_text(pat, content, "1.0")
        if pos is None:
            self._clear_search_match()
            self.app.log_status(f"No se encontró: {self.find_var.get()}")
            return
        editor.tag_remove("search-match", "1.0", "end")
        editor.tag_remove("sel", "1.0", "end")
        end = f"{pos}+{len(self.find_var.get())}c"
        editor.tag_add("search-match", pos, end)
        editor.tag_add("sel", pos, end)
        editor.tag_raise("search-match")
        self._matched_editor = editor
        editor.mark_set("insert", pos)
        editor.see(pos)
        self.app.update_cursor_position()

    def _find_in_text(self, pat, content, from_index):
        line, col = (int(x) for x in from_index.split("."))
        lines = content.split("\n")
        start_pos = sum(len(l) + 1 for l in lines[:line - 1]) + col
        for m in pat.finditer(content, start_pos):
            idx = f"{m.start()}"
            line_no = content.count("\n", 0, m.start()) + 1
            col_no = m.start() - (content.rfind("\n", 0, m.start()) + 1)
            return f"{line_no}.{col_no}"
        return None

    def replace_one(self):
        editor = self.app.editor.current()
        if editor is None:
            return
        try:
            sel = editor.get("sel.first", "sel.last")
        except tk.TclError:
            sel = None
        pat = self._pattern()
        if pat is None:
            return
        try:
            start = editor.index("search-match.first")
            end = editor.index("search-match.last")
            sel = editor.get(start, end)
        except tk.TclError:
            start = editor.index("sel.first") if sel is not None else None
            end = editor.index("sel.last") if sel is not None else None
        if start is not None and sel is not None and pat.fullmatch(sel):
            editor.tag_remove("search-match", start, end)
            editor.tag_remove("sel", start, end)
            editor.delete(start, end)
            replacement = self.replace_var.get()
            editor.insert(start, replacement)
            editor.mark_set("insert", f"{start}+{len(replacement)}c")
            self._matched_editor = None
        self.find_next()

    def replace_all(self):
        editor = self.app.editor.current()
        if editor is None:
            return
        pat = self._pattern()
        if pat is None:
            return
        content = editor.get("1.0", "end-1c")
        replacement = self.replace_var.get()
        new_content, count = pat.subn(lambda _match: replacement, content)
        self._clear_search_match()
        if count:
            editor.delete("1.0", "end")
            editor.insert("1.0", new_content)
            editor.edit_modified(True)
            self.app.update_cursor_position()
        self.app.log_status(f"Reemplazos realizados: {count}")


class ProjectSearchDialog(tk.Toplevel):
    """Buscar texto en todos los ficheros del proyecto."""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.title("Buscar en el proyecto")
        self.geometry("620x420")
        self.transient(master)
        self.attributes("-topmost", True)

        frm = ttk.Frame(self, padding=8)
        frm.pack(fill="both", expand=True)
        top = ttk.Frame(frm)
        top.pack(fill="x")
        ttk.Label(top, text="Texto:").pack(side="left")
        self.query = tk.StringVar()
        entry = ttk.Entry(top, textvariable=self.query)
        entry.pack(side="left", fill="x", expand=True, padx=4)
        entry.bind("<Return>", lambda e: self.run_search())
        ttk.Button(top, text="Buscar", command=self.run_search).pack(side="left")

        self.results = tk.Listbox(frm, font=("Consolas", 9))
        self.results.pack(fill="both", expand=True, pady=6)
        self.results.bind("<ButtonRelease-1>", self.open_result)
        self.results.bind("<Return>", self.open_result)
        self.status = ttk.Label(frm, text="")
        self.status.pack(anchor="w")
        app._center_popup(self)
        self.lift()

    def run_search(self):
        self.results.delete(0, "end")
        self._hits = []
        query = self.query.get()
        root = self.app.project_path
        if not query or not root:
            return
        count = 0
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        open_editors = {
            os.path.normcase(os.path.abspath(path)): editor
            for path, editor in self.app.editor.pages.items()
            if not path.startswith("<sin título")
        }
        for path in analyzer.iter_project_files(root):
            if not path.lower().endswith(analyzer.PY_SUFFIXES):
                continue
            try:
                editor = open_editors.get(os.path.normcase(os.path.abspath(path)))
                if editor is not None:
                    lines = editor.get("1.0", "end-1c").splitlines()
                else:
                    with open(path, "r", encoding="utf-8", errors="replace") as fh:
                        lines = fh.read().splitlines()
                for lineno, line in enumerate(lines, 1):
                    match = pattern.search(line)
                    if match:
                        rel = os.path.relpath(path, root)
                        self._hits.append((path, lineno, match.start(), match.end()))
                        self.results.insert(
                            "end", f"{rel}:{lineno}:{match.start() + 1}: {line.strip()[:90]}")
                        count += 1
            except OSError:
                continue
        self.status.configure(text=f"{count} coincidencia(s)")

    def open_result(self, event=None):
        sel = self.results.curselection()
        if not sel:
            return
        path, lineno, column, end_column = self._hits[sel[0]]
        editor = self.app.open_file(path)
        editor.tag_remove("search-match", "1.0", "end")
        editor.tag_remove("sel", "1.0", "end")
        start = f"{lineno}.{column}"
        end = f"{start}+{end_column - column}c"
        editor.tag_add("search-match", start, end)
        editor.tag_add("sel", start, end)
        editor.tag_raise("search-match")
        editor.mark_set("insert", start)
        self.app._scroll_visible(start)


class PythonPackagesDialog(tk.Toplevel):
    """Instala y desinstala paquetes en el entorno del proyecto actual."""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.runtime = PythonRuntime(PYTHON_EXECUTABLE, LIBRARIES_DIR)
        self.title("Paquetes Python de TurboPy")
        self.geometry("480x420")
        self.transient(master)

        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Paquetes instalados en librerias/").pack(anchor="w")
        self.packages = tk.Listbox(frame, height=12, exportselection=False)
        self.packages.pack(fill="both", expand=True, pady=(6, 8))

        controls = ttk.Frame(frame)
        controls.pack(fill="x")
        self.package_name = tk.StringVar()
        self.package_entry = ttk.Entry(controls, textvariable=self.package_name)
        self.package_entry.pack(side="left", fill="x", expand=True)
        self.package_entry.bind("<Return>", lambda _event: self.install())
        self.install_button = ttk.Button(
            controls, text="Instalar", command=self.install
        )
        self.install_button.pack(side="left", padx=(6, 0))
        self.remove_button = ttk.Button(
            controls, text="Desinstalar seleccionado", command=self.uninstall
        )
        self.remove_button.pack(side="left", padx=(6, 0))

        self.status = tk.StringVar(value="Preparando Python del proyecto…")
        ttk.Label(frame, textvariable=self.status).pack(anchor="w", pady=(8, 0))
        app._center_popup(self)
        self.refresh()

    def _set_busy(self, busy: bool, message: str):
        state = "disabled" if busy else "normal"
        self.install_button.configure(state=state)
        self.remove_button.configure(state=state)
        self.package_entry.configure(state=state)
        self.status.set(message)

    def refresh(self):
        self._set_busy(True, "Preparando Python y leyendo paquetes…")

        def load():
            self.runtime.ensure_installed()
            return self.runtime.list_packages()

        self.app._run_async(load, self._show_packages)

    def _show_packages(self, packages, error):
        if not self.winfo_exists():
            return
        self._set_busy(False, "No se pudo cargar la lista." if error else "Listo")
        if error:
            messagebox.showerror(APP_NAME, str(error), parent=self)
            return
        self.packages.delete(0, "end")
        for package in packages:
            self.packages.insert("end", f"{package['name']}  {package['version']}")

    def install(self):
        package = self.package_name.get().strip()
        if not package:
            return
        self._set_busy(True, f"Instalando {package}…")

        def install_package():
            self.runtime.ensure_installed()
            return self.runtime.install_package(package)

        self.app._run_async(install_package, self._package_changed)

    def uninstall(self):
        selection = self.packages.curselection()
        if not selection:
            return
        package = self.packages.get(selection[0]).rsplit("  ", 1)[0]
        self._set_busy(True, f"Desinstalando {package}…")
        self.app._run_async(
            lambda: self.runtime.uninstall_package(package), self._package_changed
        )

    def _package_changed(self, _output, error):
        if not self.winfo_exists():
            return
        if error:
            self._set_busy(False, "La operacion ha fallado.")
            messagebox.showerror(APP_NAME, str(error), parent=self)
            return
        self.package_name.set("")
        self.refresh()


# ---------------------------------------------------------------------------
# Aplicación
# ---------------------------------------------------------------------------


class TurboPyApp:
    VERSION = APP_VERSION

    def __init__(self, root: tk.Tk, project_path: str | None = None):
        self.root = root
        root.title(APP_NAME)
        root.geometry("1280x800")
        root.minsize(800, 500)

        self.project_path = None
        self.font_size = 11
        self._last_search_term = ""
        self._plugin_items: list[tuple] = []
        self._running_processes: set = set()

        self._configure_styles()
        self._build_layout()
        self.editor = NotebookEditor(self.main_area, self)
        self.editor.grid(row=0, column=0, sticky="nsew")

        self.plugin_manager = PluginManager(app=self, plugin_dirs=self._plugin_dirs())
        self._load_plugins()

        if project_path:
            self.open_project(project_path)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind_all("<Control-equal>", lambda e: self.zoom(1))
        root.bind_all("<Control-minus>", lambda e: self.zoom(-1))
        root.bind_all("<Control-0>", lambda e: self.zoom(0))
        self._center_window()

    # -- configuración visual --------------------------------------------------
    def _configure_styles(self):
        style = ttk.Style()
        try:
            theme = ("vista" if sys.platform == "win32"
                     and "vista" in style.theme_names() else "clam")
            style.theme_use(theme)
        except tk.TclError:
            pass
        style.configure("TNotebook.Tab", padding=(10, 4))
        style.configure("Status.TLabel", padding=(8, 3))
        style.configure("Treeview", rowheight=22)

    def _plugin_dirs(self) -> list[str]:
        here = os.path.dirname(os.path.abspath(__file__))
        dirs = [os.path.join(here, "plugins")]
        user_dir = os.path.join(os.path.expanduser("~"), f".{APP_NAME}", "plugins")
        dirs.append(user_dir)
        return dirs

    # -- construcción de la interfaz --------------------------------------------
    def _build_layout(self):
        # menú
        menubar = tk.Menu(self.root)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Nuevo fichero", accelerator="Ctrl+N",
                              command=self.new_file)
        file_menu.add_command(label="Abrir fichero…", accelerator="Ctrl+O",
                              command=self.open_file_dialog)
        file_menu.add_command(label="Abrir carpeta…", accelerator="Ctrl+K Ctrl+O",
                              command=self.open_folder_dialog)
        file_menu.add_separator()
        file_menu.add_command(label="Guardar", accelerator="Ctrl+S",
                              command=self.save_file)
        file_menu.add_command(label="Guardar como…", accelerator="Ctrl+Shift+S",
                              command=lambda: self.save_file(save_as=True))
        file_menu.add_command(label="Cerrar fichero", accelerator="Ctrl+W",
                              command=lambda: self.editor.close_current())
        file_menu.add_separator()
        file_menu.add_command(label="Salir", accelerator="Alt+F4",
                              command=self._on_close)
        menubar.add_cascade(label="Archivo", menu=file_menu)

        edit_menu = tk.Menu(menubar, tearoff=0)
        edit_menu.add_command(label="Deshacer", accelerator="Ctrl+Z",
                              command=self._undo)
        edit_menu.add_command(label="Rehacer", accelerator="Ctrl+Y",
                              command=self._redo)
        edit_menu.add_separator()
        edit_menu.add_command(label="Cortar", accelerator="Ctrl+X",
                              command=self._cut)
        edit_menu.add_command(label="Copiar", accelerator="Ctrl+C",
                              command=self._copy)
        edit_menu.add_command(label="Pegar", accelerator="Ctrl+V",
                              command=self._paste)
        edit_menu.add_separator()
        edit_menu.add_command(label="Buscar…", accelerator="Ctrl+F",
                              command=self.search_dialog)
        edit_menu.add_command(label="Buscar y reemplazar…", accelerator="Ctrl+H",
                              command=self.replace_dialog)
        edit_menu.add_command(label="Ir a línea…", accelerator="Ctrl+G",
                              command=self.go_to_line_dialog)
        edit_menu.add_command(label="Buscar en el proyecto…",
                              accelerator="Ctrl+Shift+F",
                              command=self.project_search_dialog)
        menubar.add_cascade(label="Editar", menu=edit_menu)

        proj_menu = tk.Menu(menubar, tearoff=0)
        proj_menu.add_command(label="Abrir carpeta…",
                              command=self.open_folder_dialog)
        proj_menu.add_command(label="Re-analizar proyecto",
                              command=self.refresh_analysis)
        proj_menu.add_separator()
        proj_menu.add_command(label="Ejecutar proyecto",
                              command=self.run_project)
        proj_menu.add_command(label="Paquetes Python…",
                              command=self.manage_python_packages)
        proj_menu.add_separator()
        proj_menu.add_command(label="Exportar informe de análisis…",
                              command=self.export_report)
        menubar.add_cascade(label="Proyecto", menu=proj_menu)

        self.plugin_menu = tk.Menu(menubar, tearoff=0)
        self.plugin_menu.add_command(label="Recargar plugins…",
                                command=self.reload_plugins)
        self.plugin_menu.add_command(label="Cargar plugin desde fichero…",
                                command=self.load_plugin_dialog)
        menubar.add_cascade(label="Plugins", menu=self.plugin_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Acerca de turbopy", command=self.about)
        menubar.add_cascade(label="Ayuda", menu=help_menu)
        self.root.configure(menu=menubar)

        # área principal con panel lateral
        self.main_area = ttk.Frame(self.root)
        self.main_area.pack(fill="both", expand=True)
        self.main_area.rowconfigure(0, weight=1)
        self.main_area.columnconfigure(0, weight=5)
        self.main_area.columnconfigure(1, weight=2)

        self.analysis_panel = AnalysisPanel(self.main_area, self)
        self.analysis_panel.grid(row=0, column=1, sticky="nsew", padx=(2, 0))

        # barra de estado
        status = ttk.Frame(self.root)
        status.pack(side="bottom", fill="x")
        self.status_var = tk.StringVar(value="Listo")
        ttk.Label(status, textvariable=self.status_var,
                  style="Status.TLabel").pack(side="left")
        self.position_var = tk.StringVar(value="Ln 1, Col 1")
        ttk.Label(status, textvariable=self.position_var,
                  style="Status.TLabel").pack(side="right")
        self._bind_shortcuts()

    def _center_window(self):
        self.root.update_idletasks()
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        min_width = min(800, screen_width)
        min_height = min(500, screen_height)
        width = min(max(self.root.winfo_width(), min_width), screen_width)
        height = min(max(self.root.winfo_height(), min_height), screen_height)
        self.root.minsize(min_width, min_height)
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _center_popup(self, window: tk.Toplevel):
        """Centra una ventana emergente respecto al formulario principal."""
        window.transient(self.root)
        window.lift(self.root)
        self.root.update_idletasks()
        window.update_idletasks()

        width = window.winfo_reqwidth()
        height = window.winfo_reqheight()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
        screen_width = window.winfo_screenwidth()
        screen_height = window.winfo_screenheight()
        x = max(0, min(x, screen_width - width))
        y = max(0, min(y, screen_height - height))
        window.geometry(f"+{x}+{y}")

        def position_mapped_popup(event=None):
            if (event is not None and event.widget is not window) or not window.winfo_exists():
                return
            if not window.winfo_ismapped():
                return
            self.root.update_idletasks()
            window.update_idletasks()
            width = window.winfo_width()
            height = window.winfo_height()
            target_x = self.root.winfo_rootx() + self.root.winfo_width() // 2
            target_y = self.root.winfo_rooty() + self.root.winfo_height() // 2
            x = window.winfo_x() + target_x - (window.winfo_rootx() + width // 2)
            y = window.winfo_y() + target_y - (window.winfo_rooty() + height // 2)
            x = max(0, min(x, screen_width - width))
            y = max(0, min(y, screen_height - height))
            window.geometry(f"+{x}+{y}")

        def on_popup_mapped(event):
            if event.widget is window:
                window.unbind("<Map>", map_binding)
                window.after(50, position_mapped_popup)

        map_binding = window.bind("<Map>", on_popup_mapped, add="+")
        if window.winfo_ismapped():
            window.unbind("<Map>", map_binding)
            window.after(50, position_mapped_popup)

    def _bind_shortcuts(self):
        b = self.root.bind
        b("<Control-n>", lambda e: self.new_file())
        b("<Control-o>", lambda e: self.open_file_dialog())
        b("<Control-s>", lambda e: self.save_file())
        b("<Control-Shift-s>", lambda e: self.save_file(save_as=True))
        b("<Control-w>", lambda e: self.editor.close_current())
        b("<Control-f>", lambda e: self.search_dialog())
        b("<Control-h>", lambda e: self.replace_dialog())
        b("<Control-g>", lambda e: self.go_to_line_dialog())
        b("<Control-Shift-f>", lambda e: self.project_search_dialog())
        b("<Control-b>", lambda e: self.refresh_analysis())
        b("<Control-z>", lambda e: self._undo())
        b("<Control-y>", lambda e: self._redo())

    # -- comandos de ficheros ----------------------------------------------------
    def new_file(self):
        text = self.editor.new_file()
        text.highlight()
        self._set_window_title()

    def open_file_dialog(self):
        path = filedialog.askopenfilename(
            filetypes=[("Python", "*.py *.pyw *.pyi"),
                       ("Texto", "*.txt *.md"), ("Todos", "*.*")],
            parent=self.root)
        if path:
            self.open_file(path)

    def open_file(self, path: str):
        text = self.editor.open_file(path)
        text.focus_set()
        self.refresh_analysis()
        self._set_window_title()
        self.log_status(f"Abierto: {os.path.basename(path)}")
        return text

    def open_folder_dialog(self):
        path = filedialog.askdirectory(parent=self.root)
        if path:
            self.open_project(path)

    def open_project(self, path: str):
        path = os.path.abspath(path)
        if not os.path.isdir(path):
            messagebox.showerror(APP_NAME, "La carpeta no existe.",
                                 parent=self.root)
            return
        self.project_path = path
        self.refresh_analysis()
        self.log_status(f"Proyecto abierto: {path}")
        self._set_window_title()

    def _run_async(self, work, callback):
        """Ejecuta una tarea lenta fuera del hilo de la interfaz."""
        results = queue.Queue()

        def worker():
            try:
                result, error = work(), None
            except Exception as exc:
                result, error = None, exc
            results.put((result, error))

        def deliver():
            try:
                result, error = results.get_nowait()
            except queue.Empty:
                try:
                    self.root.after(50, deliver)
                except tk.TclError:
                    pass
                return
            callback(result, error)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(50, deliver)

    def _require_project(self) -> bool:
        if self.project_path:
            return True
        messagebox.showinfo(APP_NAME, "Abre una carpeta de proyecto primero.",
                            parent=self.root)
        return False

    def manage_python_packages(self):
        if self._require_project():
            PythonPackagesDialog(self.root, self)

    def run_project(self):
        if not self._require_project():
            return

        project = self.project_path
        editor = self.editor.current()
        script = self.editor._path_of(editor) if editor else None
        if script and not script.lower().endswith(".py"):
            script = None
        if script and editor._dirty:
            if not messagebox.askyesno(
                    APP_NAME, "El fichero activo tiene cambios sin guardar. ¿Guardarlo antes de ejecutar?",
                    parent=self.root):
                return
            if self.save_file(editor) is None:
                return
            script = self.editor._path_of(editor)

        if not script or not os.path.isfile(script):
            script = next((os.path.join(project, name) for name in
                           ("main.py", "app.py", "__main__.py")
                           if os.path.isfile(os.path.join(project, name))), None)
        if script:
            try:
                if os.path.commonpath((os.path.abspath(project),
                                       os.path.abspath(script))) != os.path.abspath(project):
                    script = None
            except ValueError:
                script = None
        if not script:
            script = filedialog.askopenfilename(
                title="Seleccionar programa Python del proyecto",
                initialdir=project,
                filetypes=[("Python", "*.py"), ("Todos", "*.*")],
                parent=self.root,
            )
            if not script:
                return
            try:
                if os.path.commonpath((os.path.abspath(project),
                                       os.path.abspath(script))) != os.path.abspath(project):
                    messagebox.showerror(APP_NAME, "El programa debe estar dentro del proyecto.",
                                         parent=self.root)
                    return
            except ValueError:
                messagebox.showerror(APP_NAME, "El programa debe estar dentro del proyecto.",
                                     parent=self.root)
                return

        output = tk.Toplevel(self.root)
        output.title(f"Ejecución: {os.path.relpath(script, project)}")
        output.geometry("760x440")
        output.transient(self.root)
        frame = ttk.Frame(output, padding=8)
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="none", font=("Consolas", 10), state="disabled")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        controls = ttk.Frame(output, padding=(8, 0, 8, 6))
        controls.pack(fill="x")
        command = tk.StringVar()
        input_entry = ttk.Entry(controls, textvariable=command)
        input_entry.pack(side="left", fill="x", expand=True)
        send_button = ttk.Button(controls, text="Enviar")
        send_button.pack(side="left", padx=(6, 0))
        stop_button = ttk.Button(controls, text="Detener", state="disabled")
        stop_button.pack(side="left", padx=(6, 0))
        status = tk.StringVar(value="Preparando el Python independiente…")
        ttk.Label(output, textvariable=status, anchor="w", padding=(8, 4)).pack(fill="x")
        self._center_popup(output)
        state = {"process": None, "events": queue.Queue()}

        def append_output(content: str):
            text.configure(state="normal")
            text.insert("end", content)
            text.configure(state="disabled")
            text.see("end")

        def send_input(_event=None):
            process = state["process"]
            if not process or process.poll() is not None:
                return
            try:
                process.stdin.write(command.get() + "\n")
                process.stdin.flush()
                command.set("")
            except (OSError, ValueError):
                status.set("El programa ya no acepta entrada.")
            return "break"

        def stop_program():
            process = state["process"]
            if process and process.poll() is None:
                process.terminate()
                status.set("Deteniendo el programa…")

        input_entry.bind("<Return>", send_input)
        send_button.configure(command=send_input)
        stop_button.configure(command=stop_program)

        def close_output():
            stop_program()
            output.destroy()

        output.protocol("WM_DELETE_WINDOW", close_output)

        def execute():
            runtime = PythonRuntime(PYTHON_EXECUTABLE, LIBRARIES_DIR)
            version = runtime.ensure_installed()
            return version, runtime.start_script(script, working_directory=project)

        def finished(result, error):
            if not output.winfo_exists():
                return
            if error:
                append_output(str(error))
                status.set("No se pudo ejecutar el programa.")
            else:
                version, process = result
                state["process"] = process
                self._running_processes.add(process)
                status.set(f"Python {version} · programa en ejecucion")
                input_entry.focus_set()

                def read_output():
                    for line in process.stdout:
                        state["events"].put(("output", line))
                    state["events"].put(("exit", process.wait()))

                threading.Thread(target=read_output, daemon=True).start()

                def poll_output():
                    if not output.winfo_exists():
                        return
                    while True:
                        try:
                            kind, value = state["events"].get_nowait()
                        except queue.Empty:
                            break
                        if kind == "output":
                            append_output(value)
                        else:
                            self._running_processes.discard(process)
                            input_entry.configure(state="disabled")
                            send_button.configure(state="disabled")
                            stop_button.configure(state="disabled")
                            status.set(
                                f"Python {version} · codigo de salida {value}"
                            )
                    if process.poll() is None:
                        stop_button.configure(state="normal")
                    if process.poll() is None or not state["events"].empty():
                        output.after(50, poll_output)

                output.after(50, poll_output)

        self.log_status(f"Ejecutando {os.path.basename(script)}…")
        self._run_async(execute, finished)

    def save_file(self, text=None, save_as: bool = False):
        """Guarda y devuelve el widget editor vigente (o None si se cancela)."""
        return self.editor.save(text, save_as=save_as)

    def close_file(self):
        self.editor.close_current()

    # -- acciones de edición -------------------------------------------------------
    def _scroll_visible(self, index: str):
        """Mueve el cursor y garantiza que la línea quede visible."""
        ed = self.editor.current()
        if ed is None:
            return
        try:
            ed.mark_set("insert", index)
        except tk.TclError:
            return
        # «see» marca la línea como visible; se refrescan los números
        # tanto de inmediato como en el siguiente ciclo de eventos, porque
        # el primer «see» puede ejecutarse antes de que el Text mapee.
        ed.see(index)
        ed._refresh_line_numbers()
        ed._schedule_line_numbers()
        self.update_cursor_position()
        try:
            ed._line_numbers.yview_moveto(ed.yview()[0])
        except tk.TclError:
            pass

    def _undo(self):
        ed = self.editor.current()
        if ed:
            try:
                ed.edit_undo()
            except tk.TclError:
                pass
            self.update_cursor_position()

    def _redo(self):
        ed = self.editor.current()
        if ed:
            try:
                ed.edit_redo()
            except tk.TclError:
                pass
            self.update_cursor_position()

    def _cut(self):
        ed = self.editor.current()
        if ed:
            ed.event_generate("<<Cut>>")
            self.update_cursor_position()

    def _copy(self):
        ed = self.editor.current()
        if ed:
            ed.event_generate("<<Copy>>")

    def _paste(self):
        ed = self.editor.current()
        if ed:
            ed.event_generate("<<Paste>>")
            self.update_cursor_position()

    def get_selection(self) -> str:
        ed = self.editor.current()
        if ed is None:
            return ""
        try:
            return ed.get("sel.first", "sel.last")
        except tk.TclError:
            return ""

    def search_dialog(self):
        SearchDialog(self.root, self, "find")

    def replace_dialog(self):
        SearchDialog(self.root, self, "replace")

    def project_search_dialog(self):
        ProjectSearchDialog(self.root, self)

    def go_to_line_dialog(self):
        ed = self.editor.current()
        if ed is None:
            return
        dlg = tk.Toplevel(self.root)
        dlg.title("Ir a línea")
        dlg.attributes("-topmost", True)
        dlg.resizable(False, False)
        frm = ttk.Frame(dlg, padding=10)
        frm.pack()
        var = tk.StringVar(value="1")
        ttk.Label(frm, text="Número de línea:").pack(side="left")
        entry = ttk.Entry(frm, textvariable=var, width=8)
        entry.pack(side="left", padx=4)
        entry.focus_set()

        def go(event=None):
            try:
                lineno = max(1, int(var.get()))
                self._scroll_visible(f"{lineno}.0")
                ed.focus_set()
            except (tk.TclError, ValueError):
                pass
            dlg.destroy()

        ttk.Button(frm, text="Ir", command=go).pack(side="left")
        entry.bind("<Return>", go)
        self._center_popup(dlg)

    # -- zoom -------------------------------------------------------------------
    def zoom(self, direction: int):
        if direction == 0:
            self.font_size = 11
        else:
            self.font_size = max(8, min(28, self.font_size + direction))
        for text in self.editor.pages.values():
            text.set_font_size(self.font_size)
            text.highlight()
        self.log_status(f"Tamaño de fuente: {self.font_size}")

    # -- estado -------------------------------------------------------------------
    def log_status(self, message: str):
        self.status_var.set(message)

    def set_status(self, message: str):
        """Usada por plugins vía API."""
        self.log_status(message)

    def log_plugin_message(self, message: str):
        print(f"[plugin] {message}")

    def update_cursor_position(self):
        ed = self.editor.current()
        if ed is None:
            self.position_var.set("Ln -, Col -")
            return
        idx = ed.index("insert")
        line, col = idx.split(".")
        self.position_var.set(f"Ln {line}, Col {int(col) + 1}")
        ed._schedule_line_numbers()

    def _go_to_line(self, lineno: int):
        """Ir a una línea: mueve el cursor y la deja visible."""
        ed = self.editor.current()
        if ed is None:
            return
        self._scroll_visible(f"{max(1, int(lineno))}.0")
        ed.focus_set()

    def on_tab_changed(self):
        ed = self.editor.current()
        if ed is not None:
            ed.focus_set()
            ed.highlight()
        self.update_cursor_position()

    def editor_modified_changed(self):
        self.editor._set_modified_marker()
        self._set_window_title()
        ed = self.editor.current()
        if ed is not None:
            ed._schedule_line_numbers()

    def _set_window_title(self):
        name = None
        ed = self.editor.current()
        if ed is not None:
            for path, text in self.editor.pages.items():
                if text is ed:
                    name = ("Sin título" if path.startswith("<sin título")
                            else os.path.basename(path))
        title = APP_NAME
        if name:
            title = f"{name}{' ●' if ed and ed._dirty else ''} — {APP_NAME}"
        self.root.title(title)

    def _on_close(self):
        # avisar de ficheros sin guardar
        for text in list(self.editor.pages.values()):
            if text._dirty:
                name = self.editor._tab_name(text) or "sin título"
                answer = messagebox.askyesnocancel(
                    APP_NAME, f"¿Guardar cambios de {name}?",
                    parent=self.root)
                if answer is None:
                    return
                if answer:
                    if self.editor.save(text) is None:
                        return
        for process in tuple(self._running_processes):
            if process.poll() is None:
                process.terminate()
        self.root.destroy()

    # -- análisis -----------------------------------------------------------------
    def refresh_analysis(self):
        self.analysis_panel.rebuild()

    def export_report(self):
        self.analysis_panel.export_report()

    # -- plugins -------------------------------------------------------------------
    def _load_plugins(self):
        for path in self.plugin_manager.discover():
            info = self.plugin_manager.load_file(path)
            self._register_plugin_ui(info)
        for name, info in self.plugin_manager.plugins.items():
            if info.error:
                self.log_status(f"Plugin «{name}» falló: {info.error.splitlines()[0]}")

    def _register_plugin_ui(self, info):
        """Añade las entradas de menú/comandos que registró el plugin."""
        for label, callback in info.menu_entries:
            self.plugin_menu.add_separator()
            self.plugin_menu.add_command(label=label, command=callback)
            self._plugin_items.append((label, callback))
        for cname, cb in info.commands.items():
            self._plugin_items.append((cname, cb))

    def register_plugin_menu_item(self, label: str, callback):
        self.plugin_menu.add_separator()
        self.plugin_menu.add_command(label=f"[plugin] {label}", command=callback)
        self._plugin_items.append((label, callback))

    def register_plugin_command(self, name: str, callback):
        self._plugin_items.append((name, callback))

    def reload_plugins(self):
        for name in list(self.plugin_manager.plugins):
            self.plugin_manager.unload(name)
        self._plugin_items.clear()
        # reconstruir menú de plugins
        for path in self.plugin_manager.discover():
            info = self.plugin_manager.load_file(path)
            self._register_plugin_ui(info)
        self.log_status(f"Plugins recargados: {len(self.plugin_manager.plugins)}")

    def load_plugin_dialog(self):
        path = filedialog.askopenfilename(
            filetypes=[("Plugin Python", "*.py"), ("Todos", "*.*")],
            parent=self.root)
        if not path:
            return
        info = self.plugin_manager.load_file(path)
        self._register_plugin_ui(info)
        if info.error:
            messagebox.showerror(APP_NAME, f"Error al cargar el plugin:\n{info.error}",
                                 parent=self.root)
        else:
            self.log_status(f"Plugin cargado: {info.name}")

    def _on_plugin_loaded(self, name, info):
        return info

    def show_info(self, title: str, message: str):
        messagebox.showinfo(title, message, parent=self.root)

    def about(self):
        plugins = ", ".join(self.plugin_manager.plugins) or "ninguno"
        messagebox.showinfo(
            f"Acerca de {APP_NAME}",
            f"{APP_NAME} {APP_VERSION}\n\n"
            "Editor de desarrollo para Python con analizador de código y plugins.\n\n"
            f"Plugins cargados: {plugins}", parent=self.root)

    # -- API pública usada por plugins --------------------------------------------
    def get_editor_text(self) -> str:
        ed = self.editor.current()
        return ed.get("1.0", "end-1c") if ed else ""


# ---------------------------------------------------------------------------
# Punto de entrada
# ---------------------------------------------------------------------------


def _safe_print(text: str):
    """Imprime en consolas Windows con codificaciones limitadas."""
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def main_cli(argv: list[str]) -> int:
    """Modo línea de comandos del analizador:
    turbopy.py --analyze CARPETA [-o INFORME] [--json]
    """
    target = None
    output = None
    as_json = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--analyze":
            i += 1
            if i >= len(argv):
                print("Uso: turbopy.py --analyze CARPETA [-o INFORME] [--json]")
                return 2
            target = argv[i]
        elif arg == "-o" and i + 1 < len(argv):
            i += 1
            output = argv[i]
        elif arg == "--json":
            as_json = True
        else:
            print(f"Opción desconocida: {arg}")
            return 2
        i += 1
    if target is None:
        print("Indica la carpeta a analizar: turbopy.py --analyze CARPETA")
        return 2
    if not os.path.isdir(target):
        print(f"No es una carpeta válida: {target}")
        return 2

    pa = analyzer.analyze_project(target)
    if as_json:
        data = {
            "root": pa.root,
            "files": [{
                "path": f.relpath,
                "error": f.error,
                "imports": sorted(f.imports),
                "classes": [{"name": c.name, "bases": c.bases,
                             "docstring": c.docstring, "lineno": c.lineno}
                            for c in f.classes],
                "functions": [{"name": m.name, "lineno": m.lineno,
                               "signature": m.signature,
                               "docstring": m.docstring,
                               "description": analyzer.describe_function(m),
                               "complexity": m.complexity,
                               "calls": m.calls, "categories": m.categories}
                              for m in f.definitions],
            } for f in pa.files],
            "libraries": pa.libraries,
        }
        text = json.dumps(data, ensure_ascii=False, indent=2)
    else:
        text = analyzer.tree_text(pa)

    if output:
        with open(output, "w", encoding="utf-8") as fh:
            fh.write(text)
        _safe_print(f"Informe escrito en: {output}")
    else:
        _safe_print(text)
    return 0


def main(argv: list[str] | None = None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--analyze" in argv:
        return main_cli(argv)

    project = None
    for arg in argv:
        if not arg.startswith("-") and os.path.isdir(arg):
            project = arg
            break

    root = tk.Tk()
    app = TurboPyApp(root, project_path=project)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
