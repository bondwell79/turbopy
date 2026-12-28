# -*- coding: utf-8 -*-
"""
turbopy — editor de desarrollo para Python
==========================================

Aplicación principal: GUI construida sobre tkinter.
Programado por Rubén Pastor.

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
import shutil
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import analyzer
from core.plugin_manager import PluginManager, PluginInfo, TurboPyAPI
from core.python_runtime import PythonRuntime
from core.step_debugger import ProjectSimulator

APP_NAME = "turbopy"
APP_VERSION = "1.0.12"
AUTHOR = "Rubén Pastor"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROGRAM_DIR = (os.path.dirname(os.path.abspath(sys.executable))
               if getattr(sys, "frozen", False) else APP_DIR)
PYTHON_DIR = os.path.join(APP_DIR, "python")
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
                         font=(app.editor_font_family, app.font_size),
                         tabs=("4c",), **kw)
        self.app = app
        self._font_family = app.editor_font_family
        self._saved_content = ""
        # Fuentes compartidas (permiten cambiar el tamaño con el zoom).
        import tkinter.font as tkfont
        self._fonts = {
            key: tkfont.Font(family=self._font_family, size=app.font_size, weight=weight,
                             slant=slant)
            for key, (weight, slant) in {
                "normal": ("normal", "roman"),
                "bold": ("bold", "roman"),
                "italic": ("normal", "italic"),
                "bolditalic": ("bold", "italic"),
            }.items()
        }
        self.configure(font=self._fonts["normal"])
        self._line_numbers = tk.Canvas(
            master, width=48, background="#f3f3f3", highlightthickness=0,
            borderwidth=0, takefocus=0)
        self._gutter_foreground = "#8a8a8a"
        self._line_number_after_id = None
        self._highlight_after_id = None
        self._updating = False

        self.tag_configure("sel", background="#add6ff")
        self.tag_configure("search-match", background="#ffd866",
                           foreground="#202124")
        self.tag_configure("selection-match", background="#ffd866",
                           foreground="#202124")
        self.tag_configure("code-jump", background="#fff0a8")
        self._context_menu = tk.Menu(self, tearoff=0)
        self._context_menu.add_command(
            label="Copiar", command=lambda: self.event_generate("<<Copy>>"))
        self._context_menu.add_command(
            label="Cortar", command=lambda: self.event_generate("<<Cut>>"))
        self._context_menu.add_command(
            label="Pegar", command=lambda: self.event_generate("<<Paste>>"))
        self._context_menu.add_separator()
        self._context_menu.add_command(
            label="Mostrar en el explorador", command=self._show_in_explorer)
        self._context_menu.add_command(
            label="Cerrar submenú", command=self._context_menu.unpost)
        named = self._fonts
        for name, (color, extra) in STYLE_COLORS.items():
            cfg = {"foreground": color}
            font_key = extra.get("font")
            if font_key:
                cfg["font"] = named.get(font_key, named["normal"])
            self.tag_configure(name, **cfg)
        self.tag_raise("search-match")
        self.tag_raise("selection-match")
        self.tag_raise("sel")

        vsb = ttk.Scrollbar(master, orient="vertical", command=self.yview)
        hsb = ttk.Scrollbar(master, orient="horizontal", command=self.xview)
        self._y_scrollbar_cmd = vsb.set
        self.configure(yscrollcommand=self._on_yscroll,
                       xscrollcommand=hsb.set)
        self._vsb = vsb

        self._line_numbers.grid(in_=master, row=0, column=0, sticky="ns")
        self.grid(in_=master, row=0, column=1, sticky="nsew")
        vsb.grid(in_=master, row=0, column=2, sticky="ns")
        hsb.grid(in_=master, row=1, column=1, sticky="ew")
        master.rowconfigure(0, weight=1)
        master.columnconfigure(1, weight=1)

        self.bind("<KeyRelease>", self._on_key_release)
        self.bind("<ButtonRelease-1>", self._on_button_release)
        self.bind("<Button-3>", self._on_context_menu)
        self.bind("<MouseWheel>", self._on_wheel)          # Windows
        self.bind("<Button-4>", self._on_wheel_linux)      # Linux
        self.bind("<Button-5>", self._on_wheel_linux)
        self.bind("<Configure>", self._on_editor_configure, add="+")
        self._line_numbers.bind("<Configure>", self._on_gutter_configure,
                                add="+")
        self.bind("<Control-z>", self._undo, add="+")
        self.bind("<Control-y>", self._redo, add="+")
        self.bind("<Control-Shift-Z>", self._redo, add="+")
        self.bind("<<Modified>>", self._on_modified)
        self._dirty = False
        self.apply_theme(self.app._palette())

    def set_font_size(self, size: int):
        """Cambia el tamaño de fuente del editor y sus números de línea."""
        for font in self._fonts.values():
            font.configure(size=size)
        self._schedule_line_numbers()

    def set_font_family(self, family: str):
        """Cambia la familia tipográfica del editor."""
        self._font_family = family
        for font in self._fonts.values():
            font.configure(family=family)

    def apply_theme(self, palette):
        self.configure(background=palette["editor_bg"],
                       foreground=palette["editor_fg"],
                       insertbackground=palette["editor_fg"],
                       selectbackground=palette["selection"],
                       selectforeground=palette["selection_fg"])
        self._line_numbers.configure(background=palette["gutter_bg"])
        self._gutter_foreground = palette["gutter_fg"]
        self.tag_configure("sel", background=palette["selection"],
                           foreground=palette["selection_fg"])
        self.tag_configure("search-match", background=palette["search_match"],
                           foreground=palette["editor_fg"])
        self.tag_configure("selection-match",
                           background=palette["search_match"],
                           foreground=palette["editor_fg"])
        self.tag_configure("code-jump", background=palette["code_jump"])
        for name, (light_color, _extra) in STYLE_COLORS.items():
            color = (palette["syntax"].get(name, light_color)
                     if palette["mode"] == "noche" else light_color)
            self.tag_configure(name, foreground=color)

    def is_python_file(self) -> bool:
        path = self.app.editor._path_of(self)
        return bool(path and os.path.splitext(path)[1].lower()
                    in {".py", ".pyw", ".pyi"})

    def _undo(self, event=None):
        try:
            self.edit_undo()
        except tk.TclError:
            pass
        self.app.update_cursor_position()
        return "break"

    def _redo(self, event=None):
        try:
            self.edit_redo()
        except tk.TclError:
            pass
        self.app.update_cursor_position()
        return "break"

    def highlight_range(self, start_line: int, end_line: int):
        """Resalta un bloque y lleva el cursor a su primera línea."""
        start_line = max(1, start_line)
        end_line = max(start_line, end_line)
        self.tag_remove("code-jump", "1.0", "end")
        self.tag_add("code-jump", f"{start_line}.0",
                     f"{end_line}.0 lineend +1c")
        self.tag_raise("code-jump")
        self.tag_raise("sel")
        self.mark_set("insert", f"{start_line}.0")
        self.see(f"{start_line}.0")
        self.focus_set()

    # -- números de línea ---------------------------------------------------
    def _refresh_line_numbers(self):
        """Dibuja los números sobre las coordenadas reales de cada línea."""
        gutter = self._line_numbers
        gutter.delete("all")
        try:
            total = int(self.index("end-1c").split(".")[0])
            digits = len(str(total))
            marker_width = self._fonts["normal"].measure("  ●")
            width = self._fonts["normal"].measure("9" * digits) + marker_width + 14
            if int(gutter.cget("width")) != width:
                gutter.configure(width=width)

            first_line = int(self.index("@0,0").split(".")[0])
            current_line = self._current_line() if self._dirty else None
            height = gutter.winfo_height()
            ascent = self._fonts["normal"].metrics("ascent")
            for line in range(first_line, total + 1):
                info = self.dlineinfo(f"{line}.0")
                if info is None:
                    break
                _x, y, _line_width, _line_height, baseline = info
                if y >= height:
                    break
                text = f"{line:>{digits}}"
                if line == current_line:
                    text += "  ●"
                gutter.create_text(
                    width - 7, y + baseline - ascent, text=text,
                    anchor="ne", fill=self._gutter_foreground,
                    font=self._fonts["normal"])
        except tk.TclError:
            # El widget puede no estar mapeado todavía durante la apertura.
            return

    def _schedule_line_numbers(self):
        """Agrupa redibujados tras cambios de texto o desplazamiento."""
        if self._line_number_after_id is None:
            self._line_number_after_id = self.after_idle(
                self._refresh_scheduled_line_numbers)

    def _refresh_scheduled_line_numbers(self):
        self._line_number_after_id = None
        self._refresh_line_numbers()

    def _on_editor_configure(self, event=None):
        self._schedule_line_numbers()

    def _on_gutter_configure(self, event=None):
        self._schedule_line_numbers()

    def _current_line(self) -> int:
        try:
            return int(self.index("insert").split(".")[0])
        except (tk.TclError, ValueError):
            return -1

    def _on_yscroll(self, first, last):
        self._schedule_line_numbers()
        self._y_scrollbar_cmd(first, last)

    def _on_vscroll(self, *args):
        """Callback de la scrollbar vertical: redibuja números y delega."""
        self._schedule_line_numbers()
        return self._y_scrollbar_cmd(*args)

    def set_yscrollcommand(self, cmd):
        """Permite a la aplicación interceptar el scroll (teclado, ratón…)."""
        self._y_scrollbar_cmd = cmd

    def _on_key_release(self, event=None):
        if event and event.keysym == "Return":
            self._auto_indent()
        self._update_selection_matches()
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
        self.edit_modified(False)
        self._dirty = self.get("1.0", "end-1c") != self._saved_content
        self._schedule_line_numbers()
        self.highlight_async()
        self.app.editor_modified_changed()

    def _on_button_release(self, event=None):
        self._update_selection_matches()
        self.app.update_cursor_position()

    def _update_selection_matches(self):
        self.tag_remove("selection-match", "1.0", "end")
        try:
            selected = self.get("sel.first", "sel.last")
        except tk.TclError:
            return
        if not selected:
            return

        content = self.get("1.0", "end-1c")
        ranges = []
        pos = 0
        while True:
            pos = content.find(selected, pos)
            if pos < 0:
                break
            ranges.extend((f"1.0+{pos}c",
                           f"1.0+{pos + len(selected)}c"))
            pos += len(selected)
        if ranges:
            self.tag_add("selection-match", *ranges)
            self.tag_raise("selection-match")
            self.tag_raise("sel")

    def _on_context_menu(self, event):
        has_selection = bool(self.tag_ranges("sel"))
        self._context_menu.entryconfigure(
            0, state="normal" if has_selection else "disabled")
        self._context_menu.entryconfigure(
            1, state="normal" if has_selection else "disabled")
        try:
            self._context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._context_menu.grab_release()
        return "break"

    def _show_in_explorer(self):
        path = self.app.editor._path_of(self)
        if not path or path.startswith("<sin título"):
            self.app.log_status("Este archivo no pertenece a un proyecto analizado.")
            return
        self.app.analysis_panel.select_function_at(path, self._current_line())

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
        if self._highlight_after_id is not None:
            try:
                self.after_cancel(self._highlight_after_id)
            except tk.TclError:
                pass
        self._highlight_after_id = self.after(
            10_000, self._run_scheduled_highlight)

    def _run_scheduled_highlight(self):
        self._highlight_after_id = None
        self.highlight()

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
            if self.is_python_file():
                self._highlight_source(content)
        finally:
            self._updating = False
            self._schedule_line_numbers()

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
        tab_navigation = ttk.Frame(self)
        tab_navigation.pack(side="top", fill="x")
        self.tab_canvas = tk.Canvas(
            tab_navigation, height=30, highlightthickness=0, borderwidth=0)
        self.tab_canvas.pack(side="left", fill="x", expand=True)
        self.tab_inner = ttk.Frame(self.tab_canvas)
        self._tab_canvas_window = self.tab_canvas.create_window(
            (0, 0), window=self.tab_inner, anchor="nw")
        self.tab_inner.bind("<Configure>", self._update_tab_scrollregion)
        self.tab_canvas.bind("<Configure>", self._on_tab_canvas_resize,
                             add="+")
        self.tab_canvas.bind("<MouseWheel>", self._on_tab_wheel, add="+")
        self.tab_canvas.bind("<Button-4>", self._on_tab_wheel, add="+")
        self.tab_canvas.bind("<Button-5>", self._on_tab_wheel, add="+")
        ttk.Button(tab_navigation, text="›", width=3,
                   command=lambda: self._scroll_tab_strip(1)).pack(
                       side="right")
        ttk.Button(tab_navigation, text="‹", width=3,
                   command=lambda: self._scroll_tab_strip(-1)).pack(
                       side="right")
        ttk.Label(tab_navigation, text="Pestañas").pack(
            side="right", padx=4)
        self.content = tk.PanedWindow(
            self, orient="vertical", borderwidth=0, relief="flat",
            sashwidth=5, sashpad=1, sashrelief="flat",
            background=app._palette()["border"])
        self.content.pack(fill="both", expand=True)
        self.nb = ttk.Notebook(self.content, style="TurboPy.Hidden.TNotebook")
        self.content.add(self.nb, minsize=150, stretch="always")
        self._bottom_panel = None
        self.nb.bind("<<NotebookTabChanged>>", self._tab_changed)
        self.pages: dict[str, PythonText] = {}   # ruta -> widget
        self.diagram_pages: dict[str, tuple[ttk.Frame, str]] = {}
        self._tab_buttons: dict[str, ttk.Button] = {}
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

    def add_bottom_panel(self, widget, weight=2):
        if self._bottom_panel is not None:
            self.remove_bottom_panel(self._bottom_panel)
        widget.update_idletasks()
        self.content.add(
            widget, minsize=max(220, widget.winfo_reqheight()),
            stretch="always")
        self._bottom_panel = widget
        self.app._schedule_pane_split("editor_chat", reset=True)

    def update_bottom_panel_minsize(self, widget):
        if widget is not self._bottom_panel:
            return
        try:
            widget.update_idletasks()
            self.content.paneconfigure(
                widget, minsize=max(220, widget.winfo_reqheight()))
        except tk.TclError:
            pass

    def remove_bottom_panel(self, widget):
        if widget is not self._bottom_panel:
            return
        self.app._capture_pane_ratios()
        try:
            self.content.forget(widget)
        except tk.TclError:
            pass
        self._bottom_panel = None

    def _add_tab_button(self, tab_id: str):
        if tab_id in self._tab_buttons:
            return
        button = ttk.Button(
            self.tab_inner, text=self.nb.tab(tab_id, "text"),
            style="TNotebook.Tab", command=lambda: self.nb.select(tab_id))
        button._tab_id = tab_id
        button.bind("<Button-1>", self._on_tab_button_click, add="+")
        button.bind("<Button-3>", self._on_tab_context_menu)
        button.bind("<MouseWheel>", self._on_tab_wheel, add="+")
        button.bind("<Button-4>", self._on_tab_wheel, add="+")
        button.bind("<Button-5>", self._on_tab_wheel, add="+")
        button.pack(side="left")
        self._tab_buttons[tab_id] = button
        self._update_tab_scrollregion()

    def _remove_tab_button(self, tab_id: str):
        button = self._tab_buttons.pop(tab_id, None)
        if button is not None:
            button.destroy()
        self._update_tab_scrollregion()

    def _update_tab_scrollregion(self, event=None):
        bounds = self.tab_canvas.bbox("all") or (0, 0, 0, 0)
        self.tab_canvas.configure(scrollregion=bounds)

    def _on_tab_canvas_resize(self, event=None):
        selected = self.nb.select()
        if selected:
            self.after_idle(lambda: self._scroll_tab_into_view(selected))

    def _scroll_tab_strip(self, direction: int):
        self.tab_canvas.xview_scroll(direction, "pages")

    def _on_tab_wheel(self, event):
        if getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0:
            direction = -1
        else:
            direction = 1
        self._scroll_tab_strip(direction)
        return "break"

    def _scroll_tab_into_view(self, tab_id: str):
        button = self._tab_buttons.get(tab_id)
        if button is None:
            return
        self.update_idletasks()
        self._update_tab_scrollregion()
        left = button.winfo_x()
        right = left + button.winfo_width()
        view_left = self.tab_canvas.canvasx(0)
        view_right = view_left + self.tab_canvas.winfo_width()
        content_width = self.tab_inner.winfo_width()
        if left < view_left:
            self.tab_canvas.xview_moveto(left / max(content_width, 1))
        elif right > view_right:
            self.tab_canvas.xview_moveto(
                max(0, right - self.tab_canvas.winfo_width())
                / max(content_width, 1))

    def _on_tab_button_click(self, event):
        tab_id = event.widget._tab_id
        if (event.x >= event.widget.winfo_width() - 20
                and (self._text_for_tab(tab_id) is not None
                     or tab_id in self.diagram_pages)):
            self.close_tab(tab_id)
        else:
            self.nb.select(tab_id)
        return "break"

    def _update_tab_selection(self):
        selected = self.nb.select()
        for tab_id, button in self._tab_buttons.items():
            button.state(["selected"] if tab_id == selected else ["!selected"])
        if selected:
            self._scroll_tab_into_view(selected)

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
        ttk.Label(frame, text="\n" * 4).pack()
        lbl = ttk.Label(frame, text=f"turbopy {APP_VERSION} — editor Python",
                        font=("Segoe UI", 18, "bold"),
                        style="WelcomeTitle.TLabel")
        lbl.pack(pady=(40, 6))
        ttk.Label(frame, text=f"Programado por {AUTHOR}",
                  foreground="#666").pack(pady=(0, 0))
        ttk.Label(frame, text="\n" * 7).pack()
        ttk.Label(
            frame,
            text=("Editor especializado en Python, con herramientas avanzadas "
                  "de investigación de código y ayudas para el programador. "
                  "Analiza proyectos, localiza errores y facilita la "
                  "comprensión y navegación por el código."),
            font=("Segoe UI", 10, "italic"),
            foreground="#555",
            justify="center",
            wraplength=680,
        ).pack()
        ttk.Label(frame, text="\n" * 3).pack()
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
        self._add_tab_button(str(frame))
        return frame

    def _remove_welcome(self):
        if self._welcome.winfo_exists():
            try:
                self.nb.forget(self._welcome)
            except tk.TclError:
                pass
            self._remove_tab_button(str(self._welcome))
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
        text.edit_reset()
        text.edit_modified(False)
        text._saved_content = content
        text._dirty = False
        self.pages[path] = text
        name = os.path.basename(path)
        self.nb.add(page, text=name)
        self._add_tab_button(str(page))
        self._remove_welcome()
        if focus:
            self.nb.select(page)
        self._sync_selection()
        self.current_path = path
        text.highlight()
        text.event_generate("<<TurboPyEditorDocumentChanged>>", when="tail")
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
        palette = self.app._palette()
        background = "#292b2e" if palette["mode"] == "noche" else "#f7f8fa"
        canvas = tk.Canvas(page, background=background, highlightthickness=0)
        xscroll = ttk.Scrollbar(page, orient="horizontal", command=canvas.xview)
        yscroll = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        canvas.configure(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        page.rowconfigure(0, weight=1)
        page.columnconfigure(0, weight=1)
        short_title = self._short_tab_name(title, limit=18)
        self.nb.add(page, text=f"Conexiones: {short_title}  x")
        self._add_tab_button(str(page))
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
        self._add_tab_button(str(page))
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
            self._remove_tab_button(tab_id)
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
        self._remove_tab_button(str(page))
        page.destroy()
        self._after_tab_closed()

    def _after_tab_closed(self):
        self._last_index = None
        self._update_tab_selection()
        self._sync_selection()
        if (not self.pages and not self.diagram_pages
                and not self._welcome.winfo_exists()):
            self._welcome = self._build_welcome()
        self._set_modified_marker()
        self.app._set_window_title()

    def _text_for_tab(self, tab_id: str) -> PythonText | None:
        return next((text for text in self.pages.values()
                     if str(text.master) == tab_id), None)

    def _on_tab_context_menu(self, event):
        tab_id = getattr(event.widget, "_tab_id", None)
        if tab_id is None:
            return "break"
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
            content = text.get("1.0", "end-1c")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"No se pudo guardar:\n{exc}",
                                 parent=self.app.root)
            return None
        text._dirty = False
        text.edit_modified(False)
        text._saved_content = content
        self._replace_path(text, path)
        text.highlight()
        text.event_generate("<<TurboPyEditorDocumentChanged>>", when="tail")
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
        self._update_tab_button(str(text.master))
        if self.current() is text:
            self.current_path = new_path
        self.app._set_window_title()
        self._set_modified_marker()
        text._schedule_line_numbers()

    def _tab_changed(self, event=None):
        self._update_tab_selection()
        text = self.current()
        self.current_path = self._path_of(text) if text else None
        self.app.on_tab_changed()

    def _update_tab_button(self, tab_id: str):
        button = self._tab_buttons.get(tab_id)
        if button is not None:
            button.configure(text=self.nb.tab(tab_id, "text"))

    @staticmethod
    def _short_tab_name(name: str, limit: int = 24) -> str:
        if len(name) <= limit:
            return name
        stem, extension = os.path.splitext(name)
        if extension and len(extension) <= 8 and len(extension) + 4 < limit:
            stem_chars = limit - len(extension) - 3
            left = (stem_chars + 1) // 2
            right = stem_chars - left
            return f"{stem[:left]}...{stem[-right:]}{extension}"
        return name[:limit - 3] + "..."

    def _set_modified_marker(self):
        for path, text in self.pages.items():
            base = self._short_tab_name(
                "Sin título" if path.startswith("<sin título")
                else os.path.basename(path))
            marker = "●" if text._dirty else " "
            try:
                self.nb.tab(text.master, text=f"{base} {marker} x")
                self._update_tab_button(str(text.master))
            except tk.TclError:
                continue
        for page, title in self.diagram_pages.values():
            try:
                short_title = self._short_tab_name(title, limit=18)
                self.nb.tab(page, text=f"Conexiones: {short_title}  x")
                self._update_tab_button(str(page))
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

        self.paned = ttk.PanedWindow(self, orient="vertical")
        self.paned.pack(fill="both", expand=True)

        # -- árbol del proyecto --
        tree_frame = ttk.Frame(self.paned)
        self.explorer_tabs = ttk.Notebook(tree_frame)
        self.explorer_tabs.pack(fill="both", expand=True)

        objects_frame = ttk.Frame(self.explorer_tabs)
        self.explorer_tabs.add(objects_frame, text="Objetos")
        self.tree = ttk.Treeview(objects_frame, selectmode="browse")
        self.tree.heading("#0", text="Explorador del Proyecto")
        vsb = ttk.Scrollbar(objects_frame, orient="vertical",
                            command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Button-3>", self._on_context_menu)

        files_frame = ttk.Frame(self.explorer_tabs)
        self.explorer_tabs.add(files_frame, text="Archivos")
        self.files_tree = ttk.Treeview(files_frame, selectmode="browse")
        self.files_tree.heading("#0", text="Archivos del Proyecto")
        files_vsb = ttk.Scrollbar(files_frame, orient="vertical",
                                  command=self.files_tree.yview)
        self.files_tree.configure(yscrollcommand=files_vsb.set)
        self.files_tree.pack(side="left", fill="both", expand=True)
        files_vsb.pack(side="right", fill="y")
        self.files_tree.bind("<<TreeviewOpen>>", self._on_file_directory_open)
        self.files_tree.bind("<<TreeviewSelect>>", self._on_file_select)
        self.files_tree.bind("<Button-3>", self._on_files_context_menu)
        self._file_nodes: dict[str, tuple[str, str]] = {}
        self._loaded_file_directories: set[str] = set()
        self._file_clipboard_path: str | None = None
        self._file_context_item: str | None = None
        self._files_context_menu = tk.Menu(self, tearoff=0)
        self._files_context_menu.add_command(
            label="Copiar", command=self._copy_context_file)
        self._files_context_menu.add_command(
            label="Pegar", command=self._paste_context_file)
        self._files_context_menu.add_command(
            label="Eliminar", command=self._delete_context_file)
        self._files_context_menu.add_separator()
        self._files_context_menu.add_command(
            label="Cerrar submenú", command=self._files_context_menu.unpost)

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
            label="Cerrar submenú", command=self._context_menu.unpost)
        self.paned.add(tree_frame, weight=3)

        # -- detalle de la función --
        detail_frame = ttk.LabelFrame(
            self.paned, text="Detalle de la función/bloque")
        self.detail = tk.Text(detail_frame, height=12, wrap="word",
                              state="disabled", font=("Segoe UI", 9),
                              padx=12, pady=12, borderwidth=0,
                              highlightthickness=0, spacing1=2, spacing3=3)
        dscroll = ttk.Scrollbar(detail_frame, orient="vertical",
                                command=self.detail.yview)
        self.detail.configure(yscrollcommand=dscroll.set)
        self.detail.pack(side="left", fill="both", expand=True)
        dscroll.pack(side="right", fill="y")
        self.paned.add(detail_frame, weight=2)
        self.apply_detail_theme(app._palette())

        self._nodes: dict[str, tuple] = {}

    # -- construcción del árbol ---------------------------------------------
    def rebuild(self):
        root = self.app.project_path
        self._rebuild_files_tree(root)
        if not root or not os.path.isdir(root):
            self.tree.delete(*self.tree.get_children())
            self._show_placeholder("Abre una carpeta de proyecto para analizarla.")
            self.event_generate("<<TurboPyProjectAnalysisRebuilt>>", when="tail")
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
        self.event_generate("<<TurboPyProjectAnalysisRebuilt>>", when="tail")

    def _rebuild_files_tree(self, root):
        self.files_tree.delete(*self.files_tree.get_children())
        self._file_nodes.clear()
        self._loaded_file_directories.clear()
        if not root or not os.path.isdir(root):
            self.files_tree.insert("", "end", text="Abre una carpeta de proyecto.")
            return

        root = os.path.abspath(root)
        root_name = os.path.basename(os.path.normpath(root)) or root
        item = self.files_tree.insert(
            "", "end", text=root_name, values=("directory", root))
        self._file_nodes[item] = ("directory", root)
        self.files_tree.item(item, open=True)
        self._populate_file_directory(item)

    def _populate_file_directory(self, item):
        if item not in self._file_nodes or item in self._loaded_file_directories:
            return
        kind, path = self._file_nodes[item]
        if kind != "directory":
            return

        self._loaded_file_directories.add(item)
        self.files_tree.delete(*self.files_tree.get_children(item))
        try:
            with os.scandir(path) as directory:
                entries = sorted(directory,
                                 key=lambda entry: entry.name.casefold())
        except OSError:
            return

        directories = []
        files = []
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in analyzer.IGNORED_DIRS:
                        directories.append(entry)
                elif entry.is_file(follow_symlinks=False):
                    files.append(entry)
            except OSError:
                continue

        for entry in directories:
            child_path = entry.path
            child = self.files_tree.insert(
                item, "end", text=entry.name, values=("directory", child_path))
            self._file_nodes[child] = ("directory", child_path)
            self.files_tree.insert(child, "end", text="")
        for entry in files:
            child = self.files_tree.insert(
                item, "end", text=entry.name, values=("file", entry.path))
            self._file_nodes[child] = ("file", entry.path)

    def _on_file_directory_open(self, event=None):
        item = self.files_tree.focus()
        self._populate_file_directory(item)

    def _on_file_select(self, event=None):
        item = self.files_tree.focus()
        node = self._file_nodes.get(item)
        if node and node[0] == "file":
            self.app.open_file(node[1])

    def _on_files_context_menu(self, event):
        item = self.files_tree.identify_row(event.y)
        if not item:
            item = next((node for node, (kind, path) in self._file_nodes.items()
                         if kind == "directory"
                         and os.path.normcase(path)
                         == os.path.normcase(self.app.project_path or "")), None)
        if not item or item not in self._file_nodes:
            return "break"

        self._file_context_item = item
        self.files_tree.focus(item)
        kind, path = self._file_nodes[item]
        is_root = (kind == "directory" and self.app.project_path
                   and os.path.normcase(os.path.abspath(path))
                   == os.path.normcase(os.path.abspath(self.app.project_path)))
        self._files_context_menu.entryconfigure(
            0, state="disabled" if is_root else "normal")
        destination = path if kind == "directory" else os.path.dirname(path)
        can_paste = bool(self._file_clipboard_path
                         and os.path.exists(self._file_clipboard_path))
        if can_paste and os.path.isdir(self._file_clipboard_path):
            can_paste = not self._path_is_within(
                destination, self._file_clipboard_path)
        self._files_context_menu.entryconfigure(
            1, state="normal" if can_paste else "disabled")
        self._files_context_menu.entryconfigure(
            2, state="disabled" if is_root else "normal")
        try:
            self._files_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._files_context_menu.grab_release()
        return "break"

    def _copy_context_file(self):
        if self._file_context_item not in self._file_nodes:
            return
        kind, path = self._file_nodes[self._file_context_item]
        if kind == "directory" and self.app.project_path and (
                os.path.normcase(os.path.abspath(path))
                == os.path.normcase(os.path.abspath(self.app.project_path))):
            return
        self._file_clipboard_path = path

    def _paste_context_file(self):
        if (self._file_context_item not in self._file_nodes
                or not self._file_clipboard_path
                or not os.path.exists(self._file_clipboard_path)):
            return
        kind, selected_path = self._file_nodes[self._file_context_item]
        destination = (selected_path if kind == "directory"
                       else os.path.dirname(selected_path))
        source = self._file_clipboard_path
        if os.path.isdir(source) and self._path_is_within(destination, source):
            return

        name = os.path.basename(source)
        stem, extension = os.path.splitext(name)
        copy_name = f"{stem} - copia{extension}"
        target = os.path.join(destination, copy_name)
        suffix = 2
        while os.path.exists(target):
            target = os.path.join(
                destination, f"{stem} - copia {suffix}{extension}")
            suffix += 1
        try:
            if os.path.isdir(source):
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
        except OSError as exc:
            messagebox.showerror(
                APP_NAME, f"No se pudo pegar el elemento:\n{exc}",
                parent=self.app.root)
            return
        self.app.refresh_analysis()

    def _delete_context_file(self):
        if self._file_context_item not in self._file_nodes:
            return
        kind, path = self._file_nodes[self._file_context_item]
        if kind == "directory" and self.app.project_path and (
                os.path.normcase(os.path.abspath(path))
                == os.path.normcase(os.path.abspath(self.app.project_path))):
            return

        name = os.path.basename(path)
        is_directory = os.path.isdir(path)
        answer = messagebox.askyesno(
            "Eliminar",
            f"¿Eliminar permanentemente "
            f"{'la carpeta' if is_directory else 'el archivo'} «{name}»?",
            parent=self.app.root)
        if not answer:
            return

        open_pages = []
        for opened_path, text in list(self.app.editor.pages.items()):
            if opened_path.startswith("<sin título"):
                continue
            if self._path_is_within(opened_path, path):
                if text._dirty:
                    messagebox.showerror(
                        "Eliminar", f"Guarda o cierra primero los cambios de "
                        f"«{os.path.basename(opened_path)}».",
                        parent=self.app.root)
                    return
                open_pages.append(text)
        try:
            for text in open_pages:
                self.app.editor.close_tab(str(text.master))
            if is_directory:
                shutil.rmtree(path)
            else:
                os.remove(path)
        except OSError as exc:
            messagebox.showerror(
                APP_NAME, f"No se pudo eliminar el elemento:\n{exc}",
                parent=self.app.root)
            return
        self.app.refresh_analysis()

    @staticmethod
    def _path_is_within(path, parent):
        try:
            path = os.path.normcase(os.path.abspath(path))
            parent = os.path.normcase(os.path.abspath(parent))
            return os.path.commonpath((path, parent)) == parent
        except ValueError:
            return False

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
        self.detail.insert("1.0", message, "detail-empty")
        self.detail.configure(state="disabled")

    def apply_detail_theme(self, palette):
        dark = palette["mode"] == "noche"
        accent = "#70b7e5" if dark else "#1769aa"
        muted = "#a4a9b0" if dark else "#68717c"
        code_bg = "#202b34" if dark else "#f1f5f9"
        self.detail.configure(background=palette["surface"],
                              foreground=palette["fg"],
                              insertbackground=palette["fg"],
                              selectbackground=palette["selection"])
        self.detail.tag_configure(
            "detail-eyebrow", foreground=accent,
            font=(self.app.ui_font_family, max(8, self.app.ui_font_size - 1), "bold"),
            spacing3=4)
        self.detail.tag_configure(
            "detail-title", foreground=palette["fg"],
            font=(self.app.ui_font_family, self.app.ui_font_size + 4, "bold"),
            spacing3=7)
        self.detail.tag_configure(
            "detail-signature", foreground=accent, background=code_bg,
            font=(self.app.editor_font_family, max(9, self.app.ui_font_size), "bold"),
            lmargin1=8, lmargin2=8, rmargin=8, spacing1=5, spacing3=8)
        self.detail.tag_configure(
            "detail-label", foreground=muted,
            font=(self.app.ui_font_family, self.app.ui_font_size, "bold"))
        self.detail.tag_configure("detail-value", foreground=palette["fg"])
        self.detail.tag_configure(
            "detail-section", foreground=accent,
            font=(self.app.ui_font_family, max(8, self.app.ui_font_size - 1), "bold"),
            spacing1=8, spacing3=3)
        self.detail.tag_configure("detail-body", foreground=palette["fg"],
                                  lmargin1=2, lmargin2=2, spacing3=4)
        self.detail.tag_configure("detail-empty", foreground=muted,
                                  font=(self.app.ui_font_family, self.app.ui_font_size))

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
        backward_depth = forward_depth = 5
        functions = [fn for fa in pa.files for fn in fa.definitions]
        functions.extend(fn for fa in pa.files for fn in fa.blocks)

        def resolve_call(call: str, caller: analyzer.FunctionInfo):
            """Resuelve solo nombres que apuntan sin ambigüedad a código del proyecto."""
            call = call.strip()
            if not call:
                return None

            qualified = [fn for fn in functions
                         if fn.qualified_name == call]
            if len(qualified) == 1:
                return qualified[0]

            if caller.parent and call.startswith(("self.", "cls.")):
                method_name = call.rsplit(".", 1)[-1]
                local_methods = [fn for fn in functions
                                 if fn.parent == caller.parent
                                 and fn.name == method_name
                                 and fn.filename == caller.filename]
                if len(local_methods) == 1:
                    return local_methods[0]

            # Un nombre sin calificador solo se resuelve si es único en el
            # ámbito del fichero (o único en todo el proyecto).
            if "." not in call:
                named = [fn for fn in functions if fn.name == call]
                local = [fn for fn in named
                         if fn.filename == caller.filename]
                if caller.parent:
                    same_class = [fn for fn in local
                                  if fn.parent == caller.parent]
                    if len(same_class) == 1:
                        return same_class[0]
                if len(local) == 1:
                    return local[0]
                if not local and len(named) == 1:
                    return named[0]
            return None

        outgoing = {id(fn): [] for fn in functions}
        incoming = {id(fn): [] for fn in functions}
        function_by_id = {id(fn): fn for fn in functions}
        for caller in functions:
            sites = caller.call_sites or [
                analyzer.CallSite(name=call) for call in caller.calls]
            for site in sites:
                resolved = resolve_call(site.name, caller)
                if resolved is None:
                    continue
                outgoing[id(caller)].append((resolved, site))
                incoming[id(resolved)].append((caller, site))

        layers = {0: [target]}
        levels = {id(target): 0}
        edge_contexts = {}

        def expand(direction, max_depth):
            frontier = [target]
            for depth in range(max_depth):
                next_frontier = []
                for current in frontier:
                    links = (incoming if direction < 0 else outgoing)[id(current)]
                    for other, site in links:
                        source, destination = ((other, current) if direction < 0
                                               else (current, other))
                        edge_key = (id(source), id(destination))
                        edge_contexts.setdefault(edge_key, set()).update(site.context)
                        if id(other) not in levels:
                            level = direction * (depth + 1)
                            levels[id(other)] = level
                            layers.setdefault(level, []).append(other)
                            next_frontier.append(other)
                frontier = next_frontier

        expand(-1, backward_depth)
        expand(1, forward_depth)

        edges = []
        for (source_id, destination_id), contexts in edge_contexts.items():
            context = " · ".join(sorted(contexts))
            label = "llama a" + (f" · {context}" if context else "")
            edges.append((function_by_id[source_id], function_by_id[destination_id], label))

        canvas = self.app.editor.open_diagram(target.qualified_name)
        self._draw_connections_canvas(canvas, target, layers, edges)

    def _draw_connections_canvas(self, canvas, target, layers, edges):
        import tkinter.font as tkfont

        dark = self.app._palette()["mode"] == "noche"
        box_width = 280
        text_width = box_width - 24
        gap = 44
        column_gap = 180
        top = 72
        positions = {}
        card_font = tkfont.Font(root=canvas, family="Segoe UI", size=10)
        card_hover_font = tkfont.Font(
            root=canvas, family="Segoe UI", size=10, weight="bold")
        relation_font = tkfont.Font(root=canvas, family="Segoe UI", size=9)
        relation_hover_font = tkfont.Font(
            root=canvas, family="Segoe UI", size=9, weight="bold")

        def restore_diagram_layers():
            canvas.tag_raise("diagram-edge-label")
            canvas.tag_raise("diagram-edge")
            canvas.tag_raise("diagram-node")
            canvas.tag_raise("diagram-heading")

        def wrap_line(text):
            lines = []
            current = ""
            for word in str(text).split():
                candidate = f"{current} {word}".strip()
                if card_font.measure(candidate) <= text_width:
                    current = candidate
                    continue
                if current:
                    lines.append(current)
                    current = ""
                part = ""
                for char in word:
                    if part and card_font.measure(part + char) > text_width:
                        lines.append(part)
                        part = char
                    else:
                        part += char
                current = part
            if current or not lines:
                lines.append(current)
            return lines

        def card_lines(fn):
            return (wrap_line(fn.signature)
                    + wrap_line(f"{fn.filename}:{fn.lineno}"))

        def card_height(fn):
            return max(76, 24 + card_font.metrics("linespace") * len(card_lines(fn)))

        target_height = card_height(target)
        stack_heights = {
            level: sum(card_height(fn) for fn in nodes) + gap * max(0, len(nodes) - 1)
            for level, nodes in layers.items()
        }
        target_y = max(top, (max(stack_heights.values()) - target_height) / 2 + top)

        def add_function(fn, x, y, key, level):
            height = card_height(fn)
            tag = f"function-node-{key}"
            if dark:
                fill, outline = (("#493b25", "#d6ad61") if level == 0 else
                                 (("#38334d", "#b3a5ed") if level < 0 else
                                  ("#29443e", "#76c9b3")))
                text_color = "#f0f0f0"
            else:
                fill, outline = ("#fff3d6", "#bd8a29") if level == 0 else (
                    ("#f0edff", "#8474b8") if level < 0 else ("#e9f5f2", "#539484"))
                text_color = "#202938"
            rectangle = canvas.create_rectangle(
                x, y, x + box_width, y + height, fill=fill,
                outline=outline, width=2, tags=("diagram-node", tag))
            text = canvas.create_text(
                x + box_width / 2, y + height / 2,
                text="\n".join(card_lines(fn)), width=text_width,
                justify="center", fill=text_color,
                font=card_font, tags=("diagram-node", tag))
            positions[key] = (x, y, box_width, height)
            path = os.path.join(self.app.project_path, fn.filename)
            canvas.tag_bind(
                tag, "<Button-1>",
                lambda event, path=path, fn=fn: self.app.editor.jump_to(
                    path, fn.lineno, fn.end_lineno))

            if dark:
                hover_fill, hover_outline = (
                    ("#5a4a2d", "#ffe2a0") if level == 0 else
                    (("#49425f", "#ddd5ff") if level < 0 else
                     ("#34564e", "#c6f5e9")))
            else:
                hover_fill, hover_outline = (
                    ("#ffe3a3", "#9b6810") if level == 0 else
                    (("#ded6ff", "#62518e") if level < 0 else
                     ("#ccece3", "#327566")))

            def highlight_node(event, tag=tag, rectangle=rectangle, text=text,
                               fill=fill, outline=outline,
                               hover_fill=hover_fill,
                               hover_outline=hover_outline,
                               text_color=text_color):
                canvas.itemconfigure(rectangle, fill=hover_fill,
                                     outline=hover_outline, width=3)
                canvas.itemconfigure(text, fill=text_color,
                                     font=card_hover_font)
                canvas.tag_raise(tag)
                canvas.configure(cursor="hand2")

            def unhighlight_node(event, rectangle=rectangle, text=text,
                                 fill=fill, outline=outline,
                                 text_color=text_color):
                canvas.itemconfigure(rectangle, fill=fill, outline=outline,
                                     width=2)
                canvas.itemconfigure(text, fill=text_color, font=card_font)
                canvas.configure(cursor="")
                restore_diagram_layers()

            canvas.tag_bind(tag, "<Enter>", highlight_node)
            canvas.tag_bind(tag, "<Leave>", unhighlight_node)

        min_level, max_level = min(layers), max(layers)
        column_x = {level: 24 + (level - min_level) * (box_width + column_gap)
                    for level in layers}
        for level, nodes in layers.items():
            heading = ("Función explorada" if level == 0 else
                       f"Nivel {level:+d} · " + ("llamadas previas" if level < 0
                                                 else "llamadas siguientes"))
            canvas.create_text(
                column_x[level] + box_width / 2, 30, text=heading,
                fill="#c7d0de" if dark else "#485568",
                font=relation_font, tags=("diagram-heading",))
            current_y = target_y if level == 0 else top
            for fn in nodes:
                key = id(fn)
                add_function(fn, column_x[level], current_y, key, level)
                current_y += card_height(fn) + gap

        for edge_index, (source, destination, label) in enumerate(edges):
            sx, sy, sw, sh = positions[id(source)]
            dx, dy, _, dh = positions[id(destination)]
            source_x, destination_x = ((sx + sw, dx) if dx >= sx else (sx, dx + sw))
            source_y, destination_y = sy + sh / 2, dy + dh / 2
            if source is destination:
                points = (sx + sw, sy + sh * .35, sx + sw + 34, sy + sh * .35,
                          sx + sw + 34, sy + sh * .72, sx + sw, sy + sh * .72)
            else:
                middle_x = (source_x + destination_x) / 2
                points = (source_x, source_y, middle_x, source_y,
                          middle_x, destination_y, destination_x, destination_y)
            canvas.create_line(*points,
                               fill="#a9b5c8" if dark else "#68758a", width=2,
                               arrow=tk.LAST, smooth=True, stipple="gray50",
                               tags=("diagram-edge",))
            label_x = (source_x + destination_x) / 2
            label_y = (source_y + destination_y) / 2
            if source is destination:
                label_x = sx + sw + 42
            label_lines = wrap_line(label)
            label_lines = label_lines[:3]
            label_text = "\n".join(label_lines)
            label_width = min(320, max(relation_font.measure(line)
                                       for line in label_lines) + 10)
            label_height = relation_font.metrics("linespace") * len(label_lines) + 6
            label_tag = f"diagram-edge-label-{edge_index}"
            label_rect = canvas.create_rectangle(
                label_x - label_width / 2, label_y - label_height / 2,
                label_x + label_width / 2, label_y + label_height / 2,
                fill="#373b42" if dark else "#f7f8fa", outline="",
                tags=("diagram-edge-label", label_tag))
            label_item = canvas.create_text(
                label_x, label_y, text=label_text,
                fill="#e2e7ef" if dark else "#45546b",
                font=relation_font, width=310, justify="center",
                tags=("diagram-edge-label", label_tag))

            label_fill = "#373b42" if dark else "#f7f8fa"
            label_text_color = "#e2e7ef" if dark else "#45546b"

            def highlight_label(event, label_tag=label_tag,
                                label_rect=label_rect, label_item=label_item):
                canvas.itemconfigure(
                    label_rect, fill="#62532f" if dark else "#fff0bd",
                    outline="#d6ad61" if dark else "#bd8a29", width=2)
                canvas.itemconfigure(label_item, font=relation_hover_font)
                canvas.tag_raise(label_tag)

            def unhighlight_label(event, label_rect=label_rect,
                                  label_item=label_item,
                                  label_fill=label_fill,
                                  label_text_color=label_text_color):
                canvas.itemconfigure(label_rect, fill=label_fill, outline="",
                                     width=1)
                canvas.itemconfigure(label_item, fill=label_text_color,
                                     font=relation_font)
                restore_diagram_layers()

            canvas.tag_bind(label_tag, "<Enter>", highlight_label)
            canvas.tag_bind(label_tag, "<Leave>", unhighlight_label)

        canvas.tag_lower("all")
        restore_diagram_layers()
        width = 48 + (max_level - min_level + 1) * (box_width + column_gap)
        height = max(stack_heights.values()) + top + 24
        canvas.configure(scrollregion=(
            0, 0, width, height))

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
        facts = [
            ("Archivo", fn.filename),
            ("Líneas", f"{fn.lineno}–{fn.end_lineno}"),
            ("Complejidad", str(fn.complexity)),
            ("Sentencias", str(fn.statements)),
            ("Devuelve", "Sí" if fn.returns else "No"),
        ]
        sections = [("Qué hace", analyzer.describe_function(fn))]
        if fn.docstring:
            sections.append(("Docstring", fn.docstring))
        if fn.args:
            sections.append(("Argumentos", ", ".join(fn.args)))
        if fn.categories:
            sections.append(("Categorías", " · ".join(fn.categories)))
        if fn.calls:
            sections.append(("Llamadas", " · ".join(fn.calls[:12])))
        eyebrow = fn.kind.upper() + (" ASÍNCRONA" if fn.is_async else "")
        self._set_detail(fn.qualified_name, eyebrow, fn.signature, facts, sections)

    def _show_class(self, relpath: str, class_name: str):
        fa = self._find_file(relpath)
        if fa is None:
            return
        cls = next((c for c in fa.classes if c.name == class_name), None)
        if cls is None:
            return
        methods = [f for f in fa.functions if f.parent == class_name]
        facts = [("Archivo", cls.filename),
                 ("Líneas", f"{cls.lineno}–{cls.end_lineno}")]
        sections = []
        if cls.bases:
            sections.append(("Hereda de", ", ".join(cls.bases)))
        if cls.docstring:
            sections.append(("Docstring", cls.docstring))
        facts.append(("Métodos", str(len(methods))))
        for m in methods:
            sections.append((m.name, f"{m.signature}  ·  {analyzer.describe_function(m)}"))
        self._set_detail(class_name, "CLASE", f"class {class_name}", facts, sections)

    def _show_library(self, name: str):
        pa = self.project_analysis
        if pa is None or name not in pa.libraries:
            return
        if analyzer.standard_library_usage(name):
            tipo = "librería estándar"
        elif name in analyzer.project_modules(pa):
            tipo = "módulo propio del proyecto"
        else:
            tipo = "librería externa"
        files = pa.library_files.get(name, [])
        facts = [("Tipo", tipo),
                 ("Usos", f"{pa.libraries[name]} en {len(set(files))} fichero(s)")]
        sections = [("Ficheros que la importan", "\n".join(sorted(set(files))))]
        self._set_detail(name, "Librería", f"import {name}", facts, sections)

    def _show_block(self, relpath: str, lineno: int):
        fa = self._find_file(relpath)
        if fa is None:
            return
        blk = next((f for f in fa.blocks if f.lineno == lineno), None)
        if blk is None:
            return
        facts = [("Archivo", blk.filename), ("Línea", str(blk.lineno))]
        sections = [("Qué hace", analyzer.describe_function(blk))]
        self._set_detail(blk.name, "BLOQUE CONDICIONAL", blk.signature,
                         facts, sections)

    def _find_file(self, relpath):
        if self.project_analysis is None:
            return None
        return next((f for f in self.project_analysis.files
                     if f.relpath == relpath), None)

    def select_function_at(self, path: str, lineno: int):
        if self.project_analysis is None:
            self.app.log_status("No hay un proyecto analizado.")
            return
        path = os.path.normcase(os.path.abspath(path))
        matches = []
        for item, node in self._nodes.items():
            if node[0] != "function":
                continue
            fn = node[1]
            fn_path = os.path.normcase(os.path.abspath(
                os.path.join(self.project_analysis.root, fn.filename)))
            if fn_path == path and fn.lineno <= lineno <= fn.end_lineno:
                matches.append((fn.end_lineno - fn.lineno, item))
        if not matches:
            self.app.log_status("No hay ninguna función en la línea del cursor.")
            return

        item = min(matches)[1]
        parent = self.tree.parent(item)
        while parent:
            self.tree.item(parent, open=True)
            parent = self.tree.parent(parent)
        self.tree.selection_set(item)
        self.tree.focus(item)
        self.tree.see(item)
        self.tree.focus_set()

    def _set_detail(self, title: str, eyebrow: str = "", signature: str = "",
                    facts=(), sections=()):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        if eyebrow:
            self.detail.insert("end", eyebrow + "\n", "detail-eyebrow")
        self.detail.insert("end", title + "\n", "detail-title")
        if signature:
            self.detail.insert("end", signature + "\n", "detail-signature")
        for label, value in facts:
            self.detail.insert("end", label + "  ", "detail-label")
            self.detail.insert("end", value + "\n", "detail-value")
        for heading, body in sections:
            self.detail.insert("end", "\n" + heading.upper() + "\n",
                               "detail-section")
            self.detail.insert("end", body.strip() + "\n", "detail-body")
        self.detail.yview_moveto(0)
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
        editor.tag_raise("sel")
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


class StepDebuggerDialog(tk.Toplevel):
    """Navegador de la simulacion estatica de un proyecto."""

    def __init__(self, master, app, script, *, autoplay=False):
        super().__init__(master)
        self.app = app
        title = "Seguimiento de ejecución" if autoplay else "Ver paso a paso"
        self.title(f"{title}: {os.path.basename(script)}")
        self.geometry("860x560")
        self.minsize(650, 400)
        self.transient(master)
        source_overrides = {
            os.path.abspath(path): editor.get("1.0", "end-1c")
            for path, editor in app.editor.pages.items()
            if not path.startswith("<sin título")
        }
        self.steps = ProjectSimulator(app.project_path, script,
                                     source_overrides).run()
        self.index = 0
        self._highlighted_editors = set()
        self._closed = False
        self._playing = autoplay
        self._timer_id = None

        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Simulación estática: el proyecto no se ejecuta. "
                 "Las llamadas externas y condiciones desconocidas se aproximan.",
            wraplength=820,
        ).pack(anchor="w", pady=(0, 8))

        self.instruction = tk.Text(frame, height=4, wrap="word",
                                   font=(app.editor_font_family, app.font_size),
                                   state="disabled")
        self.instruction.pack(fill="x", pady=(0, 8))

        values_frame = ttk.LabelFrame(frame, text="Valores simulados", padding=6)
        values_frame.pack(fill="both", expand=True)
        self.values = ttk.Treeview(values_frame, columns=("value",),
                                   show="tree headings", selectmode="browse")
        self.values.heading("#0", text="Objeto")
        self.values.heading("value", text="Valor")
        self.values.column("#0", width=210, stretch=False)
        self.values.column("value", width=560, stretch=True)
        scrollbar = ttk.Scrollbar(values_frame, orient="vertical",
                                  command=self.values.yview)
        self.values.configure(yscrollcommand=scrollbar.set)
        self.values.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(8, 0))
        self.previous_button = ttk.Button(controls, text="Atrás",
                                          command=self.previous)
        self.previous_button.pack(side="left")
        self.next_button = ttk.Button(controls, text="Siguiente",
                                      command=self.next)
        self.next_button.pack(side="left", padx=(6, 0))
        self.simulate_button = ttk.Button(controls, text="Simular",
                                          command=self.simulate)
        self.simulate_button.pack(side="left", padx=(12, 0))
        self.pause_button = ttk.Button(controls, text="Pausar",
                                       command=self.pause)
        self.pause_button.pack(side="left", padx=(6, 0))
        self.position = tk.StringVar()
        ttk.Label(controls, textvariable=self.position).pack(side="left", padx=12)
        ttk.Button(controls, text="Cerrar", command=self.close).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.app._project_windows[self] = self.close
        self.app._center_popup(self)
        self.show_step()
        self._update_playback_buttons()
        if self._playing:
            self._schedule_tick()

    def show_step(self):
        step = self.steps[self.index]
        relative = os.path.relpath(step.path, self.app.project_path)
        self.position.set(
            f"Paso {self.index + 1} de {len(self.steps)} · {relative}:{step.line}"
        )
        self.instruction.configure(state="normal")
        self.instruction.delete("1.0", "end")
        self.instruction.insert("1.0", step.source or "(sin código fuente)")
        if step.note:
            self.instruction.insert("end", f"\n\n{step.note}")
        self.instruction.configure(state="disabled")

        self.values.delete(*self.values.get_children())
        for name, value in sorted(step.values.items(),
                                  key=lambda item: item[0].casefold()):
            rendered = repr(value)
            if len(rendered) > 700:
                rendered = rendered[:697] + "..."
            self.values.insert("", "end", text=name, values=(rendered,))
        self.previous_button.configure(
            state="normal" if self.index > 0 else "disabled")
        self.next_button.configure(
            state="normal" if self.index < len(self.steps) - 1 else "disabled")
        editor = self.app.editor.jump_to(step.path, step.line, step.line)
        self._highlighted_editors.add(editor)
        self._update_playback_buttons()

    def previous(self):
        if self.index > 0:
            self.index -= 1
            self.show_step()

    def next(self):
        if self.index < len(self.steps) - 1:
            self.index += 1
            self.show_step()
            if self._playing and self.index >= len(self.steps) - 1:
                self._playing = False
                self._cancel_tick()
                self._update_playback_buttons()

    def simulate(self):
        if self._closed or self._playing or self.index >= len(self.steps) - 1:
            return
        self._playing = True
        self._update_playback_buttons()
        self._schedule_tick()

    def pause(self):
        if self._closed:
            return
        self._playing = False
        self._cancel_tick()
        self._update_playback_buttons()

    def _schedule_tick(self):
        if self._closed or not self._playing or self._timer_id is not None:
            return
        self._timer_id = self.after(1000, self._advance_automatically)

    def _advance_automatically(self):
        self._timer_id = None
        if self._closed or not self._playing:
            return
        self.next()
        if self.index >= len(self.steps) - 1:
            self._playing = False
            self._update_playback_buttons()
        else:
            self._schedule_tick()

    def _cancel_tick(self):
        if self._timer_id is None:
            return
        try:
            self.after_cancel(self._timer_id)
        except tk.TclError:
            pass
        self._timer_id = None

    def _update_playback_buttons(self):
        if self._closed:
            return
        self.simulate_button.configure(
            state="disabled" if self._playing or self.index >= len(self.steps) - 1
            else "normal")
        self.pause_button.configure(
            state="normal" if self._playing else "disabled")

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._playing = False
        self._cancel_tick()
        self.app._project_windows.pop(self, None)
        for editor in self._highlighted_editors:
            try:
                editor.tag_remove("code-jump", "1.0", "end")
            except tk.TclError:
                pass
        self._highlighted_editors.clear()
        self.steps.clear()
        if self.winfo_exists():
            self.destroy()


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
        palette = app._palette()
        self.results.configure(
            background=palette["surface"], foreground=palette["fg"],
            selectbackground=palette["selection"],
            selectforeground=palette["fg"])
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
        editor.tag_raise("sel")
        editor.mark_set("insert", start)
        self.app._scroll_visible(start)


class PythonPackagesDialog(tk.Toplevel):
    """Instala y desinstala paquetes en el entorno del proyecto actual."""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.runtime = PythonRuntime(app.python_executable, app.libraries_dir)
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


class ConfigurationDialog(tk.Toplevel):
    """Preferencias de interfaz y directorios usados por TurboPy."""

    def __init__(self, master, app):
        super().__init__(master)
        import tkinter.font as tkfont

        self.app = app
        self.title("Configuración de TurboPy")
        self.transient(master)
        self.resizable(False, False)

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)

        appearance = ttk.LabelFrame(frame, text="Interfaz y editor", padding=8)
        appearance.pack(fill="x")
        families = sorted(set(tkfont.families(self)), key=str.casefold)
        self.ui_font = tk.StringVar(value=app.ui_font_family)
        self.ui_size = tk.IntVar(value=app.ui_font_size)
        self.editor_font = tk.StringVar(value=app.editor_font_family)
        self.editor_size = tk.IntVar(value=app.font_size)

        ttk.Label(appearance, text="Fuente de interfaz:").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Combobox(appearance, textvariable=self.ui_font, values=families,
                     state="readonly", width=24).grid(
                         row=0, column=1, sticky="ew", pady=3)
        ttk.Label(appearance, text="Tamaño:").grid(
            row=0, column=2, sticky="e", padx=(10, 4))
        ttk.Spinbox(appearance, from_=8, to=18, textvariable=self.ui_size,
                    width=5).grid(row=0, column=3, sticky="w")

        ttk.Label(appearance, text="Fuente del editor:").grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Combobox(appearance, textvariable=self.editor_font, values=families,
                     state="readonly", width=24).grid(
                         row=1, column=1, sticky="ew", pady=3)
        ttk.Label(appearance, text="Tamaño:").grid(
            row=1, column=2, sticky="e", padx=(10, 4))
        ttk.Spinbox(appearance, from_=8, to=28,
                    textvariable=self.editor_size, width=5).grid(
                        row=1, column=3, sticky="w")
        appearance.columnconfigure(1, weight=1)

        colors = ttk.LabelFrame(frame, text="Colores", padding=8)
        colors.pack(fill="x", pady=(8, 0))
        self.color_mode = tk.StringVar(value=app.color_mode)
        ttk.Radiobutton(colors, text="Modo actual (claro)",
                        variable=self.color_mode, value="actual").pack(
                            side="left", padx=(0, 18))
        ttk.Radiobutton(colors, text="Modo noche",
                        variable=self.color_mode, value="noche").pack(side="left")

        resources = ttk.LabelFrame(frame, text="Directorios de recursos", padding=8)
        resources.pack(fill="x", pady=(8, 0))
        self.paths = {
            "python_dir": tk.StringVar(value=app.python_dir),
            "libraries_dir": tk.StringVar(value=app.libraries_dir),
            "plugin_dir": tk.StringVar(value=app.plugin_dir),
        }
        for row, (key, label) in enumerate((
                ("python_dir", "Python integrado:"),
                ("libraries_dir", "Bibliotecas:"),
                ("plugin_dir", "Plugins de usuario:"))):
            ttk.Label(resources, text=label).grid(
                row=row, column=0, sticky="w", padx=(0, 8), pady=3)
            ttk.Entry(resources, textvariable=self.paths[key], width=52).grid(
                row=row, column=1, sticky="ew", pady=3)
            ttk.Button(resources, text="Examinar…",
                       command=lambda var=self.paths[key]: self._browse(var)).grid(
                           row=row, column=2, padx=(6, 0), pady=3)
        resources.columnconfigure(1, weight=1)

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Aplicar", command=self.apply).pack(side="right")
        ttk.Button(buttons, text="Cerrar", command=self.destroy).pack(
            side="right", padx=(0, 6))

        app._center_popup(self)

    def _browse(self, variable):
        initial = variable.get().strip()
        path = filedialog.askdirectory(
            parent=self,
            initialdir=initial if os.path.isdir(initial) else APP_DIR)
        if path:
            variable.set(path)

    def apply(self):
        try:
            ui_size = int(self.ui_size.get())
            editor_size = int(self.editor_size.get())
            if not 8 <= ui_size <= 18 or not 8 <= editor_size <= 28:
                raise ValueError("El tamaño está fuera del rango permitido.")
            raw_paths = {key: variable.get().strip()
                         for key, variable in self.paths.items()}
            if any(not value for value in raw_paths.values()):
                raise ValueError("Indica una ruta para cada directorio.")
            paths = {
                key: os.path.abspath(os.path.expanduser(value))
                for key, value in raw_paths.items()
            }
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("Configuración", str(exc), parent=self)
            return

        self.app.apply_preferences(
            ui_font_family=self.ui_font.get(), ui_font_size=ui_size,
            editor_font_family=self.editor_font.get(),
            editor_font_size=editor_size, color_mode=self.color_mode.get(),
            **paths)


class PluginManagerDialog(tk.Toplevel):
    """Activa o desactiva plugins sin modificar sus archivos."""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.title("Gestionar plugins")
        self.transient(master)
        self.resizable(False, False)

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Plugins disponibles:").pack(anchor="w")

        self.enabled_vars = {}
        self.status_vars = {}
        for name in sorted(app._known_plugin_paths, key=str.casefold):
            row = ttk.Frame(frame)
            row.pack(fill="x", pady=(6, 0))
            enabled = name not in app.settings["disabled_plugins"]
            variable = tk.BooleanVar(value=enabled)
            status = tk.StringVar(value=self._status(name))
            self.enabled_vars[name] = variable
            self.status_vars[name] = status
            ttk.Checkbutton(
                row, text=name, variable=variable,
                command=lambda plugin=name: self._toggle(plugin)).pack(
                    side="left", anchor="w")
            ttk.Label(row, textvariable=status).pack(side="right", padx=(16, 0))

        if not self.enabled_vars:
            ttk.Label(frame, text="No se encontraron plugins.").pack(
                anchor="w", pady=(8, 0))

        ttk.Button(frame, text="Cerrar", command=self.destroy).pack(
            anchor="e", pady=(12, 0))
        app._center_popup(self)

    def _status(self, name):
        info = self.app.plugin_manager.plugins.get(name)
        if info is not None:
            return "Error al cargar" if info.error else "Activo"
        return "Desactivado"

    def _toggle(self, name):
        enabled = self.enabled_vars[name].get()
        if not self.app.set_plugin_enabled(name, enabled):
            self.enabled_vars[name].set(not enabled)
        self.status_vars[name].set(self._status(name))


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
        self._icon_image = None
        self._set_app_icon()

        self.project_path = None
        self.settings_path = os.path.join(PROGRAM_DIR, "settings.json")
        self.legacy_settings_path = os.path.join(
            os.path.expanduser("~"), f".{APP_NAME}", "settings.json")
        self.settings = self._load_settings()
        self.ui_font_family = self.settings["ui_font_family"]
        self.ui_font_size = self.settings["ui_font_size"]
        self.editor_font_family = self.settings["editor_font_family"]
        self.font_size = self.settings["editor_font_size"]
        self.color_mode = self.settings["color_mode"]
        self.python_dir = self.settings["python_dir"]
        self.python_executable = os.path.join(self.python_dir, "python.exe")
        self.libraries_dir = self.settings["libraries_dir"]
        self.plugin_dir = self.settings["plugin_dir"]
        self._last_search_term = ""
        self._known_plugin_paths: dict[str, str] = {}
        self._running_processes: set = set()
        self._project_windows: dict[tk.Toplevel, object] = {}

        self._configure_styles()
        self._build_layout()
        self._pane_splits = {}
        self.editor = NotebookEditor(self.main_area, self)
        self.main_area.add(self.editor, weight=5)
        self.main_area.add(self.analysis_panel, weight=2)
        self._bind_pane_split(self.main_area, "editor_analysis", 100 * 5 / 7)
        self._bind_pane_split(self.editor.content, "editor_chat", 100 * 5 / 7)
        self._bind_pane_split(
            self.analysis_panel.paned, "explorer_detail", 60)
        self._apply_theme()

        self.plugin_manager = PluginManager(app=self, plugin_dirs=self._plugin_dirs())
        self._load_plugins()

        saved_project = self.settings["project_path"]
        if project_path:
            self.open_project(project_path)
        elif saved_project and os.path.isdir(saved_project):
            self.open_project(saved_project)
        self._restore_open_files()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.bind_all("<Control-equal>", lambda e: self.zoom(1))
        root.bind_all("<Control-minus>", lambda e: self.zoom(-1))
        root.bind_all("<Control-0>", lambda e: self.zoom(0))
        if not self._restore_window_geometry():
            self._center_window()
        root.state("zoomed" if self.settings["window_maximized"] else "normal")

    def _set_app_icon(self):
        icon_path = os.path.join(APP_DIR, "turbopy_icon.xbm")
        if not os.path.isfile(icon_path):
            return
        try:
            with open(icon_path, "r", encoding="ascii") as fh:
                source = fh.read()
            width = int(re.search(r"#define turbopy_icon_width (\d+)", source)[1])
            height = int(re.search(r"#define turbopy_icon_height (\d+)", source)[1])
            body = re.search(r"turbopy_icon_bits\[\] = \{(.*?)\}",
                             source, re.S)[1]
            bits = [int(value, 16) for value in re.findall(r"0x([0-9a-fA-F]+)", body)]
            row_bytes = (width + 7) // 8
            if len(bits) != row_bytes * height:
                return

            image = tk.PhotoImage(master=self.root, width=width, height=height)
            for y in range(height):
                colors = [
                    "#ffffff" if bits[y * row_bytes + x // 8] & (1 << (x % 8))
                    else "#c62828"
                    for x in range(width)
                ]
                image.put("{" + " ".join(colors) + "}", to=(0, y))
            self.root.iconphoto(True, image)
            self._icon_image = image
        except (OSError, IndexError, TypeError, ValueError, tk.TclError):
            return

    def _load_settings(self):
        settings = {
            "ui_font_family": "Segoe UI",
            "ui_font_size": 10,
            "editor_font_family": "Consolas",
            "editor_font_size": 11,
            "color_mode": "actual",
            "python_dir": PYTHON_DIR,
            "libraries_dir": LIBRARIES_DIR,
            "plugin_dir": os.path.join(
                os.path.expanduser("~"), f".{APP_NAME}", "plugins"),
            "disabled_plugins": [],
            "window_geometry": "",
            "window_maximized": True,
            "window_state_saved": False,
            "project_path": "",
            "open_files": [],
            "active_file": "",
            "cursor_positions": {},
            "pane_ratios": {
                "editor_analysis": round(100 * 5 / 7, 2),
                "editor_chat": round(100 * 5 / 7, 2),
                "explorer_detail": 60.0,
            },
        }
        settings_source = (self.settings_path if os.path.isfile(self.settings_path)
                           else self.legacy_settings_path)
        try:
            with open(settings_source, "r", encoding="utf-8") as fh:
                stored = json.load(fh)
            for key in settings:
                if key in stored:
                    settings[key] = stored[key]
        except (OSError, ValueError, TypeError):
            pass
        disabled_plugins = settings["disabled_plugins"]
        if not isinstance(disabled_plugins, list):
            disabled_plugins = []
        settings["disabled_plugins"] = list(dict.fromkeys(
            name for name in disabled_plugins
            if isinstance(name, str) and name.strip()))
        for key, low, high in (("ui_font_size", 8, 18),
                               ("editor_font_size", 8, 28)):
            try:
                settings[key] = max(low, min(high, int(settings[key])))
            except (TypeError, ValueError):
                settings[key] = 10 if key == "ui_font_size" else 11
        for key in ("ui_font_family", "editor_font_family"):
            if not isinstance(settings[key], str) or not settings[key].strip():
                settings[key] = "Segoe UI" if key == "ui_font_family" else "Consolas"
        if settings["color_mode"] not in {"actual", "noche"}:
            settings["color_mode"] = "actual"
        path_defaults = {
            "python_dir": PYTHON_DIR,
            "libraries_dir": LIBRARIES_DIR,
            "plugin_dir": os.path.join(
                os.path.expanduser("~"), f".{APP_NAME}", "plugins"),
        }
        for key in ("python_dir", "libraries_dir", "plugin_dir"):
            if not isinstance(settings[key], str) or not settings[key].strip():
                settings[key] = path_defaults[key]
            settings[key] = os.path.abspath(os.path.expanduser(settings[key]))
        if not isinstance(settings["window_geometry"], str):
            settings["window_geometry"] = ""
        if not isinstance(settings["window_maximized"], bool):
            settings["window_maximized"] = True
        if not isinstance(settings["window_state_saved"], bool):
            settings["window_state_saved"] = False
        if not settings["window_state_saved"]:
            settings["window_maximized"] = True
        pane_ratios = settings["pane_ratios"]
        if not isinstance(pane_ratios, dict):
            pane_ratios = {}
        defaults = {
            "editor_analysis": round(100 * 5 / 7, 2),
            "editor_chat": round(100 * 5 / 7, 2),
            "explorer_detail": 60.0,
        }
        settings["pane_ratios"] = {}
        for key, default in defaults.items():
            value = pane_ratios.get(key, default)
            if (not isinstance(value, (int, float)) or isinstance(value, bool)
                    or not 0 <= value <= 100):
                value = default
            settings["pane_ratios"][key] = round(max(1, min(99, value)), 2)
        for key in ("project_path", "active_file"):
            value = settings[key]
            settings[key] = (os.path.abspath(os.path.expanduser(value))
                             if isinstance(value, str) and value.strip() else "")
        open_files = settings["open_files"]
        if not isinstance(open_files, list):
            open_files = []
        settings["open_files"] = list(dict.fromkeys(
            os.path.abspath(os.path.expanduser(path))
            for path in open_files
            if isinstance(path, str) and path.strip()))
        positions = settings["cursor_positions"]
        if not isinstance(positions, dict):
            positions = {}
        settings["cursor_positions"] = {
            os.path.abspath(os.path.expanduser(path)): position
            for path, position in positions.items()
            if isinstance(path, str) and path.strip()
            and isinstance(position, str)
            and re.fullmatch(r"\d+\.\d+", position)
        }
        return settings

    # -- configuración visual --------------------------------------------------
    def _palette(self):
        if self.color_mode == "noche":
            return {
                "mode": "noche", "bg": "#1e1e1e", "surface": "#252526",
                "fg": "#d4d4d4", "muted": "#9da0a6",
                "border": "#354957",
                "tab_bg": "#2d2d30", "tab_active": "#37373d",
                "tab_selected": "#1e1e1e", "tab_fg": "#9da0a6",
                "tab_selected_fg": "#ffffff",
                "editor_bg": "#1e1e1e", "editor_fg": "#d4d4d4",
                "gutter_bg": "#252526", "gutter_fg": "#858585",
                "selection": "#264f78", "selection_fg": "#00ffff",
                "search_match": "#613214",
                "code_jump": "#4b4b22",
                "syntax": {
                    "keyword": "#569cd6", "builtin": "#4ec9b0",
                    "comment": "#6a9955", "string": "#ce9178",
                    "decorator": "#dcdcaa", "defname": "#dcdcaa",
                    "classname": "#4ec9b0", "number": "#b5cea8",
                    "operator": "#d4d4d4",
                },
            }
        return {
            "mode": "actual", "bg": "#f0f0f0", "surface": "#ffffff",
            "fg": "#202124", "muted": "#666666",
            "border": "#c7c7c7",
            "tab_bg": "#e5e5e5", "tab_active": "#f4f4f4",
            "tab_selected": "#ffffff", "tab_fg": "#555555",
            "tab_selected_fg": "#202124",
            "editor_bg": "#ffffff", "editor_fg": "#202124",
            "gutter_bg": "#f3f3f3", "gutter_fg": "#8a8a8a",
            "selection": "#add6ff", "selection_fg": "#000000",
            "search_match": "#ffd866",
            "code_jump": "#fff0a8", "syntax": {},
        }

    def _configure_styles(self):
        import tkinter.font as tkfont

        style = ttk.Style()
        try:
            theme = ("clam" if self.color_mode == "noche" else
                     "vista" if sys.platform == "win32"
                     and "vista" in style.theme_names() else "clam")
            style.theme_use(theme)
        except tk.TclError:
            pass
        # Reapply these per-theme layouts so native tabs stay hidden when the
        # user switches themes; the editor renders its own tab buttons.
        style.layout("TurboPy.Hidden.TNotebook", style.layout("TNotebook"))
        style.layout("TurboPy.Hidden.TNotebook.Tab", [])
        palette = self._palette()
        style.configure(".", font=(self.ui_font_family, self.ui_font_size),
                        background=palette["bg"], foreground=palette["fg"])
        for name in ("TFrame", "TLabelframe", "TLabelframe.Label", "TLabel"):
            style.configure(name, background=palette["bg"],
                            foreground=palette["fg"])
        style.configure("WelcomeTitle.TLabel",
                        foreground=("#bfbfbf" if palette["mode"] == "noche"
                                    else "#494949"))
        for name in ("TLabelframe", "TButton", "TEntry", "TCombobox",
                     "TSpinbox", "TNotebook", "Treeview.Heading"):
            style.configure(name, bordercolor=palette["border"],
                            lightcolor=palette["border"],
                            darkcolor=palette["border"])
        style.configure("TSeparator", background=palette["border"])
        for name in ("TButton", "TCheckbutton", "TRadiobutton"):
            style.configure(name, background=palette["bg"],
                            foreground=palette["fg"])
            style.map(name, background=[("active", palette["surface"])])
        style.configure("TEntry", fieldbackground=palette["surface"],
                        foreground=palette["fg"])
        style.configure("TCombobox", fieldbackground=palette["surface"],
                        foreground=palette["fg"])
        style.map("TCombobox",
                  fieldbackground=[("readonly", palette["surface"])],
                  foreground=[("readonly", palette["fg"])])
        style.configure("TSpinbox", fieldbackground=palette["surface"],
                        foreground=palette["fg"])
        style.configure("TNotebook", background=palette["bg"], borderwidth=0)
        style.configure("TNotebook.Tab", padding=(10, 4),
                        background=palette["tab_bg"],
                        foreground=palette["tab_fg"])
        style.map(
            "TNotebook.Tab",
            background=[("selected", palette["tab_selected"]),
                        ("active", palette["tab_active"])],
            foreground=[("selected", palette["tab_selected_fg"]),
                        ("active", palette["fg"])])
        style.configure("Treeview", rowheight=22,
                        background=palette["surface"],
                        fieldbackground=palette["surface"],
                        foreground=palette["fg"])
        style.map("Treeview", background=[("selected", palette["selection"])],
                  foreground=[("selected", palette["fg"])])
        style.configure("Treeview.Heading", background=palette["bg"],
                        foreground=palette["fg"])
        style.configure("Status.TLabel", padding=(8, 3),
                        background=palette["bg"], foreground=palette["fg"])

        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont",
                     "TkHeadingFont", "TkCaptionFont", "TkSmallCaptionFont",
                     "TkIconFont", "TkTooltipFont"):
            try:
                tkfont.nametofont(name, root=self.root).configure(
                    family=self.ui_font_family, size=self.ui_font_size)
            except tk.TclError:
                continue

    def _apply_theme(self):
        import tkinter.font as tkfont

        palette = self._palette()
        self._configure_styles()
        self.root.configure(background=palette["bg"])
        self.root.option_add("*Font", (self.ui_font_family, self.ui_font_size))

        pending = [self.root]
        editors = []
        gutters = set()
        while pending:
            widget = pending.pop()
            pending.extend(widget.winfo_children())
            if isinstance(widget, PythonText):
                editors.append(widget)
                gutters.add(widget._line_numbers)
                continue
            if widget in gutters:
                continue
            if isinstance(widget, ttk.Widget):
                continue
            if isinstance(widget, tk.Menu):
                widget.configure(
                    background=palette["surface"], foreground=palette["fg"],
                    activebackground=palette["selection"],
                    activeforeground=palette["fg"])
            else:
                options = {
                    "background": palette["surface"],
                    "foreground": palette["fg"],
                }
                if isinstance(widget, tk.PanedWindow):
                    options["background"] = palette["border"]
                if widget.winfo_class() in {"Text", "Entry"}:
                    options["insertbackground"] = palette["fg"]
                    options["selectbackground"] = palette["selection"]
                if widget.winfo_class() == "Listbox":
                    options["selectbackground"] = palette["selection"]
                    options["selectforeground"] = palette["fg"]
                for option, value in options.items():
                    try:
                        widget.configure(**{option: value})
                    except tk.TclError:
                        continue

            try:
                current_font = widget.cget("font")
            except (tk.TclError, AttributeError):
                current_font = ""
            if current_font and not str(current_font).startswith("Tk"):
                try:
                    font = tkfont.Font(root=widget, font=current_font)
                    if not hasattr(widget, "_turbopy_base_font_size"):
                        widget._turbopy_base_font_size = max(
                            1, abs(int(font.cget("size"))))
                    font.configure(
                        family=self.ui_font_family,
                        size=max(1, round(widget._turbopy_base_font_size
                                          * self.ui_font_size / 10)))
                    widget._turbopy_font = font
                    widget.configure(font=font)
                except (tk.TclError, TypeError, ValueError):
                    pass

        for editor in editors:
            editor.set_font_family(self.editor_font_family)
            editor.set_font_size(self.font_size)
            editor.apply_theme(palette)
        if hasattr(self, "analysis_panel"):
            self.analysis_panel.apply_detail_theme(palette)
        self.root.event_generate("<<TurboPyThemeChanged>>", when="tail")

    def _plugin_dirs(self) -> list[str]:
        here = os.path.dirname(os.path.abspath(__file__))
        dirs = [os.path.join(here, "plugins")]
        dirs.append(self.plugin_dir)
        return dirs

    def open_configuration(self):
        ConfigurationDialog(self.root, self)

    def _save_settings(self):
        self._capture_pane_ratios()
        try:
            os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
            with open(self.settings_path, "w", encoding="utf-8") as fh:
                json.dump(self.settings, fh, ensure_ascii=False, indent=2)
        except OSError as exc:
            messagebox.showerror(
                "Configuración", f"No se pudieron guardar las preferencias:\n{exc}",
                parent=self.root)
            return False
        return True

    def _bind_pane_split(self, widget, key, default_ratio):
        self._pane_splits[key] = {
            "widget": widget,
            "default": default_ratio,
            "pending": False,
            "initialized": False,
        }
        on_layout_change = lambda _event, key=key: self._schedule_pane_split(
            key, reset=True)
        widget.bind("<Configure>", on_layout_change, add="+")
        widget.bind("<Map>", on_layout_change, add="+")
        self._schedule_pane_split(key)

    def _schedule_pane_split(self, key, reset=False):
        state = self._pane_splits.get(key)
        if state is None:
            return
        if reset:
            state["initialized"] = False
        if state["pending"] or state["initialized"]:
            return
        state["pending"] = True
        self.root.after_idle(lambda key=key: self._restore_pane_split(key))

    def _restore_pane_split(self, key):
        state = self._pane_splits[key]
        state["pending"] = False
        widget = state["widget"]
        try:
            if not widget.winfo_ismapped() or len(widget.panes()) < 2:
                return
            dimension = (widget.winfo_width()
                         if str(widget.cget("orient")) == "horizontal"
                         else widget.winfo_height())
            if dimension <= 1:
                return
            ratio = self.settings["pane_ratios"].get(key, state["default"])
            orientation = str(widget.cget("orient"))
            self._set_pane_sash_position(
                widget, orientation, round(dimension * ratio / 100))
        except tk.TclError:
            return
        state["initialized"] = True

    @staticmethod
    def _set_pane_sash_position(widget, orientation, position):
        if hasattr(widget, "sashpos"):
            widget.sashpos(0, position)
        elif orientation == "horizontal":
            widget.sash_place(0, position, 0)
        else:
            widget.sash_place(0, 0, position)

    @staticmethod
    def _get_pane_sash_position(widget, orientation):
        if hasattr(widget, "sashpos"):
            return widget.sashpos(0)
        coordinates = widget.sash_coord(0)
        return coordinates[0 if orientation == "horizontal" else 1]

    def _capture_pane_ratios(self):
        ratios = self.settings.get("pane_ratios", {}).copy()
        for key, state in self._pane_splits.items():
            widget = state["widget"]
            try:
                if not widget.winfo_ismapped() or len(widget.panes()) < 2:
                    continue
                orientation = str(widget.cget("orient"))
                dimension = (widget.winfo_width()
                             if orientation == "horizontal"
                             else widget.winfo_height())
                if dimension <= 1:
                    continue
                position = self._get_pane_sash_position(widget, orientation)
                ratios[key] = round(max(1, min(99, position * 100 / dimension)), 2)
            except (IndexError, tk.TclError):
                continue
        self.settings["pane_ratios"] = ratios

    def _restore_open_files(self):
        for path in self.settings["open_files"]:
            if not os.path.isfile(path):
                continue
            try:
                text = self.editor.open_file(path, focus=False)
            except (OSError, tk.TclError):
                continue
            position = self.settings["cursor_positions"].get(path)
            if position:
                try:
                    text.mark_set("insert", position)
                    text.see("insert")
                except tk.TclError:
                    pass

        active_file = self.settings["active_file"]
        text = self.editor.pages.get(active_file)
        if text is not None:
            self.editor.nb.select(text.master)
            self.editor._sync_selection()
            self.update_cursor_position()

    def _restore_window_geometry(self):
        geometry = self.settings["window_geometry"]
        match = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", geometry)
        if not match:
            return False
        width, height, x, y = map(int, match.groups())
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        width = min(max(width, min(800, screen_width)), screen_width)
        height = min(max(height, min(500, screen_height)), screen_height)
        x = max(0, min(x, screen_width - width))
        y = max(0, min(y, screen_height - height))
        try:
            self.root.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            return False
        return True

    def _save_session_state(self):
        try:
            geometry = self.root.geometry()
            maximized = self.root.state() == "zoomed"
        except tk.TclError:
            geometry, maximized = "", True

        open_files = []
        cursor_positions = {}
        for path, text in self.editor.pages.items():
            if path.startswith("<sin título"):
                continue
            open_files.append(path)
            try:
                cursor_positions[path] = text.index("insert")
            except tk.TclError:
                pass
        active = self.editor.current()
        self.settings.update({
            "window_geometry": geometry,
            "window_maximized": maximized,
            "window_state_saved": True,
            "project_path": self.project_path or "",
            "open_files": open_files,
            "active_file": self.editor._path_of(active) if active else "",
            "cursor_positions": cursor_positions,
        })
        self._save_settings()

    def apply_preferences(self, *, ui_font_family, ui_font_size,
                          editor_font_family, editor_font_size, color_mode,
                          python_dir, libraries_dir, plugin_dir):
        previous_plugin_dir = self.plugin_dir
        self.ui_font_family = ui_font_family
        self.ui_font_size = ui_font_size
        self.editor_font_family = editor_font_family
        self.font_size = editor_font_size
        self.color_mode = color_mode
        self.python_dir = python_dir
        self.python_executable = os.path.join(self.python_dir, "python.exe")
        self.libraries_dir = libraries_dir
        self.plugin_dir = plugin_dir
        self.settings.update({
            "ui_font_family": self.ui_font_family,
            "ui_font_size": self.ui_font_size,
            "editor_font_family": self.editor_font_family,
            "editor_font_size": self.font_size,
            "color_mode": self.color_mode,
            "python_dir": self.python_dir,
            "libraries_dir": self.libraries_dir,
            "plugin_dir": self.plugin_dir,
        })
        self._save_settings()
        self._apply_theme()
        if hasattr(self, "plugin_manager") and previous_plugin_dir != self.plugin_dir:
            self.plugin_manager.plugin_dirs = self._plugin_dirs()
            self.reload_plugins()
        self.log_status("Configuración aplicada")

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
        proj_menu.add_command(label="Crear nuevo proyecto…",
                              command=self.create_project_dialog)
        proj_menu.add_command(label="Abrir carpeta…",
                              command=self.open_folder_dialog)
        proj_menu.add_command(label="Cerrar Proyecto",
                              command=self.close_project)
        proj_menu.add_command(label="Re-analizar proyecto",
                              command=self.refresh_analysis)
        proj_menu.add_separator()
        proj_menu.add_command(label="Ejecutar proyecto",
                              command=self.run_project)
        proj_menu.add_command(label="Ver paso a paso",
                              command=self.step_through_project)
        proj_menu.add_command(label="Seguimiento de ejecución",
                              command=self.follow_project_execution)
        proj_menu.add_command(label="Paquetes Python…",
                              command=self.manage_python_packages)
        proj_menu.add_separator()
        proj_menu.add_command(label="Exportar informe de análisis…",
                              command=self.export_report)
        menubar.add_cascade(label="Proyectos", menu=proj_menu)

        config_menu = tk.Menu(menubar, tearoff=0)
        config_menu.add_command(label="Preferencias…",
                                command=self.open_configuration)
        menubar.add_cascade(label="Configuración", menu=config_menu)

        self.plugin_menu = tk.Menu(menubar, tearoff=0)
        self.plugin_menu.add_command(label="Recargar plugins…",
                                command=self.reload_plugins)
        self.plugin_menu.add_command(label="Cargar plugin desde fichero…",
                                command=self.load_plugin_dialog)
        self.plugin_menu.add_separator()
        self.plugin_menu.add_command(label="Gestionar plugins…",
                                     command=self.manage_plugins)
        menubar.add_cascade(label="Plugins", menu=self.plugin_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Acerca de turbopy", command=self.about)
        menubar.add_cascade(label="Ayuda", menu=help_menu)
        self.root.configure(menu=menubar)

        # Área principal redimensionable; el panel derecho conserva su proporción
        # respecto al editor aunque aumente el número de pestañas.
        self.main_area = ttk.PanedWindow(self.root, orient="horizontal")
        self.main_area.pack(fill="both", expand=True)

        self.analysis_panel = AnalysisPanel(self.main_area, self)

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

    # -- comandos de ficheros ----------------------------------------------------
    def new_file(self):
        text = self.editor.new_file()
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
        self._set_window_title()
        self.log_status(f"Abierto: {os.path.basename(path)}")
        return text

    def open_folder_dialog(self):
        path = filedialog.askdirectory(parent=self.root)
        if path:
            self.open_project(path)

    def create_project_dialog(self):
        parent = filedialog.askdirectory(
            title="Seleccionar ubicación del nuevo proyecto",
            parent=self.root)
        if not parent:
            return

        name = simpledialog.askstring(
            "Crear nuevo proyecto", "Nombre del proyecto:", parent=self.root)
        if name is None:
            return
        name = name.strip()
        if not name or name in (".", "..") or os.path.basename(name) != name:
            messagebox.showerror(
                APP_NAME, "Introduce un nombre de carpeta válido.",
                parent=self.root)
            return

        path = os.path.join(parent, name)
        if os.path.exists(path):
            messagebox.showerror(
                APP_NAME, "Ya existe un fichero o carpeta con ese nombre.",
                parent=self.root)
            return
        try:
            os.makedirs(path)
        except OSError as exc:
            messagebox.showerror(
                APP_NAME, f"No se pudo crear el proyecto: {exc}",
                parent=self.root)
            return
        self.open_project(path)

    def open_project(self, path: str):
        path = os.path.abspath(path)
        if not os.path.isdir(path):
            messagebox.showerror(APP_NAME, "La carpeta no existe.",
                                 parent=self.root)
            return
        self.project_path = path
        self.refresh_analysis()
        self.root.event_generate("<<TurboPyProjectChanged>>", when="tail")
        self.log_status(f"Proyecto abierto: {path}")
        self._set_window_title()

    def close_project(self):
        for text in list(self.editor.pages.values()):
            if not text._dirty:
                continue
            name = self.editor._tab_name(text) or "sin título"
            answer = messagebox.askyesnocancel(
                APP_NAME, f"¿Guardar cambios de {name}?",
                parent=self.root)
            if answer is None:
                return
            if answer and self.editor.save(text) is None:
                return
            if not answer:
                text._dirty = False

        self.editor.close_all()
        for close_window in tuple(self._project_windows.values()):
            close_window()
        for process in tuple(self._running_processes):
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
            self._running_processes.discard(process)

        self.project_path = None
        self.refresh_analysis()
        self.root.event_generate("<<TurboPyProjectChanged>>", when="tail")
        self._save_session_state()
        self._set_window_title()
        self.log_status("Proyecto cerrado")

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

    def _select_project_script(self):
        if not self._require_project():
            return None

        project = self.project_path
        editor = self.editor.current()
        script = self.editor._path_of(editor) if editor else None
        if script and not script.lower().endswith(".py"):
            script = None
        if script and editor._dirty:
            if not messagebox.askyesno(
                    APP_NAME, "El fichero activo tiene cambios sin guardar. ¿Guardarlo antes de continuar?",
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
                return None
            try:
                if os.path.commonpath((os.path.abspath(project),
                                       os.path.abspath(script))) != os.path.abspath(project):
                    messagebox.showerror(APP_NAME, "El programa debe estar dentro del proyecto.",
                                         parent=self.root)
                    return None
            except ValueError:
                messagebox.showerror(APP_NAME, "El programa debe estar dentro del proyecto.",
                                     parent=self.root)
                return None

        return script

    def step_through_project(self):
        self._open_step_debugger()

    def follow_project_execution(self):
        self._open_step_debugger(autoplay=True)

    def _open_step_debugger(self, *, autoplay=False):
        script = self._select_project_script()
        if not script:
            return
        try:
            StepDebuggerDialog(self.root, self, script, autoplay=autoplay)
        except (OSError, ValueError, SyntaxError) as exc:
            messagebox.showerror(APP_NAME,
                                 f"No se puede simular el programa: {exc}",
                                 parent=self.root)

    def run_project(self):
        script = self._select_project_script()
        if not script:
            return
        project = self.project_path

        external_modules = sorted(
            analyzer.external_libraries(analyzer.analyze_project(project))
        )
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
        state["closed"] = False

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
                try:
                    process.terminate()
                except OSError:
                    pass
                status.set("Deteniendo el programa…")

        input_entry.bind("<Return>", send_input)
        send_button.configure(command=send_input)
        stop_button.configure(command=stop_program)

        def close_output():
            state["closed"] = True
            stop_program()
            self._running_processes.discard(state["process"])
            self._project_windows.pop(output, None)
            if output.winfo_exists():
                output.destroy()

        output.protocol("WM_DELETE_WINDOW", close_output)
        self._project_windows[output] = close_output

        def execute():
            runtime = PythonRuntime(self.python_executable, self.libraries_dir)
            version = runtime.ensure_installed()
            missing = runtime.missing_imports(external_modules)
            if missing:
                return version, missing, None
            return version, [], runtime.start_script(script, working_directory=project)

        def finished(result, error):
            if state["closed"]:
                if not error and result and len(result) > 2 and result[2]:
                    process = result[2]
                    if process.poll() is None:
                        try:
                            process.terminate()
                        except OSError:
                            pass
                return
            if not output.winfo_exists():
                return
            if error:
                append_output(str(error))
                status.set("No se pudo ejecutar el programa.")
            else:
                version, missing, process = result
                if missing:
                    modules = "\n".join(f"  • {name}" for name in missing)
                    append_output(
                        "Estas librerías externas no están instaladas en los "
                        "paquetes de TurboPy:\n\n"
                        f"{modules}"
                    )
                    status.set("Faltan dependencias externas.")
                    if messagebox.askyesno(
                            APP_NAME,
                            "Faltan estas librerías externas:\n\n"
                            f"{modules}\n\n"
                            "¿Instalarlas ahora y ejecutar el programa?",
                            parent=output):
                        status.set("Instalando librerías externas…")
                        append_output("\n\nInstalando dependencias…\n")

                        def install_and_execute():
                            runtime = PythonRuntime(
                                self.python_executable, self.libraries_dir
                            )
                            version = runtime.ensure_installed()
                            for module in missing:
                                runtime.install_package(module)
                            still_missing = runtime.missing_imports(external_modules)
                            if still_missing:
                                names = ", ".join(still_missing)
                                raise RuntimeError(
                                    "No se pudieron resolver estas librerías "
                                    f"después de instalarlas: {names}"
                                )
                            process = runtime.start_script(
                                script, working_directory=project
                            )
                            return version, [], process

                        self._run_async(install_and_execute, finished)
                    return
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
        self.settings["editor_font_size"] = self.font_size
        self._save_settings()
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
        self._save_session_state()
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
        paths = self.plugin_manager.discover()
        self._known_plugin_paths = {}
        for path in paths:
            name = os.path.splitext(os.path.basename(path))[0]
            self._known_plugin_paths.setdefault(name, path)
        disabled = set(self.settings["disabled_plugins"])
        for path in paths:
            name = os.path.splitext(os.path.basename(path))[0]
            if name in disabled:
                continue
            self.plugin_manager.load_file(path)
        for name, info in self.plugin_manager.plugins.items():
            if info.error:
                self.log_status(f"Plugin «{name}» falló: {info.error.splitlines()[0]}")
        self._rebuild_plugin_menu()

    def _register_plugin_ui(self, info):
        """Reconstruye el menú con los elementos de plugins cargados."""
        self._rebuild_plugin_menu()

    def _rebuild_plugin_menu(self):
        last = self.plugin_menu.index("end")
        while last is not None and last >= 4:
            self.plugin_menu.delete(last)
            last = self.plugin_menu.index("end")
        for info in self.plugin_manager.plugins.values():
            if info.error:
                continue
            for label, callback in info.menu_entries:
                self.plugin_menu.add_separator()
                self.plugin_menu.add_command(
                    label=f"[plugin] {label}", command=callback)

    def register_plugin_menu_item(self, label: str, callback):
        info = self.plugin_manager._loading_info
        if info is None:
            module_name = getattr(callback, "__module__", "")
            prefix = "turbopy_plugin_"
            if module_name.startswith(prefix):
                info = self.plugin_manager.plugins.get(module_name[len(prefix):])
        if info is not None:
            info.menu_entries.append((label, callback))
            if self.plugin_manager._loading_info is None:
                self._rebuild_plugin_menu()

    def register_plugin_command(self, name: str, callback):
        info = self.plugin_manager._loading_info
        if info is None:
            module_name = getattr(callback, "__module__", "")
            prefix = "turbopy_plugin_"
            if module_name.startswith(prefix):
                info = self.plugin_manager.plugins.get(module_name[len(prefix):])
        if info is not None:
            info.commands[name] = callback

    def manage_plugins(self):
        for path in self.plugin_manager.discover():
            name = os.path.splitext(os.path.basename(path))[0]
            self._known_plugin_paths.setdefault(name, path)
        for name, info in self.plugin_manager.plugins.items():
            self._known_plugin_paths.setdefault(name, info.path)
        PluginManagerDialog(self.root, self)

    def set_plugin_enabled(self, name: str, enabled: bool) -> bool:
        disabled = set(self.settings["disabled_plugins"])
        if enabled:
            path = self._known_plugin_paths.get(name)
            if name not in self.plugin_manager.plugins:
                if not path or not os.path.isfile(path):
                    messagebox.showerror(
                        "Plugins", f"No se encuentra el plugin «{name}».",
                        parent=self.root)
                    return False
                self.plugin_manager.load_file(path)
            disabled.discard(name)
        else:
            self.plugin_manager.unload(name)
            disabled.add(name)

        self.settings["disabled_plugins"] = sorted(disabled, key=str.casefold)
        self._save_settings()
        self._rebuild_plugin_menu()
        self.log_status(f"Plugin «{name}» {'activado' if enabled else 'desactivado'}")
        return True

    def reload_plugins(self):
        for name in list(self.plugin_manager.plugins):
            self.plugin_manager.unload(name)
        self._load_plugins()
        self.log_status(f"Plugins recargados: {len(self.plugin_manager.plugins)}")

    def load_plugin_dialog(self):
        path = filedialog.askopenfilename(
            filetypes=[("Plugin Python", "*.py"), ("Todos", "*.*")],
            parent=self.root)
        if not path:
            return
        name = os.path.splitext(os.path.basename(path))[0]
        self._known_plugin_paths[name] = path
        info = self.plugin_manager.load_file(path)
        disabled = set(self.settings["disabled_plugins"])
        disabled.discard(info.name)
        self.settings["disabled_plugins"] = sorted(disabled, key=str.casefold)
        self._save_settings()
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
            f"Programado por {AUTHOR}.\n\n"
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
