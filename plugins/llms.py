# -*- coding: utf-8 -*-
"""Autocompletado y explicación de código mediante un endpoint LLM compatible."""

import json
import os
import queue
import threading
import urllib.request

import tkinter as tk
from tkinter import ttk


_api = None
_settings = {}
_binding_id = None
_modified_binding_id = None
_analysis_binding_id = None
_project_binding_id = None
_analysis_button = None
_analysis_request_number = 0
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
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):
                    parts = [part.get("text", "") for part in content
                             if isinstance(part, dict)]
                    text = "".join(part for part in parts if isinstance(part, str))
                    if text:
                        return text
            if isinstance(choice.get("text"), str):
                return choice["text"]
    for key in ("response", "generated_text", "completion"):
        if isinstance(data.get(key), str):
            return data[key]
    raise ValueError("La respuesta no contiene texto")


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


def _request_analysis(source):
    prompt = (
        "Analiza y explica en español el siguiente código Python. Explica su "
        "propósito, el flujo paso a paso, los datos de entrada y salida, y los "
        "posibles errores o casos límite relevantes. Distingue los hechos de "
        "las suposiciones y no inventes comportamiento que no aparezca en el "
        "código. Responde en texto claro y conciso, sin repetir el código. "
        "Usa exclusivamente el fragmento proporcionado, sin inferir contexto "
        "anterior ni posterior.\n\nCódigo seleccionado:\n"
        f"```python\n{source}\n```"
    )
    body = json.dumps({
        "model": _settings["model"],
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 800,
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
    with urllib.request.urlopen(request, timeout=45) as response:
        data = json.loads(response.read().decode("utf-8"))
    result = _extract_completion(data).strip()
    if not result:
        raise ValueError("El endpoint devolvió un análisis vacío")
    return result[:12000]


def _selected_analysis_target(panel, item):
    node = panel._nodes.get(item)
    if not node:
        return None
    if node[0] == "function":
        target = node[1]
    elif node[0] == "block":
        fa = panel._find_file(node[1])
        target = next((fn for fn in fa.blocks if fn.lineno == node[2]), None) \
            if fa else None
    else:
        return None
    if target is None:
        return None

    project_path = _api.get_project_path()
    if not project_path:
        return None
    path = os.path.join(project_path, target.filename)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as source_file:
            lines = source_file.read().splitlines()
    except OSError as exc:
        _api.status(f"No se pudo leer el código seleccionado: {exc}")
        return None
    code = "\n".join(lines[max(0, target.lineno - 1):target.end_lineno])
    if not code.strip():
        _api.status("No hay código disponible para analizar")
        return None
    return target, code


def _set_analysis_result(detail, text):
    start = "_turbopy_llm_analysis_start"
    end = "_turbopy_llm_analysis_end"
    detail.configure(state="normal")
    detail.delete(start, end)
    detail.mark_set(start, "end-1c")
    detail.mark_gravity(start, "left")
    detail.insert(start, text + "\n", "detail-body")
    detail.mark_set(end, f"{start}+{len(text) + 1}c")
    detail.configure(state="disabled")


def _analyze_selected(panel, item, target, code, button):
    global _analysis_request_number
    _analysis_request_number += 1
    request_number = _analysis_request_number
    detail = panel.detail
    button.configure(state="disabled")
    _set_analysis_result(detail, "Analizando código…")
    _api.status("Analizando el código seleccionado con el endpoint LLM…")
    result_queue = queue.Queue(maxsize=1)

    def worker():
        try:
            result = _request_analysis(code)
            error = None
        except Exception as exc:
            result = None
            error = str(exc)
        result_queue.put((result, error))

    def poll_result():
        if (request_number != _analysis_request_number
                or panel.tree.focus() != item):
            return
        try:
            result, error = result_queue.get_nowait()
        except queue.Empty:
            try:
                _api._app.root.after(100, poll_result)
            except (tk.TclError, RuntimeError):
                pass
            return

        if error:
            message = f"No se pudo completar el análisis: {error[:300]}"
            _api.status(message)
        else:
            message = result
            _api.status("Análisis con inteligencia artificial completado")
        try:
            if not detail.winfo_exists():
                return
            _set_analysis_result(detail, message)
            button.configure(state="normal")
        except Exception as exc:
            _api.status(f"No se pudo mostrar el análisis: {exc}")
            try:
                detail.configure(state="normal")
                detail.insert("end", f"\nError al mostrar el análisis: {exc}\n",
                              "detail-body")
                detail.configure(state="disabled")
            except tk.TclError:
                pass

    threading.Thread(target=worker, daemon=True).start()
    _api._app.root.after(100, poll_result)


def _render_analysis_section(panel, item):
    global _analysis_button
    if panel.tree.focus() != item:
        return
    selected = _selected_analysis_target(panel, item)
    if selected is None:
        return
    target, code = selected
    detail = panel.detail
    start = "_turbopy_llm_analysis_start"
    end = "_turbopy_llm_analysis_end"
    detail.configure(state="normal")
    for mark in (start, end):
        detail.mark_unset(mark)
    detail.insert("end", "\nAnálisis con inteligencia artificial\n".upper(),
                  "detail-section")
    button = ttk.Button(
        detail, text="Analizar de nuevo",
        command=lambda: _analyze_selected(panel, item, target, code, button))
    detail.window_create("end", window=button, align="center")
    detail.insert("end", "\n")
    detail.mark_set(start, "end-1c")
    detail.mark_gravity(start, "left")
    detail.insert(start, "Preparando el análisis…\n",
                  "detail-body")
    detail.mark_set(end, "end-1c")
    detail.configure(state="disabled")
    _analysis_button = button
    _analyze_selected(panel, item, target, code, button)


def _on_analysis_selection(event):
    global _analysis_request_number, _analysis_button
    panel = _api._app.analysis_panel
    tree = event.widget
    item = tree.focus()
    _analysis_request_number += 1
    if _analysis_button is not None:
        try:
            _analysis_button.destroy()
        except tk.TclError:
            pass
        _analysis_button = None
    try:
        tree.after_idle(lambda: _render_analysis_section(panel, item))
    except tk.TclError:
        pass


def _clear_analysis_section(event=None):
    global _analysis_request_number, _analysis_button
    _analysis_request_number += 1
    if _analysis_button is not None:
        try:
            _analysis_button.destroy()
        except tk.TclError:
            pass
        _analysis_button = None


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
    global _analysis_binding_id, _project_binding_id
    _api = api
    _settings = _load_settings()
    root = api._app.root
    _binding_id = root.bind_all("<Control-space>", _complete, add="+")
    _modified_binding_id = root.bind_all(
        "<<Modified>>", _on_editor_modified, add="+")
    _analysis_binding_id = api._app.analysis_panel.tree.bind(
        "<<TreeviewSelect>>", _on_analysis_selection, add="+")
    _project_binding_id = root.bind(
        "<<TurboPyProjectAnalysisRebuilt>>", _clear_analysis_section, add="+")
    api.register_menu_item("LLM ▸ Configurar endpoint…", _configure_endpoint)
    api.register_menu_item("LLM ▸ Solicitar autocompletado (Ctrl+Espacio)",
                           _complete)
    api.log("plugin «llms» cargado")


def shutdown(api):
    global _request_number, _binding_id, _modified_binding_id
    global _analysis_binding_id, _project_binding_id
    _clear_analysis_section()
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
    if _analysis_binding_id:
        try:
            api._app.analysis_panel.tree.unbind(
                "<<TreeviewSelect>>", _analysis_binding_id)
        except tk.TclError:
            pass
        _analysis_binding_id = None
    if _project_binding_id:
        try:
            api._app.root.unbind(
                "<<TurboPyProjectAnalysisRebuilt>>", _project_binding_id)
        except tk.TclError:
            pass
        _project_binding_id = None
    api.log("plugin «llms» descargado")
