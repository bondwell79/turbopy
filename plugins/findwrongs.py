# -*- coding: utf-8 -*-
"""Marca errores de sintaxis en el editor mientras se escribe."""

import tkinter as tk


_api = None
_binding_id = None
_theme_binding_id = None
_jobs = {}
_last_errors = {}

_LINE_TAG = "findwrongs-error-line"
_ERROR_TAG = "findwrongs-error"
_DEBOUNCE_MS = 300


def _configure_editor(editor):
    dark = editor.app.color_mode == "noche"
    editor.tag_configure(
        _LINE_TAG, background="#4b1f26" if dark else "#ffe3e3")
    editor.tag_configure(
        _ERROR_TAG,
        foreground="#ffb4ab" if dark else "#b42318",
        underline=True)
    editor.tag_raise(_LINE_TAG)
    editor.tag_raise(_ERROR_TAG)


def _theme_changed(event=None):
    for editor in _api._app.editor.pages.values():
        try:
            _configure_editor(editor)
        except tk.TclError:
            continue


def _modified(event):
    editor = event.widget
    if getattr(editor, "app", None) is not _api._app:
        return
    try:
        if not editor.winfo_exists():
            return
        _configure_editor(editor)
        pending = _jobs.pop(editor, None)
        if pending is not None:
            editor.after_cancel(pending)
        _jobs[editor] = editor.after(
            _DEBOUNCE_MS, lambda target=editor: _check(target))
    except tk.TclError:
        _jobs.pop(editor, None)


def _check(editor):
    _jobs.pop(editor, None)
    try:
        if not editor.winfo_exists():
            return
        source = editor.get("1.0", "end-1c")
        editor.tag_remove(_LINE_TAG, "1.0", "end")
        editor.tag_remove(_ERROR_TAG, "1.0", "end")
        compile(source, "<editor>", "exec")
        had_error = _last_errors.pop(editor, None)
        if had_error:
            _api.status("Sintaxis correcta")
        return
    except SyntaxError as exc:
        line = max(1, exc.lineno or 1)
        start = max(0, (exc.offset or 1) - 1)
        end = max(start + 1, (getattr(exc, "end_offset", None) or start + 2) - 1)
        try:
            editor.tag_add(_LINE_TAG, f"{line}.0", f"{line}.end")
            editor.tag_add(_ERROR_TAG, f"{line}.{start}", f"{line}.{end}")
            editor.tag_raise(_LINE_TAG)
            editor.tag_raise(_ERROR_TAG)
        except tk.TclError:
            return
        message = (line, exc.msg)
        if _last_errors.get(editor) != message:
            _api.status(f"Error de sintaxis, línea {line}: {exc.msg}")
        _last_errors[editor] = message
    except (ValueError, OverflowError) as exc:
        _api.status(f"No se pudo comprobar la sintaxis: {exc}")
    except tk.TclError:
        return


def init(api):
    global _api, _binding_id, _theme_binding_id
    _api = api
    root = api._app.root
    _binding_id = root.bind_all("<<Modified>>", _modified, add="+")
    _theme_binding_id = root.bind_all(
        "<<ThemeChanged>>", _theme_changed, add="+")
    for editor in api._app.editor.pages.values():
        _configure_editor(editor)
    api.log("plugin «findwrongs» cargado")


def shutdown(api):
    global _binding_id, _theme_binding_id
    root = api._app.root
    if _binding_id:
        try:
            root.unbind("<<Modified>>", _binding_id)
        except tk.TclError:
            pass
        _binding_id = None
    if _theme_binding_id:
        try:
            root.unbind("<<ThemeChanged>>", _theme_binding_id)
        except tk.TclError:
            pass
        _theme_binding_id = None
    for editor, job in list(_jobs.items()):
        try:
            editor.after_cancel(job)
            editor.tag_remove(_LINE_TAG, "1.0", "end")
            editor.tag_remove(_ERROR_TAG, "1.0", "end")
        except tk.TclError:
            pass
    _jobs.clear()
    _last_errors.clear()
    api.log("plugin «findwrongs» descargado")
