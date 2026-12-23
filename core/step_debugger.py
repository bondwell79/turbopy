"""Simulación segura y aproximada del flujo de un proyecto Python."""
from __future__ import annotations

import ast
import copy
import operator
import os
from dataclasses import dataclass


class _Unknown:
    def __init__(self, expression=None):
        self.expression = expression

    def __repr__(self):
        return self.expression or "<desconocido>"

    def __deepcopy__(self, _memo):
        return self


UNKNOWN = _Unknown()


def _is_unknown(value):
    return isinstance(value, _Unknown)


@dataclass
class Step:
    path: str
    line: int
    source: str
    values: dict
    note: str = ""


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class ProjectSimulator:
    """Interpreta expresiones simples y control de flujo sin ejecutar Python."""

    MAX_STEPS = 3000
    MAX_ITERATIONS = 30

    _binary = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod, ast.Pow: operator.pow,
    }
    _compare = {
        ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
        ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
        ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
        ast.Is: operator.is_, ast.IsNot: operator.is_not,
    }
    _builtins = {
        "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
        "float": float, "int": int, "len": len, "list": list, "max": max,
        "min": min, "range": range, "round": round, "set": set,
        "sorted": sorted, "str": str, "sum": sum, "tuple": tuple,
        "zip": zip,
    }
    _safe_methods = {
        list: {"append", "extend", "insert", "pop", "remove", "clear", "copy"},
        dict: {"get", "keys", "values", "items", "copy", "pop"},
        set: {"add", "discard", "remove", "copy"},
        str: {"capitalize", "casefold", "endswith", "find", "format",
              "join", "lower", "replace", "split", "startswith", "strip",
              "title", "upper"},
    }

    def __init__(self, project_root: str, entrypoint: str,
                 source_overrides: dict | None = None):
        self.root = os.path.abspath(project_root)
        self.entrypoint = os.path.abspath(entrypoint)
        self.modules = {}
        self.sources = {}
        self.functions = {}
        self.classes = {}
        self.node_paths = {}
        self.module_names = {}
        self.source_overrides = {
            os.path.abspath(path): source
            for path, source in (source_overrides or {}).items()
        }
        self.steps = []
        self.globals = {"__name__": "__main__"}
        self._load_project()

    def _load_project(self):
        for directory, names, filenames in os.walk(self.root):
            names[:] = sorted(name for name in names if name not in {
                ".git", ".venv", "venv", "__pycache__", "node_modules",
                "build", "dist", "python", "librerias",
            })
            for filename in sorted(filenames):
                if not filename.endswith((".py", ".pyw", ".pyi")):
                    continue
                path = os.path.abspath(os.path.join(directory, filename))
                try:
                    source = self.source_overrides.get(path)
                    if source is None:
                        with open(path, "r", encoding="utf-8-sig") as source_file:
                            source = source_file.read()
                    tree = ast.parse(source, filename=path)
                except (OSError, SyntaxError, UnicodeError):
                    continue
                self.sources[path] = source.splitlines()
                self.modules[path] = tree
                relative = os.path.relpath(path, self.root)[:-3].replace(os.sep, ".")
                if relative.endswith(".__init__"):
                    relative = relative[:-9]
                self.module_names[relative] = path
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self.functions.setdefault(node.name, []).append((path, node))
                        self.node_paths[id(node)] = path
                    elif isinstance(node, ast.ClassDef):
                        self.classes.setdefault(node.name, []).append((path, node))
                        self.node_paths[id(node)] = path

    def run(self):
        tree = self.modules.get(self.entrypoint)
        if tree is None:
            raise ValueError("El fichero de entrada no se puede analizar.")
        try:
            self._exec_block(tree.body, self.entrypoint, self.globals, self.globals)
        except _Return:
            pass
        if not self.steps:
            self.steps.append(Step(self.entrypoint, 1, "", {},
                                   "No se encontraron instrucciones ejecutables."))
        return self.steps

    def _snapshot(self, globals_, local):
        values = dict(globals_)
        values.update(local)
        values = {name: value for name, value in values.items()
                  if not name.startswith("__") and not isinstance(value, ast.AST)}
        try:
            return copy.deepcopy(values)
        except Exception:
            return {name: repr(value) for name, value in values.items()}

    def _record(self, node, path, globals_, local, note=""):
        if len(self.steps) >= self.MAX_STEPS:
            return
        lines = self.sources.get(path, [])
        line = getattr(node, "lineno", 1)
        source = lines[line - 1].strip() if 0 < line <= len(lines) else ""
        self.steps.append(Step(path, line, source,
                               self._snapshot(globals_, local), note))

    def _exec_block(self, statements, path, globals_, local):
        for node in statements:
            if len(self.steps) >= self.MAX_STEPS:
                self._record(node, path, globals_, local,
                             "Simulacion detenida por alcanzar el limite de pasos.")
                raise _Return(UNKNOWN)
            self._exec_stmt(node, path, globals_, local)

    def _exec_stmt(self, node, path, globals_, local):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local[node.name] = node
            self._record(node, path, globals_, local, "Funcion disponible para llamadas.")
        elif isinstance(node, ast.ClassDef):
            local[node.name] = node
            self._record(node, path, globals_, local, "Clase disponible para instanciar.")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported = alias.name if alias.asname else alias.name.split(".")[0]
                    imported_path = self._module_path(imported, path)
                    local[alias.asname or imported.split(".")[0]] = (
                        {"__module_path__": imported_path} if imported_path else
                        f"<modulo {imported}>")
            else:
                imported_path = self._module_path(node.module or "", path, node.level)
                imported_tree = self.modules.get(imported_path)
                definitions = {item.name: item for item in imported_tree.body
                               if isinstance(item, (ast.FunctionDef,
                                                    ast.AsyncFunctionDef,
                                                    ast.ClassDef))} if imported_tree else {}
                for alias in node.names:
                    local[alias.asname or alias.name] = definitions.get(
                        alias.name, UNKNOWN)
            self._record(node, path, globals_, local,
                         "Importación representada; no se carga ningún módulo.")
        elif isinstance(node, ast.Assign):
            value = self._eval(node.value, path, globals_, local)
            if _is_unknown(value):
                expression = ast.get_source_segment(
                    "\n".join(self.sources.get(path, [])), node.value)
                if expression:
                    value = _Unknown(expression)
            for target in node.targets:
                self._assign(target, value, path, globals_, local)
            note = ("Resultado desconocido; no se ejecutan llamadas externas."
                    if _is_unknown(value) else "")
            self._record(node, path, globals_, local, note)
        elif isinstance(node, ast.AnnAssign):
            value = self._eval(node.value, path, globals_, local) if node.value else UNKNOWN
            if node.value and _is_unknown(value):
                expression = ast.get_source_segment(
                    "\n".join(self.sources.get(path, [])), node.value)
                if expression:
                    value = _Unknown(expression)
            self._assign(node.target, value, path, globals_, local)
            note = ("Resultado desconocido; no se ejecutan llamadas externas."
                    if _is_unknown(value) else "")
            self._record(node, path, globals_, local, note)
        elif isinstance(node, ast.AugAssign):
            old = self._eval(node.target, path, globals_, local)
            right = self._eval(node.value, path, globals_, local)
            function = self._binary.get(type(node.op))
            try:
                value = function(old, right) if function else UNKNOWN
            except Exception:
                value = UNKNOWN
            self._assign(node.target, value, path, globals_, local)
            self._record(node, path, globals_, local)
        elif isinstance(node, ast.Expr):
            value = self._eval(node.value, path, globals_, local)
            note = "" if not _is_unknown(value) else "Resultado no evaluable sin ejecutar codigo externo."
            self._record(node, path, globals_, local, note)
        elif isinstance(node, ast.If):
            condition = self._eval(node.test, path, globals_, local)
            uncertain = _is_unknown(condition)
            branch = node.body if uncertain or bool(condition) else node.orelse
            result = "desconocida; se explora la rama verdadera" if uncertain else str(bool(condition))
            self._record(node, path, globals_, local,
                         f"Condicion {result}." if uncertain else f"Condicion: {result}.")
            self._exec_block(branch, path, globals_, local)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            iterable = self._eval(node.iter, path, globals_, local)
            if _is_unknown(iterable):
                self._record(node, path, globals_, local,
                             "Iteración desconocida; no se inventan elementos.")
            else:
                try:
                    iterator = iter(iterable)
                    iterated = False
                    for index, value in enumerate(iterator):
                        if index >= self.MAX_ITERATIONS:
                            self._record(node, path, globals_, local,
                                         "Bucle truncado al limite de iteraciones.")
                            break
                        self._assign(node.target, value, path, globals_, local)
                        iterated = True
                        self._record(node, path, globals_, local,
                                         f"Iteración {index + 1}.")
                        try:
                            self._exec_block(node.body, path, globals_, local)
                        except _Continue:
                            continue
                        except _Break:
                            break
                    else:
                        self._exec_block(node.orelse, path, globals_, local)
                        if not iterated:
                            self._record(node, path, globals_, local, "El bucle no tiene elementos.")
                except TypeError:
                    self._record(node, path, globals_, local,
                                 "El objeto no se puede recorrer en la simulacion.")
        elif isinstance(node, ast.While):
            iterations = 0
            while iterations < self.MAX_ITERATIONS:
                condition = self._eval(node.test, path, globals_, local)
                if _is_unknown(condition):
                    self._record(node, path, globals_, local,
                                 "Condición desconocida; se explora una iteración orientativa.")
                    condition = iterations == 0
                else:
                    self._record(node, path, globals_, local,
                                 f"Condición del bucle: {bool(condition)}.")
                if not condition:
                    self._exec_block(node.orelse, path, globals_, local)
                    break
                try:
                    self._exec_block(node.body, path, globals_, local)
                except _Continue:
                    pass
                except _Break:
                    break
                iterations += 1
            if iterations >= self.MAX_ITERATIONS:
                self._record(node, path, globals_, local,
                             "Bucle truncado al limite de iteraciones.")
        elif isinstance(node, ast.Return):
            value = self._eval(node.value, path, globals_, local) if node.value else None
            self._record(node, path, globals_, local, f"Retorno: {value!r}.")
            raise _Return(value)
        elif isinstance(node, ast.Break):
            self._record(node, path, globals_, local)
            raise _Break()
        elif isinstance(node, ast.Continue):
            self._record(node, path, globals_, local)
            raise _Continue()
        elif isinstance(node, ast.Pass):
            self._record(node, path, globals_, local)
        else:
            self._record(node, path, globals_, local,
                         f"Sentencia {type(node).__name__} no simulada.")

    def _assign(self, target, value, path, globals_, local):
        if isinstance(target, ast.Name):
            local[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            try:
                items = [] if _is_unknown(value) else list(value)
            except TypeError:
                items = []
            if len(items) == len(target.elts):
                for child, item in zip(target.elts, items):
                    self._assign(child, item, path, globals_, local)
            else:
                for child in target.elts:
                    self._assign(child, UNKNOWN, path, globals_, local)
        elif isinstance(target, ast.Attribute):
            owner = self._eval(target.value, path, globals_, local)
            if isinstance(owner, dict):
                owner[target.attr] = value
        elif isinstance(target, ast.Subscript):
            owner = self._eval(target.value, path, globals_, local)
            key = self._eval(target.slice, path, globals_, local)
            try:
                owner[key] = value
            except (TypeError, KeyError, IndexError):
                pass

    def _eval(self, node, path, globals_, local):
        if node is None:
            return None
        try:
            if isinstance(node, ast.Constant):
                return node.value
            if isinstance(node, ast.Name):
                return local.get(node.id, globals_.get(node.id, self._builtins.get(node.id, UNKNOWN)))
            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                values = [self._eval(item, path, globals_, local) for item in node.elts]
                if any(_is_unknown(value) for value in values):
                    return UNKNOWN
                return (values if isinstance(node, ast.List) else
                        tuple(values) if isinstance(node, ast.Tuple) else set(values))
            if isinstance(node, ast.Dict):
                keys = [self._eval(key, path, globals_, local) for key in node.keys]
                values = [self._eval(value, path, globals_, local) for value in node.values]
                if any(_is_unknown(value) for value in keys + values):
                    return UNKNOWN
                return dict(zip(keys, values))
            if isinstance(node, ast.BinOp):
                left, right = self._eval(node.left, path, globals_, local), self._eval(node.right, path, globals_, local)
                function = self._binary.get(type(node.op))
                return function(left, right) if function and not _is_unknown(left) and not _is_unknown(right) else UNKNOWN
            if isinstance(node, ast.UnaryOp):
                value = self._eval(node.operand, path, globals_, local)
                functions = {ast.UAdd: operator.pos, ast.USub: operator.neg,
                             ast.Not: operator.not_, ast.Invert: operator.invert}
                function = functions.get(type(node.op))
                return function(value) if function and not _is_unknown(value) else UNKNOWN
            if isinstance(node, ast.BoolOp):
                is_and = isinstance(node.op, ast.And)
                for expression in node.values:
                    value = self._eval(expression, path, globals_, local)
                    if _is_unknown(value):
                        return UNKNOWN
                    if is_and and not value:
                        return value
                    if not is_and and value:
                        return value
                return True if is_and else False
            if isinstance(node, ast.Compare):
                left = self._eval(node.left, path, globals_, local)
                for operation, comparator in zip(node.ops, node.comparators):
                    right = self._eval(comparator, path, globals_, local)
                    function = self._compare.get(type(operation))
                    if _is_unknown(left) or _is_unknown(right) or function is None:
                        return UNKNOWN
                    if not function(left, right):
                        return False
                    left = right
                return True
            if isinstance(node, ast.IfExp):
                condition = self._eval(node.test, path, globals_, local)
                return self._eval(node.body if _is_unknown(condition) or condition else node.orelse,
                                  path, globals_, local)
            if isinstance(node, ast.Subscript):
                owner = self._eval(node.value, path, globals_, local)
                key = self._eval(node.slice, path, globals_, local)
                return owner[key] if not _is_unknown(owner) and not _is_unknown(key) else UNKNOWN
            if isinstance(node, ast.Attribute):
                owner = self._eval(node.value, path, globals_, local)
                if isinstance(owner, dict):
                    return owner.get(node.attr, UNKNOWN)
                return UNKNOWN
            if isinstance(node, ast.Call):
                args = [self._eval(arg, path, globals_, local) for arg in node.args]
                kwargs = {item.arg: self._eval(item.value, path, globals_, local)
                          for item in node.keywords if item.arg}
                if any(_is_unknown(value) for value in args + list(kwargs.values())):
                    return UNKNOWN
                if isinstance(node.func, ast.Name):
                    name = node.func.id
                    target = local.get(name, globals_.get(name))
                    if isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        candidates = [(self.node_paths.get(id(target), path), target)]
                    else:
                        candidates = self.functions.get(name, [])
                    if candidates:
                        chosen = next((item for item in candidates if item[0] == path), candidates[0])
                        return self._call_function(chosen[0], chosen[1], args, kwargs, globals_)
                    class_node = local.get(name, globals_.get(name))
                    class_candidates = [
                        (self.node_paths.get(id(class_node), path), class_node)
                    ] if isinstance(class_node, ast.ClassDef) else self.classes.get(name, [])
                    if class_candidates:
                        class_path, class_node = next((item for item in class_candidates if item[0] == path), class_candidates[0])
                        instance = {"__class__": class_node.name}
                        initializer = next((item for item in class_node.body
                                            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                                            and item.name == "__init__"), None)
                        if initializer:
                            self._call_function(class_path, initializer, [instance] + args,
                                                kwargs, globals_)
                        return instance
                    function = self._builtins.get(name)
                    return function(*args, **kwargs) if function else UNKNOWN
                if isinstance(node.func, ast.Attribute):
                    owner = self._eval(node.func.value, path, globals_, local)
                    method = node.func.attr
                    if isinstance(owner, dict) and owner.get("__module_path__"):
                        module_tree = self.modules.get(owner["__module_path__"])
                        function = next((item for item in module_tree.body
                                         if isinstance(item, (ast.FunctionDef,
                                                              ast.AsyncFunctionDef))
                                         and item.name == method), None) if module_tree else None
                        if function:
                            return self._call_function(owner["__module_path__"],
                                                       function, args, kwargs,
                                                       globals_)
                    if isinstance(owner, dict) and method == "__str__":
                        return str(owner)
                    allowed = next((names for kind, names in self._safe_methods.items()
                                    if isinstance(owner, kind)), set())
                    if method in allowed:
                        return getattr(owner, method)(*args, **kwargs)
                    if isinstance(owner, dict) and owner.get("__class__"):
                        class_items = self.classes.get(owner["__class__"], [])
                        for class_path, class_node in class_items:
                            method_node = next((item for item in class_node.body
                                               if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                                               and item.name == method), None)
                            if method_node:
                                return self._call_function(class_path, method_node,
                                                           [owner] + args, kwargs, globals_)
                    return UNKNOWN
            if isinstance(node, ast.JoinedStr):
                parts = []
                for value in node.values:
                    if isinstance(value, ast.Constant):
                        parts.append(str(value.value))
                    elif isinstance(value, ast.FormattedValue):
                        result = self._eval(value.value, path, globals_, local)
                        if _is_unknown(result):
                            return UNKNOWN
                        parts.append(format(result, value.format_spec.value
                                            if isinstance(value.format_spec, ast.Constant) else ""))
                return "".join(parts)
            if isinstance(node, ast.Slice):
                return slice(self._eval(node.lower, path, globals_, local),
                             self._eval(node.upper, path, globals_, local),
                             self._eval(node.step, path, globals_, local))
        except Exception:
            return UNKNOWN
        return UNKNOWN

    def _call_function(self, path, function, args, kwargs, globals_):
        local = {}
        positional = list(function.args.posonlyargs) + list(function.args.args)
        for argument, value in zip(positional, args):
            local[argument.arg] = value
        default_start = len(positional) - len(function.args.defaults)
        for index, argument in enumerate(positional):
            if index >= len(args) and index >= default_start:
                local[argument.arg] = self._eval(
                    function.args.defaults[index - default_start], path,
                    globals_, globals_)
        local.update({name: value for name, value in kwargs.items()
                      if name in {argument.arg for argument in positional}})
        if function.args.vararg:
            local[function.args.vararg.arg] = tuple(args[len(positional):])
        if function.args.kwarg:
            local[function.args.kwarg.arg] = {}
        try:
            self._exec_block(function.body, path, globals_, local)
        except _Return as returned:
            return returned.value
        except (_Break, _Continue):
            return UNKNOWN
        return None

    def _module_path(self, module, current_path, level=0):
        if level:
            package = os.path.relpath(os.path.dirname(current_path), self.root)
            package = package.replace(os.sep, ".")
            if package == ".":
                package = ""
            parent_parts = package.split(".") if package else []
            if level > 1:
                parent_parts = parent_parts[:-(level - 1)]
            module = ".".join(part for part in parent_parts + [module] if part)
        return self.module_names.get(module)
