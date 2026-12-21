# -*- coding: utf-8 -*-
"""Resalta posibles definiciones y variables sin uso en el árbol del proyecto."""

import ast
import os


_api = None
_binding_id = None
_theme_binding_id = None
_tree_binding_id = None
_findings_by_item = {}
_group_item = None
_TAG = "codigo-muerto"
_GROUP_TAG = "codigo-muerto-grupo"
_ENTRYPOINTS = {"main", "run", "cli", "setup", "teardown"}


class _UsageVisitor(ast.NodeVisitor):
    """Recopila nombres definidos por ámbito y referencias de lectura."""

    def __init__(self):
        self.scopes = [{"name": "", "bindings": {}, "used": set(),
                        "reads": set(), "attributes": set()}]
        self.all_scopes = list(self.scopes)
        self.imported_names = {}

    @property
    def scope(self):
        return self.scopes[-1]

    def _bind(self, name, lineno, kind, description, end_lineno=None):
        if not name or name == "_" or (name.startswith("__") and name.endswith("__")):
            return
        self.scope["bindings"].setdefault(name, {
            "line": lineno, "end_line": end_lineno or lineno,
            "kind": kind, "description": description,
        })

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self._bind(node.id, node.lineno, "variable", node.id)
        elif isinstance(node.ctx, ast.Load):
            self.scope["reads"].add(node.id)
            for scope in self.scopes:
                scope["used"].add(node.id)

    def visit_Attribute(self, node):
        if isinstance(node.ctx, ast.Load):
            self.scope["attributes"].add(node.attr)
            for scope in self.scopes:
                scope["used"].add(node.attr)
        self.generic_visit(node)

    def visit_Import(self, node):
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            library = alias.name.split(".")[0]
            self._bind(name, node.lineno, "librería", library)

    def visit_ImportFrom(self, node):
        if node.module == "__future__":
            return
        for alias in node.names:
            if alias.name == "*":
                continue
            name = alias.asname or alias.name
            module = "." * node.level + (node.module or "")
            kind = "importación" if node.level else "librería"
            description = (f"{module}.{alias.name}" if node.level
                           else (node.module or alias.name).split(".")[0])
            self._bind(name, node.lineno, kind, description)
            self.imported_names[name] = alias.name

    def visit_FunctionDef(self, node):
        self._visit_function(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def _visit_function(self, node):
        prefix = self.scope["name"]
        qualified = f"{prefix}.{node.name}" if prefix else node.name
        self._bind(node.name, node.lineno, "función", qualified,
                   getattr(node, "end_lineno", node.lineno))
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in list(node.args.defaults) + [d for d in node.args.kw_defaults if d]:
            self.visit(default)
        arguments = (list(getattr(node.args, "posonlyargs", [])) + node.args.args
                     + node.args.kwonlyargs
                     + [arg for arg in (node.args.vararg, node.args.kwarg) if arg])
        for arg in arguments:
            if arg.annotation:
                self.visit(arg.annotation)
        if node.returns:
            self.visit(node.returns)
        self.scopes.append({"name": qualified, "bindings": {}, "used": set(),
                            "reads": set(), "attributes": set()})
        self.all_scopes.append(self.scope)
        for arg in arguments:
            self._bind(arg.arg, getattr(arg, "lineno", node.lineno),
                       "parámetro", arg.arg)
        for statement in node.body:
            self.visit(statement)
        self.scopes.pop()

    def visit_ClassDef(self, node):
        prefix = self.scope["name"]
        qualified = f"{prefix}.{node.name}" if prefix else node.name
        self._bind(node.name, node.lineno, "clase", qualified,
                   getattr(node, "end_lineno", node.lineno))
        for expression in node.decorator_list + node.bases + [k.value for k in node.keywords]:
            self.visit(expression)
        self.scopes.append({"name": qualified, "bindings": {}, "used": set(),
                            "reads": set(), "attributes": set()})
        self.all_scopes.append(self.scope)
        for statement in node.body:
            self.visit(statement)
        self.scopes.pop()

    def visit_Lambda(self, node):
        self.scopes.append({"name": self.scope["name"], "bindings": {},
                            "used": set(), "reads": set(), "attributes": set()})
        self.all_scopes.append(self.scope)
        self.visit(node.body)
        self.scopes.pop()

    def findings(self, relpath, project_used_names):
        results = []
        for scope in self.all_scopes:
            library_bindings = {}
            for name, binding in scope["bindings"].items():
                if binding["kind"] == "librería":
                    library_bindings.setdefault(binding["description"], []).append(name)
            reported_libraries = set()
            for name, binding in scope["bindings"].items():
                if binding["kind"] == "parámetro":
                    continue
                if binding["kind"] == "librería":
                    library = binding["description"]
                    if library in reported_libraries:
                        continue
                    reported_libraries.add(library)
                    if any(imported_name in scope["used"]
                           for imported_name in library_bindings[library]):
                        continue
                    results.append({"path": relpath, **binding})
                    continue
                is_project_symbol = (
                    binding["kind"] in {"función", "clase"}
                    or (scope["name"] == ""
                        and binding["kind"] not in {"importación", "librería"}))
                used = project_used_names if is_project_symbol else scope["used"]
                if name in used:
                    continue
                if (binding["kind"] == "función"
                        and (name in _ENTRYPOINTS or name.startswith("test_"))):
                    continue
                if scope["name"] == "" and name.startswith("test_"):
                    continue
                results.append({"path": relpath, **binding})
        return results


def _analyze_project():
    root = _api.get_project_path()
    if not root or not os.path.isdir(root):
        return []
    findings = []
    parsed_files = []
    project_used_names = set()
    from core import analyzer

    for path in analyzer.iter_project_files(root):
        if not path.lower().endswith(analyzer.PY_SUFFIXES):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as source:
                tree = ast.parse(source.read(), filename=path)
        except (OSError, SyntaxError):
            continue
        visitor = _UsageVisitor()
        visitor.visit(tree)
        used_names = set()
        referenced_names = set()
        imported_aliases = set(visitor.imported_names)
        for scope in visitor.all_scopes:
            referenced_names.update(scope["reads"])
            if scope["name"] == "":
                scope_references = scope["reads"]
            else:
                scope_references = scope["reads"] - set(scope["bindings"])
            used_names.update(scope_references - imported_aliases)
            used_names.update(scope["attributes"])
        project_used_names.update(used_names)
        for alias, original in visitor.imported_names.items():
            if (alias in referenced_names
                    or os.path.basename(path) == "__init__.py"):
                project_used_names.add(original)
        parsed_files.append((path, visitor))

    for path, visitor in parsed_files:
        relpath = os.path.relpath(path, root)
        file_findings = visitor.findings(relpath, project_used_names)
        if os.path.basename(path) == "__init__.py":
            file_findings = [item for item in file_findings
                             if item["kind"] not in {"importación", "librería"}]
        findings.extend(file_findings)
    return findings


def _clear_panel(tree):
    global _group_item
    if _group_item and tree.exists(_group_item):
        tree.delete(_group_item)
    _group_item = None
    _findings_by_item.clear()
    for item in tree.get_children(""):
        _clear_item_tags(tree, item)


def _clear_item_tags(tree, item):
    tags = tuple(tag for tag in tree.item(item, "tags")
                 if tag not in {_TAG, _GROUP_TAG})
    tree.item(item, tags=tags)
    for child in tree.get_children(item):
        _clear_item_tags(tree, child)


def _refresh_panel(event=None):
    global _group_item
    panel = getattr(_api._app, "analysis_panel", None)
    if panel is None:
        return
    tree = panel.tree
    _clear_panel(tree)
    findings = _analyze_project()
    if not findings:
        return

    _configure_tags(tree)
    _group_item = tree.insert(
        "", "end", text=f"⚠ Posible código sin uso ({len(findings)})",
        tags=(_GROUP_TAG,))
    for finding in sorted(findings, key=lambda item: (item["path"], item["line"])):
        entry = tree.insert(
            _group_item, "end",
            text=f"{finding['path']}:{finding['line']}  ·  "
                 f"{finding['kind']}: {finding['description']}",
            tags=(_TAG,))
        _findings_by_item[entry] = finding
        _highlight_definition(tree, panel, finding)
    tree.item(_group_item, open=True)


def _configure_tags(tree):
    palette = _api._app._palette()
    dark = palette["mode"] == "noche"
    tree.tag_configure(_TAG,
                       foreground="#ffe08a" if dark else "#754d00",
                       background="#493b1e" if dark else "#fff0bd")
    tree.tag_configure(_GROUP_TAG,
                       foreground="#ffd166" if dark else "#805600",
                       background="#3a3322" if dark else "#fff5d6")


def _theme_changed(event=None):
    panel = getattr(_api._app, "analysis_panel", None)
    if panel is not None:
        _configure_tags(panel.tree)


def _highlight_definition(tree, panel, finding):
    for item, node in panel._nodes.items():
        if finding["kind"] == "clase":
            if (node[0] == "class" and node[1] == finding["path"]
                    and node[2] == finding["description"].split(".")[-1]):
                tree.item(item, tags=tuple(tree.item(item, "tags")) + (_TAG,))
        elif finding["kind"] == "función" and node[0] == "function":
            fn = node[1]
            if fn.filename == finding["path"] and fn.lineno == finding["line"]:
                tags = tuple(tree.item(item, "tags"))
                if _TAG not in tags:
                    tree.item(item, tags=tags + (_TAG,))
        elif node[0] == "file" and node[1] == finding["path"]:
            tags = tuple(tree.item(item, "tags"))
            if _TAG not in tags:
                tree.item(item, tags=tags + (_TAG,))


def _selection_changed(event):
    tree = event.widget
    selected = tree.focus()
    finding = _findings_by_item.get(selected)
    panel = _api._app.analysis_panel
    if finding:
        panel._set_detail(
            finding["description"], "POSIBLE ELEMENTO SIN USO",
            f"{finding['kind']}: {finding['description']}",
            [("Archivo", finding["path"]), ("Línea", str(finding["line"]))],
            [("Análisis", _unused_explanation())])
        path = os.path.join(_api.get_project_path(), finding["path"])
        _api._app.editor.jump_to(path, finding["line"], finding["end_line"])
        return

    node = panel._nodes.get(selected)
    if not node:
        return
    kind, *data = node
    if kind == "function":
        fn = data[0]
        finding = next((item for item in _findings_by_item.values()
                        if item["kind"] == "función"
                        and item["path"] == fn.filename
                        and item["line"] == fn.lineno), None)
    elif kind == "class":
        relpath, class_name = data
        finding = next((item for item in _findings_by_item.values()
                        if item["kind"] == "clase"
                        and item["path"] == relpath
                        and item["description"].split(".")[-1] == class_name), None)
    else:
        finding = None
    if finding:
        detail = panel.detail
        if "POSIBLE CÓDIGO SIN USO" in detail.get("1.0", "end-1c"):
            return
        detail.configure(state="normal")
        detail.insert("end", "\nPOSIBLE CÓDIGO SIN USO\n", "detail-section")
        detail.insert("end", _unused_explanation() + "\n", "detail-body")
        detail.configure(state="disabled")


def _unused_explanation():
    return ("No se encontraron referencias a este elemento dentro del código "
            "analizado. Puede seguir utilizándose de forma dinámica o desde "
            "otro proyecto; confirma el resultado antes de eliminarlo.")


def _show_findings():
    _refresh_panel()
    count = len(_findings_by_item)
    _api.status(f"Análisis de código sin uso: {count} posible(s) hallazgo(s)")


def init(api):
    global _api, _binding_id, _theme_binding_id, _tree_binding_id
    _api = api
    app = api._app
    _binding_id = app.root.bind(
        "<<TurboPyProjectAnalysisRebuilt>>", _refresh_panel, add="+")
    _theme_binding_id = app.root.bind(
        "<<TurboPyThemeChanged>>", _theme_changed, add="+")
    _tree_binding_id = app.analysis_panel.tree.bind(
        "<<TreeviewSelect>>", _selection_changed, add="+")
    api.register_menu_item("Detectar código sin uso", _show_findings)
    if app.project_path:
        _refresh_panel()
    api.log("plugin «codigo_muerto» cargado")


def shutdown(api):
    app = api._app
    if _binding_id:
        app.root.unbind("<<TurboPyProjectAnalysisRebuilt>>", _binding_id)
    if _theme_binding_id:
        app.root.unbind("<<TurboPyThemeChanged>>", _theme_binding_id)
    if _tree_binding_id:
        app.analysis_panel.tree.unbind(
            "<<TreeviewSelect>>", _tree_binding_id)
    if hasattr(app, "analysis_panel"):
        _clear_panel(app.analysis_panel.tree)
