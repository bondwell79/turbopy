# -*- coding: utf-8 -*-
"""Marca errores sintácticos y referencias globales sin definir."""

import ast
import builtins
import os
import symtable
import tkinter as tk


_api = None
_binding_id = None
_document_binding_id = None
_theme_binding_id = None
_project_binding_id = None
_jobs = {}
_last_errors = {}
_tree_error_lines = {}

_LINE_TAG = "findwrongs-error-line"
_ERROR_TAG = "findwrongs-error"
_TREE_ERROR_TAG = "findwrongs-tree-error"
_DEBOUNCE_MS = 300
_BUILTIN_NAMES = set(dir(builtins)) | {
    "__builtins__", "__cached__", "__file__", "__loader__", "__name__",
    "__package__", "__path__", "__spec__",
}


class _UndefinedNameVisitor(ast.NodeVisitor):
    """Busca referencias globales que no se importan ni se definen."""

    def __init__(self, tree, source):
        self.module_scope = symtable.symtable(source, "<editor>", "exec")
        self.scope = self.module_scope
        self._children = {id(self.module_scope): {}}
        self.undefined = []
        self._index_scopes(self.module_scope)
        self.visit(tree)

    def _index_scopes(self, scope):
        children = {}
        for child in scope.get_children():
            key = (child.get_name(), child.get_lineno())
            children.setdefault(key, []).append(child)
            self._index_scopes(child)
        self._children[id(scope)] = children

    def _child_scope(self, node, name):
        candidates = self._children[id(self.scope)].get(
            (name, node.lineno), [])
        return candidates.pop(0) if candidates else self.scope

    def _visit_in_scope(self, node, name, body):
        previous = self.scope
        self.scope = self._child_scope(node, name)
        body()
        self.scope = previous

    def visit_Name(self, node):
        if not isinstance(node.ctx, ast.Load):
            return
        try:
            symbol = self.scope.lookup(node.id)
        except KeyError:
            return
        if not symbol.is_global() or symbol.is_assigned():
            return
        try:
            module_symbol = self.module_scope.lookup(node.id)
        except KeyError:
            module_symbol = None
        if ((module_symbol is None or not (
                module_symbol.is_assigned() or module_symbol.is_imported()))
                and node.id not in _BUILTIN_NAMES):
            self.undefined.append(node)

    def visit_FunctionDef(self, node):
        self._visit_function(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def _visit_function(self, node):
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in list(node.args.defaults) + [
                value for value in node.args.kw_defaults if value]:
            self.visit(default)
        for argument in (list(getattr(node.args, "posonlyargs", []))
                         + node.args.args + node.args.kwonlyargs):
            if argument.annotation:
                self.visit(argument.annotation)
        if node.args.vararg and node.args.vararg.annotation:
            self.visit(node.args.vararg.annotation)
        if node.args.kwarg and node.args.kwarg.annotation:
            self.visit(node.args.kwarg.annotation)
        if node.returns:
            self.visit(node.returns)
        self._visit_in_scope(
            node, node.name,
            lambda: [self.visit(statement) for statement in node.body])

    def visit_ClassDef(self, node):
        for expression in node.decorator_list + node.bases:
            self.visit(expression)
        for keyword in node.keywords:
            self.visit(keyword.value)
        self._visit_in_scope(
            node, node.name,
            lambda: [self.visit(statement) for statement in node.body])

    def visit_Lambda(self, node):
        self._visit_in_scope(
            node, "lambda", lambda: self.visit(node.body))

    def _visit_comprehension(self, node, result_nodes):
        generators = node.generators
        if not generators:
            return
        self.visit(generators[0].iter)

        def visit_inner():
            for index, generator in enumerate(generators):
                if index:
                    self.visit(generator.iter)
                self.visit(generator.target)
                for condition in generator.ifs:
                    self.visit(condition)
            for result in result_nodes:
                self.visit(result)

        self._visit_in_scope(node, node.__class__.__name__.lower(), visit_inner)

    def visit_ListComp(self, node):
        self._visit_comprehension(node, [node.elt])

    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_DictComp(self, node):
        self._visit_comprehension(node, [node.key, node.value])


def _undefined_names(source):
    tree = ast.parse(source, filename="<editor>")
    return _UndefinedNameVisitor(tree, source).undefined


def _editor_column(source, line, byte_column):
    line_text = source.split("\n")[line - 1]
    return len(line_text.encode("utf-8")[:byte_column].decode("utf-8", "ignore"))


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
    _refresh_tree_errors()


def _editor_path(editor):
    for path, page in _api._app.editor.pages.items():
        if page is editor:
            return os.path.normcase(os.path.abspath(path))
    return None


def _set_tree_errors(editor, lines):
    path = _editor_path(editor)
    if path is None:
        return
    if lines:
        _tree_error_lines[path] = set(lines)
    else:
        _tree_error_lines.pop(path, None)
    _refresh_tree_errors()


def _tree_node_has_error(panel, node, lines):
    kind, *data = node
    if kind == "file":
        return bool(lines)
    if kind == "function":
        target = data[0]
        start, end = target.lineno, target.end_lineno
    elif kind == "class":
        relpath, class_name = data
        file_analysis = panel._find_file(relpath)
        target = next((item for item in file_analysis.classes
                       if item.name == class_name), None) if file_analysis else None
        if target is None:
            return False
        start, end = target.lineno, target.end_lineno
    elif kind == "block":
        relpath, start = data
        file_analysis = panel._find_file(relpath)
        target = next((item for item in file_analysis.blocks
                       if item.lineno == start), None) if file_analysis else None
        end = target.end_lineno if target else start
    else:
        return False
    return any(start <= line <= end for line in lines)


def _refresh_tree_errors(event=None):
    panel = getattr(_api._app, "analysis_panel", None)
    if panel is None:
        return
    tree = panel.tree
    dark = _api._app.color_mode == "noche"
    tree.tag_configure(
        _TREE_ERROR_TAG, foreground="#ff6b6b" if dark else "#b42318")
    root = _api.get_project_path()
    for item, node in panel._nodes.items():
        tags = tuple(tag for tag in tree.item(item, "tags")
                     if tag != _TREE_ERROR_TAG)
        if root and node[0] in {"file", "class", "function", "block"}:
            relpath = node[1] if node[0] != "function" else node[1].filename
            path = os.path.normcase(os.path.abspath(os.path.join(root, relpath)))
            lines = _tree_error_lines.get(path, set())
            if lines and _tree_node_has_error(panel, node, lines):
                tags += (_TREE_ERROR_TAG,)
        tree.item(item, tags=tags)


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


def _document_changed(event):
    editor = event.widget
    if getattr(editor, "app", None) is not _api._app:
        return
    try:
        pending = _jobs.pop(editor, None)
        if pending is not None:
            editor.after_cancel(pending)
        _jobs[editor] = editor.after_idle(lambda target=editor: _check(target))
    except tk.TclError:
        _jobs.pop(editor, None)


def _check(editor):
    _jobs.pop(editor, None)
    try:
        if not editor.winfo_exists():
            return
        if not editor.is_python_file():
            editor.tag_remove(_LINE_TAG, "1.0", "end")
            editor.tag_remove(_ERROR_TAG, "1.0", "end")
            _last_errors.pop(editor, None)
            _set_tree_errors(editor, set())
            return
        source = editor.get("1.0", "end-1c")
        editor.tag_remove(_LINE_TAG, "1.0", "end")
        editor.tag_remove(_ERROR_TAG, "1.0", "end")
        compile(source, "<editor>", "exec")
        errors = _undefined_names(source)
        for node in errors:
            line = node.lineno
            start = _editor_column(source, line, node.col_offset)
            end = _editor_column(
                source, line,
                getattr(node, "end_col_offset", node.col_offset + 1))
            end = max(start + 1, end)
            editor.tag_add(_LINE_TAG, f"{line}.0", f"{line}.end")
            editor.tag_add(_ERROR_TAG, f"{line}.{start}", f"{line}.{end}")
        _set_tree_errors(editor, {node.lineno for node in errors})
        if errors:
            node = errors[0]
            message = (node.lineno, node.id)
            if _last_errors.get(editor) != message:
                _api.status(
                    f"Nombre no definido «{node.id}», línea {node.lineno}: "
                    "¿falta importar una librería necesaria?")
            _last_errors[editor] = message
        elif _last_errors.pop(editor, None):
            _api.status("Sin errores de sintaxis ni nombres sin definir")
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
        _set_tree_errors(editor, {line})
        message = (line, exc.msg)
        if _last_errors.get(editor) != message:
            _api.status(f"Error de sintaxis, línea {line}: {exc.msg}")
        _last_errors[editor] = message
    except (ValueError, OverflowError) as exc:
        _api.status(f"No se pudo comprobar la sintaxis: {exc}")
    except tk.TclError:
        return


def init(api):
    global _api, _binding_id, _document_binding_id
    global _theme_binding_id, _project_binding_id
    _api = api
    root = api._app.root
    _binding_id = root.bind_all("<<Modified>>", _modified, add="+")
    _document_binding_id = root.bind_all(
        "<<TurboPyEditorDocumentChanged>>", _document_changed, add="+")
    _theme_binding_id = root.bind_all(
        "<<ThemeChanged>>", _theme_changed, add="+")
    _project_binding_id = root.bind(
        "<<TurboPyProjectAnalysisRebuilt>>", _refresh_tree_errors, add="+")
    for editor in api._app.editor.pages.values():
        _configure_editor(editor)
        _jobs[editor] = editor.after_idle(
            lambda target=editor: _check(target))
    api.log("plugin «findwrongs» cargado")


def shutdown(api):
    global _binding_id, _document_binding_id
    global _theme_binding_id, _project_binding_id
    root = api._app.root
    if _binding_id:
        try:
            root._unbind(("bind", "all", "<<Modified>>"), _binding_id)
        except tk.TclError:
            pass
        _binding_id = None
    if _document_binding_id:
        try:
            root._unbind(("bind", "all", "<<TurboPyEditorDocumentChanged>>"),
                         _document_binding_id)
        except tk.TclError:
            pass
        _document_binding_id = None
    if _theme_binding_id:
        try:
            root._unbind(("bind", "all", "<<ThemeChanged>>"),
                         _theme_binding_id)
        except tk.TclError:
            pass
        _theme_binding_id = None
    if _project_binding_id:
        try:
            root.unbind("<<TurboPyProjectAnalysisRebuilt>>", _project_binding_id)
        except tk.TclError:
            pass
        _project_binding_id = None
    for editor, job in list(_jobs.items()):
        try:
            editor.after_cancel(job)
            editor.tag_remove(_LINE_TAG, "1.0", "end")
            editor.tag_remove(_ERROR_TAG, "1.0", "end")
        except tk.TclError:
            pass
    _jobs.clear()
    _last_errors.clear()
    _tree_error_lines.clear()
    _refresh_tree_errors()
    api.log("plugin «findwrongs» descargado")
