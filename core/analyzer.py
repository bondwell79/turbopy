# -*- coding: utf-8 -*-
"""
turbopy.core.analyzer
=====================

Analizador estático de código Python basado en el módulo `ast`.

Proporciona:
  * analyze_file(path)        -> FileAnalysis   (imports, clases, funciones, bloques)
  * analyze_project(root)     -> ProjectAnalysis (árbol de ficheros + librerías)
  * describe_function(fi)     -> texto en español que resume qué hace la función
  * tree_text(pa)             -> representación textual del árbol (para modo CLI)

No depende de ninguna librería gráfica, por lo que puede usarse de forma
independiente (CLI, plugins, pruebas).
"""
from __future__ import annotations

import ast
import os
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

# Extensiones que se consideran código fuente Python
PY_SUFFIXES = (".py", ".pyw", ".pyi")

# Directorios que nunca se indexan al recorrer un proyecto
IGNORED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".tox", ".nox", "node_modules", ".venv", "venv", "env", "site-packages",
    ".idea", ".vscode", "dist", "build", ".eggs", "python", "librerias",
}

try:
    _STDLIB_MODULES = set(sys.stdlib_module_names)
except AttributeError:  # Python < 3.10
    _STDLIB_MODULES = set()

# ---------------------------------------------------------------------------
# Modelos de datos
# ---------------------------------------------------------------------------


@dataclass
class CallSite:
    """Llamada detectada y contexto de control en el que aparece."""
    name: str
    lineno: int = 0
    context: List[str] = field(default_factory=list)


@dataclass
class FunctionInfo:
    """Información estática sobre una función, método o bloque."""
    name: str
    kind: str                    # "función" | "método" | "bloque"
    filename: str                # ruta relativa al proyecto
    lineno: int = 0
    end_lineno: int = 0
    args: List[str] = field(default_factory=list)
    parameter_types: Dict[str, str] = field(default_factory=dict)
    return_type: str = "desconocido"
    anomalies: List[str] = field(default_factory=list)
    docstring: str = ""
    returns: bool = False
    complexity: int = 0          # nº aproximado de decisiones/bucles
    statements: int = 0          # nº de sentencias del cuerpo
    calls: List[str] = field(default_factory=list)      # llamadas externas
    call_sites: List[CallSite] = field(default_factory=list)
    categories: List[str] = field(default_factory=list) # categorías detectadas
    parent: Optional[str] = None  # clase contenedora (para métodos)
    is_async: bool = False

    @property
    def qualified_name(self) -> str:
        if self.parent:
            return f"{self.parent}.{self.name}"
        return self.name

    @property
    def signature(self) -> str:
        prefix = "async def " if self.is_async else "def "
        if self.kind == "bloque":
            return f"if {self.name}:"
        if self.kind == "función" or self.kind == "método":
            return prefix + self.name + "(" + ", ".join(self.args) + ")"
        return self.name


@dataclass
class ClassInfo:
    name: str
    filename: str
    lineno: int = 0
    end_lineno: int = 0
    docstring: str = ""
    bases: List[str] = field(default_factory=list)


@dataclass
class FileAnalysis:
    path: str                    # ruta absoluta
    relpath: str                 # ruta relativa al proyecto
    imports: Set[str] = field(default_factory=set)
    classes: List[ClassInfo] = field(default_factory=list)
    functions: List[FunctionInfo] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def blocks(self) -> List[FunctionInfo]:
        return [f for f in self.functions if f.kind == "bloque"]

    @property
    def definitions(self) -> List[FunctionInfo]:
        return [f for f in self.functions if f.kind != "bloque"]


@dataclass
class ProjectAnalysis:
    root: str
    files: List[FileAnalysis] = field(default_factory=list)
    libraries: Dict[str, int] = field(default_factory=dict)   # módulo -> nº de usos
    library_files: Dict[str, List[str]] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)

    @property
    def total_functions(self) -> int:
        return sum(len(f.definitions) for f in self.files)

    @property
    def total_classes(self) -> int:
        return sum(len(f.classes) for f in self.files)


# ---------------------------------------------------------------------------
# Detección semántica sencilla
# ---------------------------------------------------------------------------

# Llamadas (o módulos) típicos que revelan la categoría de un bloque de código
_CATEGORY_HINTS = {
    "print": ("print", "entrada/salida por consola"),
    "input": ("input", "entrada de datos por teclado"),
    "open": ("open", "lectura/escritura de ficheros"),
    "requests": ("requests", "peticiones HTTP de red"),
    "urllib": ("urllib", "peticiones HTTP de red"),
    "http": ("http", "peticiones HTTP de red"),
    "socket": ("socket", "comunicación por sockets"),
    "sqlite3": ("sqlite3", "acceso a base de datos SQLite"),
    "subprocess": ("subprocess", "lanza procesos del sistema"),
    "os": ("os", "interacción con el sistema operativo"),
    "sys": ("sys", "interacción con el intérprete"),
    "threading": ("threading", "programación concurrente (hilos)"),
    "multiprocessing": ("multiprocessing", "programación concurrente (procesos)"),
    "asyncio": ("asyncio", "programación asíncrona"),
    "json": ("json", "serialización JSON"),
    "csv": ("csv", "manejo de ficheros CSV"),
    "re": ("re", "expresiones regulares"),
    "math": ("math", "cálculos matemáticos"),
    "numpy": ("numpy", "cálculo numérico"),
    "pandas": ("pandas", "análisis de datos"),
    "tkinter": ("tkinter", "interfaz gráfica"),
    "flask": ("flask", "servidor web"),
    "django": ("django", "aplicación web"),
    "logging": ("logging", "registro de eventos"),
}


def _call_root(node: ast.AST) -> str:
    """Devuelve el nombre raíz de una llamada: 'os.path.join' -> 'os'."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _call_root(node.value)
    if isinstance(node, ast.Call):
        return _call_root(node.func)
    return ""


def _dotted_name(node: ast.AST) -> str:
    """Convierte un nodo de nombre/atributo en su forma textual."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _arg_string(a: ast.arg) -> str:
    suffix = ""
    if a.annotation is not None:
        try:
            suffix = ": " + ast.unparse(a.annotation)
        except Exception:
            suffix = ""
    return a.arg + suffix


def _annotation_type_names(node: ast.AST) -> Set[str]:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            try:
                return _annotation_type_names(ast.parse(node.value, mode="eval").body)
            except SyntaxError:
                return set()
        return {"NoneType"} if node.value is None else set()
    if isinstance(node, ast.Name):
        name = {"None": "NoneType", "List": "list", "Dict": "dict",
                "Set": "set", "Tuple": "tuple"}.get(node.id, node.id)
        return {name}
    if isinstance(node, ast.Attribute):
        name = {"List": "list", "Dict": "dict", "Set": "set",
                "Tuple": "tuple"}.get(node.attr, node.attr)
        return {name}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _annotation_type_names(node.left) | _annotation_type_names(node.right)
    if isinstance(node, ast.Subscript):
        base = _annotation_type_names(node.value)
        if "Optional" in base:
            return _annotation_type_names(node.slice) | {"NoneType"}
        if "Union" in base:
            return _annotation_type_names(node.slice)
        return base
    if isinstance(node, (ast.Tuple, ast.List)):
        names: Set[str] = set()
        for item in node.elts:
            names.update(_annotation_type_names(item))
        return names
    return set()


def _infer_expr_type(node: Optional[ast.AST]) -> str:
    if node is None:
        return "desconocido"
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "NoneType"
        if isinstance(node.value, bool):
            return "bool"
        if isinstance(node.value, (int, float, complex, str, bytes)):
            return type(node.value).__name__
    if isinstance(node, (ast.List, ast.ListComp)):
        return "list"
    if isinstance(node, (ast.Tuple, ast.GeneratorExp)):
        return "tuple" if isinstance(node, ast.Tuple) else "generator"
    if isinstance(node, (ast.Set, ast.SetComp)):
        return "set"
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return "dict"
    if isinstance(node, (ast.JoinedStr, ast.FormattedValue)):
        return "str"
    if isinstance(node, (ast.Compare, ast.BoolOp)):
        return "bool"
    if isinstance(node, ast.UnaryOp):
        return "bool" if isinstance(node.op, ast.Not) else _infer_expr_type(node.operand)
    if isinstance(node, ast.IfExp):
        left, right = _infer_expr_type(node.body), _infer_expr_type(node.orelse)
        return left if left == right else " | ".join(dict.fromkeys((left, right)))
    if isinstance(node, ast.BinOp):
        left, right = _infer_expr_type(node.left), _infer_expr_type(node.right)
        numeric = {"int", "float", "complex"}
        if left in numeric and right in numeric:
            return max((left, right), key=("int", "float", "complex").index)
        if left == right:
            return left
    if isinstance(node, ast.Call):
        name = _dotted_name(node.func).split(".")[-1]
        if name in {"bool", "bytes", "complex", "dict", "float", "int",
                    "list", "set", "str", "tuple"}:
            return name
    if isinstance(node, ast.Await):
        return _infer_expr_type(node.value)
    return "desconocido"


def _function_scope_nodes(node: ast.AST):
    """Recorre el cuerpo sin entrar en funciones o clases anidadas."""
    stack = list(reversed(getattr(node, "body", [])))
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef,
                                ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(current))))


class _CallSiteVisitor(ast.NodeVisitor):
    """Recoge llamadas sin entrar en definiciones anidadas."""

    def __init__(self):
        self.context: List[str] = []
        self.call_sites: List[CallSite] = []

    def visit_FunctionDef(self, node):
        return

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_Call(self, node):
        name = _dotted_name(node.func)
        if name:
            self.call_sites.append(CallSite(
                name=name, lineno=getattr(node, "lineno", 0),
                context=list(self.context)))
        self.generic_visit(node)

    def _visit_in_context(self, nodes, label):
        self.context.append(label)
        for node in nodes:
            self.visit(node)
        self.context.pop()

    def visit_If(self, node):
        condition = ast.unparse(node.test)
        self._visit_in_context([node.test], f"condición: {condition}")
        self._visit_in_context(node.body, f"si {condition}")
        if node.orelse:
            self._visit_in_context(node.orelse, f"si no ({condition})")

    def visit_IfExp(self, node):
        condition = ast.unparse(node.test)
        self._visit_in_context([node.test], f"condición: {condition}")
        self._visit_in_context([node.body], f"si {condition}")
        self._visit_in_context([node.orelse], f"si no ({condition})")

    def visit_For(self, node):
        label = f"bucle: for {ast.unparse(node.target)} in {ast.unparse(node.iter)}"
        self._visit_in_context([node.iter], label)
        self._visit_in_context(node.body, label)
        if node.orelse:
            self._visit_in_context(node.orelse, "else del bucle")

    visit_AsyncFor = visit_For

    def visit_While(self, node):
        condition = ast.unparse(node.test)
        label = f"bucle: while {condition}"
        self._visit_in_context([node.test], label)
        self._visit_in_context(node.body, label)
        if node.orelse:
            self._visit_in_context(node.orelse, "else del bucle")


def _call_sites(node: ast.AST, include_root: bool = False) -> List[CallSite]:
    visitor = _CallSiteVisitor()
    body = [node] if include_root else getattr(node, "body", [])
    for statement in body:
        visitor.visit(statement)
    return visitor.call_sites


def _annotation_accepts(annotation: ast.AST, actual_type: str) -> bool:
    allowed = _annotation_type_names(annotation)
    if not allowed or "Any" in allowed or actual_type == "desconocido":
        return True
    actual_types = {part.strip() for part in actual_type.split("|")}
    return all(actual in allowed or (actual == "int" and "float" in allowed)
               for actual in actual_types)


def _populate_function_contract(node: ast.AST, info: FunctionInfo):
    arguments = node.args
    positional = list(getattr(arguments, "posonlyargs", [])) + list(arguments.args)
    positional_defaults = ([None] * (len(positional) - len(arguments.defaults))
                           + list(arguments.defaults))
    parameters = list(zip(positional, positional_defaults))
    parameters.extend((arg, None) for arg in (arguments.vararg, arguments.kwarg)
                      if arg is not None)
    parameters.extend(zip(arguments.kwonlyargs, arguments.kw_defaults))

    for arg, default in parameters:
        annotation = arg.annotation
        inferred_default = _infer_expr_type(default) if default is not None else "desconocido"
        info.parameter_types[arg.arg] = (
            ast.unparse(annotation) if annotation is not None else inferred_default)
        if (annotation is not None and default is not None
                and inferred_default != "desconocido"
                and not _annotation_accepts(annotation, inferred_default)):
            info.anomalies.append(
                f"Parámetro «{arg.arg}»: valor por defecto de tipo "
                f"{inferred_default}, incompatible con {ast.unparse(annotation)}.")

    returns = [sub for sub in _function_scope_nodes(node)
               if isinstance(sub, ast.Return)]
    returned_types = [(_infer_expr_type(ret.value) if ret.value is not None
                       else "NoneType") for ret in returns]
    inferred_return = " | ".join(dict.fromkeys(returned_types)) or "NoneType"
    info.return_type = (ast.unparse(node.returns) if node.returns is not None
                        else inferred_return)

    if node.returns is not None:
        expected = ast.unparse(node.returns)
        for ret, actual in zip(returns, returned_types):
            if not _annotation_accepts(node.returns, actual):
                info.anomalies.append(
                    f"Línea {ret.lineno}: devuelve {actual}, incompatible "
                    f"con la anotación {expected}.")


def _complexity(fn: ast.AST) -> int:
    """Heurística: decisiones + bucles + operadores booleanos + comprensiones."""
    n = 0
    for node in ast.walk(fn):
        if isinstance(node, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While,
                             ast.comprehension, ast.Try, ast.ExceptHandler,
                             ast.With, ast.AsyncWith)):
            n += 1
        elif isinstance(node, ast.BoolOp):
            n += max(0, len(node.values) - 1)
    return n


def _statement_count(fn: ast.AST) -> int:
    return sum(1 for node in ast.walk(fn) if isinstance(node, ast.stmt))


def _is_main_guard(fn: ast.AST) -> bool:
    """Detecta `if __name__ == "__main__":`."""
    if not isinstance(fn, ast.If):
        return False
    t = fn.test
    if isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq):
        left = t.left
        if (isinstance(left, ast.Name) and left.id == "__name__"
                and len(t.comparators) == 1
                and isinstance(t.comparators[0], ast.Constant)
                and t.comparators[0].value == "__main__"):
            return True
    return False


def describe_function(fi: FunctionInfo) -> str:
    """Genera en español una descripción breve de lo que hace una función."""
    partes: List[str] = []

    if fi.kind == "bloque":
        return ('Punto de entrada del módulo: se ejecuta este bloque cuando el '
                'fichero se lanza como script principal.')

    # Base de la descripción
    if fi.docstring:
        base = fi.docstring.strip().splitlines()[0].strip()
    elif fi.statements == 0 or fi.name == "...":
        base = "Declaración sin implementación (stub o interfaz)"
    elif "print" in fi.calls:
        base = "Muestra información por la consola"
    else:
        base = f"Bloque de código de {fi.statements} sentencia(s)"

    if fi.args:
        partes.append("recibe: " + ", ".join(fi.args))
    if fi.categories:
        partes.append("trabaja con " + ", ".join(sorted(set(fi.categories))))
    if fi.returns:
        partes.append("devuelve un valor")
    if fi.complexity > 2:
        partes.append(f"lógica con ~{fi.complexity} decisiones/bucles")

    desc = base
    if partes:
        desc += " — " + "; ".join(partes)
    if fi.calls:
        mostrados = [c for c in dict.fromkeys(fi.calls) if c not in ("print", "len", "range", "str", "int", "float", "list", "dict", "set", "sum", "min", "max", "sorted", "enumerate", "zip", "isinstance", "round", "abs")][:5]
        if mostrados:
            desc += " | llamadas: " + ", ".join(mostrados)
    return desc


def _build_function_info(node, filename: str, kind: str,
                         imports: Set[str],
                         parent: Optional[str] = None) -> FunctionInfo:
    fi = FunctionInfo(
        name=node.name,
        kind=kind,
        filename=filename,
        lineno=getattr(node, "lineno", 0),
        end_lineno=getattr(node, "end_lineno", node.lineno),
        parent=parent,
        is_async=isinstance(node, (ast.AsyncFunctionDef,)),
    )
    a = node.args
    fi.args = ([_arg_string(x) for x in getattr(a, "posonlyargs", [])]
               + [_arg_string(x) for x in a.args]
               + ([ "*" + a.vararg.arg ] if a.vararg else [])
               + [_arg_string(x) for x in a.kwonlyargs]
               + (["**" + a.kwarg.arg] if a.kwarg else []))

    doc = ast.get_docstring(node)
    if doc:
        fi.docstring = doc.strip()
    _populate_function_contract(node, fi)

    # Recorrer el cuerpo
    calls: List[str] = []
    cats: Set[str] = set()
    returns = False
    fi.call_sites = _call_sites(node)
    for sub in _function_scope_nodes(node):
        if isinstance(sub, ast.Call):
            root = _call_root(sub.func)
            dotted = _dotted_name(sub.func)
            if root:
                calls.append(dotted or root)
                # categorías por módulo importado
                if root in imports or root in ("os", "sys", "open", "print", "input"):
                    hint = _CATEGORY_HINTS.get(root)
                    if hint and hint[0] == root:
                        cats.add(hint[1])
                elif root in _CATEGORY_HINTS:
                    cats.add(_CATEGORY_HINTS[root][1])
        elif isinstance(sub, ast.Return) and sub.value is not None:
            returns = True
    # deduplicar conservando orden
    fi.calls = list(dict.fromkeys(calls))
    fi.categories = sorted(cats)
    fi.returns = returns
    fi.complexity = _complexity(node)
    fi.statements = _statement_count(node)
    return fi


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------


def analyze_file(path: str) -> FileAnalysis:
    """Analiza un único fichero Python."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        source = fh.read()
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return FileAnalysis(path=path, relpath=os.path.basename(path),
                            error=f"Sintaxis errónea: {exc}")

    relpath = os.path.basename(path)
    imports: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                imports.add(node.module.split(".")[0])

    fa = FileAnalysis(path=path, relpath=relpath, imports=imports)

    def walk_body(body, parent_class: Optional[str]):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fa.functions.append(_build_function_info(
                    node, relpath, "método" if parent_class else "función",
                    imports, parent_class))
            elif isinstance(node, ast.ClassDef):
                bases = []
                for b in node.bases:
                    try:
                        bases.append(ast.unparse(b))
                    except Exception:
                        bases.append("?")
                fa.classes.append(ClassInfo(
                    name=node.name, filename=relpath,
                    lineno=node.lineno,
                    end_lineno=getattr(node, "end_lineno", node.lineno),
                    docstring=(ast.get_docstring(node) or "").strip(),
                    bases=bases))
                walk_body(node.body, node.name)
            elif isinstance(node, ast.If) and _is_main_guard(node):
                fi = FunctionInfo(name='__name__ == "__main__"', kind="bloque",
                                  filename=relpath, lineno=node.lineno,
                                  end_lineno=getattr(node, "end_lineno",
                                                      node.lineno))
                fi.docstring = "Punto de entrada ejecutado al lanzar como script."
                fi.statements = _statement_count(node)
                fi.complexity = _complexity(node)
                fi.call_sites = _call_sites(node, include_root=True)
                fi.calls = list(dict.fromkeys(site.name for site in fi.call_sites))
                fa.functions.append(fi)
            elif isinstance(node, (ast.For, ast.While, ast.With, ast.AsyncFor,
                                   ast.Try, ast.If)):
                # bloques de código anidados sin nombre propio
                walk_body(getattr(node, "body", []), parent_class)
            elif isinstance(node, (ast.For, ast.While, ast.AsyncFor)):
                walk_body(getattr(node, "body", []), parent_class)

    walk_body(tree.body, None)
    return fa


def iter_project_files(root: str):
    """Recorre la carpeta del proyecto ignorando directorios irrelevantes."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for name in sorted(filenames):
            yield os.path.join(dirpath, name)


def analyze_project(root: str) -> ProjectAnalysis:
    """Analiza todos los ficheros Python de la carpeta `root`."""
    pa = ProjectAnalysis(root=os.path.abspath(root))
    for path in iter_project_files(root):
        if path.lower().endswith(PY_SUFFIXES):
            rel = os.path.relpath(path, pa.root)
            fa = analyze_file(path)
            fa.relpath = rel
            for cls in fa.classes:
                cls.filename = rel
            for fn in fa.functions:
                fn.filename = rel
            if fa.error:
                pa.errors.append(f"{rel}: {fa.error}")
            pa.files.append(fa)
            for imp in fa.imports:
                pa.libraries[imp] = pa.libraries.get(imp, 0) + 1
                pa.library_files.setdefault(imp, []).append(rel)
    return pa


def standard_library_usage(name: str) -> bool:
    return name in _STDLIB_MODULES


def project_modules(pa: ProjectAnalysis) -> Set[str]:
    """Devuelve los módulos de nivel superior que pertenecen al proyecto."""
    modules = set()
    for fa in pa.files:
        parts = fa.relpath.replace("\\", "/").split("/")
        if len(parts) == 1:
            name, suffix = os.path.splitext(parts[0])
            if suffix.lower() in PY_SUFFIXES and name != "__init__":
                modules.add(name)
        else:
            modules.add(parts[0])
    return modules


def external_libraries(pa: ProjectAnalysis) -> Set[str]:
    """Devuelve imports externos, excluyendo stdlib y módulos del proyecto."""
    local_modules = project_modules(pa)
    return {name for name in pa.libraries
            if not standard_library_usage(name) and name not in local_modules}


def tree_text(pa: ProjectAnalysis) -> str:
    """Representación textual del árbol (útil en modo CLI / informes)."""
    lines: List[str] = [f"Proyecto: {pa.root}"]
    lines.append(f"Ficheros Python: {len(pa.files)} | Funciones/métodos: "
                 f"{pa.total_functions} | Clases: {pa.total_classes}")
    lines.append("")
    for fa in sorted(pa.files, key=lambda f: f.relpath):
        lines.append(f"[F] {fa.relpath}")
        if fa.error:
            lines.append(f"    [ERROR] {fa.error}")
        for cls in fa.classes:
            bases = f"({', '.join(cls.bases)})" if cls.bases else ""
            lines.append(f"    class {cls.name}{bases}  (línea {cls.lineno})")
            if cls.docstring:
                lines.append(f"        \"\"\"{cls.docstring.splitlines()[0]}\"\"\"")
        for fn in fa.definitions:
            lines.append(f"    def {fn.qualified_name}{fn.signature[len('def ' + fn.name):] if fn.kind != 'bloque' else ''}  "
                         f"(líneas {fn.lineno}-{fn.end_lineno})")
            lines.append(f"        {describe_function(fn)}")
        for blk in fa.blocks:
            lines.append(f"    if {blk.name}:  (línea {blk.lineno})")
    lines.append("")
    lines.append("Librerías importadas:")
    for name, count in sorted(pa.libraries.items(),
                              key=lambda kv: (-kv[1], kv[0])):
        tipo = "estándar" if standard_library_usage(name) else "externa/propia"
        lines.append(f"    {name}  x{count}  ({tipo})")
    if pa.errors:
        lines.append("")
        lines.append("Errores de análisis:")
        lines.extend(f"    {e}" for e in pa.errors)
    return "\n".join(lines)
