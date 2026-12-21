# -*- coding: utf-8 -*-
"""Autocompletado explícito del editor mediante un endpoint LLM compatible."""

import json
import os
import threading
import urllib.request

import tkinter as tk
from tkinter import ttk


_api = None
_settings = {}
_binding_id = None
_modified_binding_id = None
_preview = None
_request_number = 0
_auto_jobs = {}
_suppressed_edits = set()
_last_auto_sources = {}
_AUTO_DELAY_MS = 700

_DEFAULTS = {
    "endpoint": "http://localhost:11434/v1/chat/completions",
    "model": "qwen2.5-coder:7b",
    "api_key": "",
    "auto_complete": False,
}


def _settings_path():
    return os.path.join(os.path.expanduser("~"), ".turbopy", "llms.json")


def _load_settings():
    settings = dict(_DEFAULTS)
    try:
        with open(_settings_path(), "r", encoding="utf-8") as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            for key in settings:
                if key == "auto_complete" and isinstance(stored.get(key), bool):
                    settings[key] = stored[key]
                elif key != "auto_complete" and isinstance(stored.get(key), str):
                    settings[key] = stored[key]
    except (OSError, ValueError, TypeError):
        pass
    return settings


def _save_settings():
    path = _settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(_settings, fh, ensure_ascii=False, indent=2)


def _configure_endpoint():
    dialog = tk.Toplevel(_api._app.root)
    dialog.title("Configuración del endpoint LLM")
    dialog.transient(_api._app.root)
    dialog.resizable(False, False)
    dialog.columnconfigure(1, weight=1)

    endpoint = tk.StringVar(dialog, value=_settings["endpoint"])
    model = tk.StringVar(dialog, value=_settings["model"])
    api_key = tk.StringVar(dialog)
    clear_key = tk.BooleanVar(dialog, value=False)
    auto_complete = tk.BooleanVar(dialog, value=_settings["auto_complete"])

    ttk.Label(dialog, text="Endpoint:").grid(
        row=0, column=0, sticky="w", padx=(12, 8), pady=(12, 6))
    ttk.Entry(dialog, textvariable=endpoint, width=58).grid(
        row=0, column=1, sticky="ew", padx=(0, 12), pady=(12, 6))
    ttk.Label(dialog, text="Modelo:").grid(
        row=1, column=0, sticky="w", padx=(12, 8), pady=6)
    ttk.Entry(dialog, textvariable=model, width=58).grid(
        row=1, column=1, sticky="ew", padx=(0, 12), pady=6)
    ttk.Label(dialog, text="Clave API:").grid(
        row=2, column=0, sticky="w", padx=(12, 8), pady=6)
    ttk.Entry(dialog, textvariable=api_key, show="*", width=58).grid(
        row=2, column=1, sticky="ew", padx=(0, 12), pady=6)
    ttk.Label(
        dialog,
        text="Si se deja vacía, se conserva la clave guardada.",
    ).grid(row=3, column=1, sticky="w", padx=(0, 12), pady=(0, 4))
    ttk.Checkbutton(
        dialog, text="Eliminar la clave guardada", variable=clear_key,
    ).grid(row=4, column=1, sticky="w", padx=(0, 12), pady=(0, 8))
    ttk.Checkbutton(
        dialog,
        text="Solicitar sugerencias automáticamente tras 700 ms sin escribir",
        variable=auto_complete,
    ).grid(row=5, column=0, columnspan=2, sticky="w", padx=12, pady=(0, 8))

    buttons = ttk.Frame(dialog)
    buttons.grid(row=6, column=0, columnspan=2, sticky="e", padx=12, pady=(0, 12))

    def save():
        endpoint_value = endpoint.get().strip()
        model_value = model.get().strip()
        if not endpoint_value or not model_value:
            _api.status("El endpoint y el modelo no pueden estar vacíos")
            return
        previous = dict(_settings)
        _settings["endpoint"] = endpoint_value
        _settings["model"] = model_value
        _settings["auto_complete"] = auto_complete.get()
        if clear_key.get():
            _settings["api_key"] = ""
        elif api_key.get():
            _settings["api_key"] = api_key.get()
        try:
            _save_settings()
        except OSError as exc:
            _settings.update(previous)
            _api.status(f"No se pudieron guardar los ajustes: {exc}")
            return
        if not _settings["auto_complete"]:
            _cancel_auto_jobs()
        _api.status("Endpoint, modelo y clave API configurados")
        dialog.destroy()

    ttk.Button(buttons, text="Cancelar", command=dialog.destroy).pack(
        side="right", padx=(6, 0))
    ttk.Button(buttons, text="Guardar", command=save).pack(side="right")
    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    dialog.grab_set()
    dialog.focus_set()
    dialog.wait_window()


def _extract_completion(data):
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        choice = choices[0]
        if isinstance(choice, dict):
            message = choice.get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                return message["content"]
            if isinstance(choice.get("text"), str):
                return choice["text"]
    for key in ("response", "generated_text", "completion"):
        if isinstance(data.get(key), str):
            return data[key]
    raise ValueError("La respuesta no contiene texto de autocompletado")


def _request_completion(source, cursor_offset):
    before = source[:cursor_offset][-4000:]
    after = source[cursor_offset:][:2000]
    prompt = ("Completa el código Python en la posición <CURSOR>. Devuelve "
              "únicamente el texto que debe insertarse en esa posición, sin "
              "Markdown ni explicaciones.\n\n" + before + "<CURSOR>" + after)
    body = json.dumps({
        "model": _settings["model"],
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 256,
        "temperature": 0.2,
        "stream": False,
    }).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    }
    if _settings["api_key"]:
        headers["Authorization"] = f"Bearer {_settings['api_key']}"
    request = urllib.request.Request(
        _settings["endpoint"], data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode("utf-8"))
    completion = _extract_completion(data).strip()
    if completion.startswith("```"):
        completion = completion.split("\n", 1)[-1]
        if completion.endswith("```"):
            completion = completion[:-3].rstrip()
    if not completion:
        raise ValueError("El endpoint devolvió una sugerencia vacía")
    return completion[:4000]


def _clear_preview(unset_anchor=True, suppress_edit=False):
    global _preview
    state = _preview
    if state is None:
        return None
    _preview = None
    editor = state["editor"]
    for sequence, binding_id in state["bindings"]:
        try:
            editor.unbind(sequence, binding_id)
        except tk.TclError:
            pass
    anchor = state["anchor"]
    try:
        if suppress_edit:
            _suppressed_edits.add(editor)
        editor.delete(anchor, f"{anchor}+1c")
        if unset_anchor:
            editor.mark_unset(anchor)
    except tk.TclError:
        pass
    try:
        state["label"].destroy()
    except tk.TclError:
        pass
    return anchor


def _dismiss_preview(event=None, suppress_edit=False):
    _clear_preview(suppress_edit=suppress_edit)
    return "break" if event and getattr(event, "keysym", None) == "Escape" else None


def _show_completion(editor, source, cursor, completion):
    global _preview
    try:
        if not editor.winfo_exists():
            return
        if (editor.get("1.0", "end-1c") != source
                or editor.index("insert") != cursor):
            _api.status("Sugerencia descartada: el código o cursor cambió")
            return
    except tk.TclError:
        return

    _clear_preview()
    _last_auto_sources[editor] = source
    anchor = "_turbopy_llm_preview"
    editor.mark_set(anchor, cursor)
    editor.mark_gravity(anchor, "left")
    label = tk.Label(
        editor, text=completion, anchor="nw", justify="left",
        foreground="#888888", background=editor.cget("background"),
        font=editor.cget("font"), borderwidth=0, highlightthickness=0,
        padx=0, pady=0, takefocus=0)
    editor.window_create(anchor, window=label, align="top")

    def accept(event=None):
        state = _preview
        if state is None or state["editor"] is not editor:
            return "break"
        try:
            if editor.get("1.0", "end-1c") != source:
                _clear_preview(suppress_edit=True)
                _api.status("Sugerencia descartada: el código cambió")
                return "break"
            insertion_point = _clear_preview(
                unset_anchor=False, suppress_edit=True)
            _last_auto_sources[editor] = source + completion
            _suppressed_edits.add(editor)
            editor.insert(insertion_point, completion)
            editor.mark_set("insert", f"{insertion_point}+{len(completion)}c")
            editor.mark_unset(insertion_point)
            editor.focus_set()
            editor.highlight_async()
            editor.app.update_cursor_position()
            _api.status("Autocompletado insertado")
        except tk.TclError:
            _suppressed_edits.discard(editor)
        return "break"

    def dismiss_on_key(event):
        if event.keysym in {
                "Shift_L", "Shift_R", "Control_L", "Control_R",
                "Alt_L", "Alt_R", "Meta_L", "Meta_R", "Caps_Lock"}:
            return
        manual_request = (event.keysym == "space" and event.state & 0x0004)
        _dismiss_preview(
            event,
            suppress_edit=(event.keysym == "Escape" or manual_request))

    def dismiss_on_click(event):
        _dismiss_preview(event, suppress_edit=True)

    bindings = [
        ("<KeyPress-Tab>", editor.bind("<KeyPress-Tab>", accept, add="+")),
        ("<KeyPress>", editor.bind("<KeyPress>", dismiss_on_key, add="+")),
        ("<Button-1>", editor.bind("<Button-1>", dismiss_on_click, add="+")),
    ]
    label.bind("<Button-1>", lambda event: _dismiss_preview(
        event, suppress_edit=True), add="+")
    _preview = {"editor": editor, "anchor": anchor, "label": label,
                "bindings": bindings}
    _api.status("Vista previa lista: pulsa Tab para insertarla")


def _complete(event=None, editor=None):
    global _request_number
    if editor is None:
        editor = _api.get_editor()
    if editor is None:
        _api.status("No hay un editor activo")
        return "break"
    try:
        source = editor.get("1.0", "end-1c")
        cursor = editor.index("insert")
        cursor_offset = len(editor.get("1.0", "insert"))
    except tk.TclError:
        return "break"

    _request_number += 1
    request_number = _request_number
    _clear_preview(suppress_edit=True)
    _api.status("Consultando endpoint LLM…")

    def worker():
        try:
            result = _request_completion(source, cursor_offset)
            error = None
        except Exception as exc:
            result = None
            error = str(exc)

        def finish():
            if request_number != _request_number:
                return
            if error:
                _api.status(f"Error del endpoint LLM: {error[:180]}")
            else:
                _show_completion(editor, source, cursor, result)

        try:
            _api._app.root.after(0, finish)
        except (tk.TclError, RuntimeError):
            pass

    threading.Thread(target=worker, daemon=True).start()
    return "break"


def _cancel_auto_jobs():
    for editor, job in list(_auto_jobs.items()):
        try:
            editor.after_cancel(job)
        except tk.TclError:
            pass
    _auto_jobs.clear()


def _automatic_completion(editor):
    _auto_jobs.pop(editor, None)
    if not _settings.get("auto_complete") or _api.get_editor() is not editor:
        return
    try:
        if not editor.get("1.0", "end-1c").strip():
            return
    except tk.TclError:
        return
    _complete(editor=editor)


def _on_editor_modified(event):
    editor = event.widget
    if getattr(editor, "app", None) is not _api._app:
        return
    if editor in _suppressed_edits:
        _suppressed_edits.discard(editor)
        return
    if not _settings.get("auto_complete"):
        return
    try:
        if not editor.winfo_exists():
            return
        source = editor.get("1.0", "end-1c")
        if _last_auto_sources.get(editor) == source:
            return
        _last_auto_sources[editor] = source
        previous = _auto_jobs.pop(editor, None)
        if previous is not None:
            editor.after_cancel(previous)
        _auto_jobs[editor] = editor.after(
            _AUTO_DELAY_MS,
            lambda target=editor: _automatic_completion(target))
    except tk.TclError:
        _auto_jobs.pop(editor, None)


def init(api):
    global _api, _settings, _binding_id, _modified_binding_id
    _api = api
    _settings = _load_settings()
    root = api._app.root
    _binding_id = root.bind_all("<Control-space>", _complete, add="+")
    _modified_binding_id = root.bind_all(
        "<<Modified>>", _on_editor_modified, add="+")
    api.register_menu_item("LLM ▸ Configurar endpoint…", _configure_endpoint)
    api.register_menu_item("LLM ▸ Solicitar autocompletado (Ctrl+Espacio)",
                           _complete)
    api.log("plugin «llms» cargado")


def shutdown(api):
    global _request_number, _binding_id, _modified_binding_id
    _request_number += 1
    _clear_preview()
    _cancel_auto_jobs()
    _suppressed_edits.clear()
    _last_auto_sources.clear()
    if _binding_id:
        try:
            api._app.root._unbind(
                ("bind", "all", "<Control-space>"), _binding_id)
        except tk.TclError:
            pass
        _binding_id = None
    if _modified_binding_id:
        try:
            api._app.root._unbind(
                ("bind", "all", "<<Modified>>"), _modified_binding_id)
        except tk.TclError:
            pass
        _modified_binding_id = None
    api.log("plugin «llms» descargado")
