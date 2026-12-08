"""Static analysis of a Python source tree.

Extracts modules, classes, functions/methods, imports and a best-effort call
graph using only the standard library ``ast`` module. Nothing is executed.

Call resolution is deliberately conservative and tags every edge with how it
was resolved (``how``), so consumers can weight or filter weak edges:

* ``local``   - a name defined in the same module
* ``import``  - a name resolved through ``import`` / ``from ... import``
* ``self``    - ``self.x()`` / ``cls.x()`` resolved through the class and its bases
* ``class``   - ``SomeClass.x()`` or ``SomeClass()`` (constructor -> ``__init__``)
* ``typed``   - ``ctx.x()`` where ``ctx`` is an annotated parameter or was bound
                from ``SomeClass(...)`` in the same function
* ``override`` - ``self.x()`` may dispatch to ``x`` on any subclass of the
                caller's class; those overrides are linked as well
* ``name``    - an attribute call ``obj.x()`` on an unknown receiver, linked only
                when the method name is rare in the repository (<= 3 definitions)
"""

from __future__ import annotations

import ast
import contextlib
import os
import warnings
from dataclasses import dataclass, field

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "build",
    "dist",
    "__pycache__",
    ".tox",
    ".nox",
    "site-packages",
    "docs",
    "examples",
}
COMMON_METHOD_NAMES = {
    # Names that are too generic to link by name alone.
    "get",
    "set",
    "append",
    "extend",
    "update",
    "pop",
    "items",
    "keys",
    "values",
    "join",
    "split",
    "strip",
    "write",
    "read",
    "close",
    "format",
    "encode",
    "decode",
    "copy",
    "add",
    "remove",
    "startswith",
    "endswith",
    "replace",
    "lower",
    "upper",
    "open",
    "run",
    "main",
    "insert",
    "index",
    "count",
    "find",
    "flush",
    "seek",
    "group",
    "match",
    "search",
    "sort",
    "clear",
    "setdefault",
}
COMMON_JS_METHOD_NAMES = {
    # The same idea for JavaScript and TypeScript callers.
    "push",
    "map",
    "filter",
    "forEach",
    "reduce",
    "then",
    "catch",
    "finally",
    "toString",
    "log",
    "warn",
    "error",
    "slice",
    "splice",
    "includes",
    "indexOf",
    "some",
    "every",
    "concat",
    "assign",
    "stringify",
    "parse",
    "emit",
    "on",
    "off",
    "once",
    "resolve",
    "reject",
    "bind",
    "call",
    "apply",
    "has",
    "delete",
    "next",
    "send",
    "render",
    "toJSON",
}


@dataclass
class Func:
    id: str  # "pkg.mod:Class.method"
    name: str
    qualname: str  # "Class.method"
    module: str
    path: str
    kind: str  # function | method
    cls: str | None
    lineno: int
    end_lineno: int
    is_test: bool
    doc: str
    signature: str
    calls: list = field(default_factory=list)  # raw call descriptors
    local_types: dict = field(default_factory=dict)  # variable -> dotted type name


@dataclass
class Klass:
    id: str
    name: str
    module: str
    path: str
    lineno: int
    end_lineno: int
    bases: list  # raw base expressions (dotted strings)
    methods: dict = field(default_factory=dict)  # name -> func id
    attrs: dict = field(default_factory=dict)  # attribute -> dotted type name, for self.attr.method()


@dataclass
class Module:
    name: str
    path: str
    loc: int
    is_test: bool
    is_package: bool
    imports: dict = field(default_factory=dict)  # alias -> dotted target ("pkg.mod" or "pkg.mod.Name")
    defs: dict = field(default_factory=dict)  # top-level name -> func/class id
    import_modules: set = field(default_factory=set)


def _dotted(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    if isinstance(node, ast.Subscript):
        return _dotted(node.value)
    return None


def _is_test_path(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    base = parts[-1]
    return (
        "tests" in parts[:-1]
        or "test" in parts[:-1]
        or base.startswith("test_")
        or base.endswith("_test.py")
        or base == "conftest.py"
    )


def _module_name(rel: str, roots: list[str]) -> tuple[str, bool]:
    rel = rel.replace("\\", "/")
    for root in roots:
        if root and rel.startswith(root + "/"):
            rel = rel[len(root) + 1 :]
            break
    mod = rel[:-3].replace("/", ".")
    is_pkg = mod.endswith(".__init__") or mod == "__init__"
    if is_pkg:
        mod = mod[: -len(".__init__")] if mod != "__init__" else ""
    return mod, is_pkg


def _signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        args = ast.unparse(fn.args)
    except Exception:  # pragma: no cover
        args = "..."
    ret = ""
    if fn.returns is not None:
        with contextlib.suppress(Exception):
            ret = " -> " + ast.unparse(fn.returns)
    return f"{fn.name}({args}){ret}"


def function_ranges(source: str) -> list[tuple[int, int, str]]:
    """(start, end, qualname) for every top-level function, class method and class.

    Used for mapping diff hunks of historical file versions onto functions.
    Classes are returned too (qualname of the class itself) so changes to class
    bodies outside methods still land somewhere.
    """
    tree = _parse(source)
    if tree is None:
        return []
    out: list[tuple[int, int, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((_start(node), node.end_lineno or node.lineno, node.name))
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((_start(sub), sub.end_lineno or sub.lineno, f"{node.name}.{sub.name}"))
            out.append((_start(node), node.end_lineno or node.lineno, node.name))
    return out


def _parse(source: str) -> ast.Module | None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            return ast.parse(source)
        except (SyntaxError, ValueError):
            return None


def _start(node) -> int:
    decos = getattr(node, "decorator_list", None) or []
    return min([node.lineno] + [d.lineno for d in decos])


def _annotation_type(node) -> str | None:
    """The class named by an annotation, unwrapping ``Optional[X]``, ``X | None`` and strings."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _annotation_type(node.left)
        return left if left and left != "None" else _annotation_type(node.right)
    if isinstance(node, ast.Subscript) and (_dotted(node.value) or "").split(".")[-1] == "Optional":
        return _annotation_type(node.slice)
    if isinstance(node, (ast.Name, ast.Attribute)):
        return _dotted(node)
    return None


def _local_types(fn) -> dict[str, str]:
    types: dict[str, str] = {}
    args = fn.args
    for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
        t = _annotation_type(a.annotation)
        if t:
            types[a.arg] = t
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and len(node.targets) == 1:
            target, func = node.targets[0], _dotted(node.value.func)
            # Only constructor-looking calls: ``runner = CliRunner()``.
            if isinstance(target, ast.Name) and func and func.split(".")[-1][:1].isupper():
                types.setdefault(target.id, func)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            t = _annotation_type(node.annotation)
            if t:
                types.setdefault(node.target.id, t)
    return types


def _self_attr_types(init) -> dict[str, str]:
    """``self.x = Thing(...)``, ``self.x: Thing = ...`` and ``self.x = param`` (with an annotated
    parameter) inside ``__init__``."""
    params = _local_types(init)
    out: dict[str, str] = {}
    for node in ast.walk(init):
        if isinstance(node, ast.AnnAssign):
            target, t = node.target, _annotation_type(node.annotation)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value, t = node.targets[0], node.value, None
            if isinstance(value, ast.Call):
                func = _dotted(value.func)
                t = func if func and func.split(".")[-1][:1].isupper() else None
            elif isinstance(value, ast.Name):
                t = params.get(value.id)
        else:
            continue
        if t and isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
            out.setdefault(target.attr, t)
    return out


class _CallCollector(ast.NodeVisitor):
    """Collects call descriptors inside a function body, including nested defs."""

    def __init__(self):
        self.calls: list[tuple[str, int]] = []

    def visit_Call(self, node: ast.Call):
        name = _dotted(node.func)
        if name:
            self.calls.append((name, node.lineno))
        self.generic_visit(node)


def parse_tree(root: str, max_file_bytes: int = 1_500_000):
    """Parse every Python file under ``root``. Returns (modules, classes, funcs)."""
    root = os.path.abspath(root)
    rels: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                rels.append(os.path.relpath(os.path.join(dirpath, fn), root).replace("\\", "/"))
    # Source roots: "src" layout is common; also treat the repo root itself as a root.
    src_roots = [r for r in ("src", "lib") if os.path.isdir(os.path.join(root, r))]

    modules: dict[str, Module] = {}
    classes: dict[str, Klass] = {}
    funcs: dict[str, Func] = {}

    for rel in rels:
        full = os.path.join(root, rel)
        if os.path.getsize(full) > max_file_bytes:
            continue
        with open(full, encoding="utf-8", errors="replace") as fh:
            source = fh.read()
        tree = _parse(source)
        if tree is None:
            continue
        modname, is_pkg = _module_name(rel, src_roots)
        mod = Module(
            name=modname or os.path.basename(root),
            path=rel,
            loc=source.count("\n") + 1,
            is_test=_is_test_path(rel),
            is_package=is_pkg,
        )
        modules[mod.name] = mod
        _collect_imports(mod, tree)
        _collect_defs(mod, tree, classes, funcs)
    return modules, classes, funcs


def _collect_imports(mod: Module, tree: ast.Module) -> None:
    pkg_parts = mod.name.split(".") if mod.is_package else mod.name.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                alias = a.asname or a.name.split(".")[0]
                mod.imports[alias] = a.name if a.asname else a.name.split(".")[0]
                mod.import_modules.add(a.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                src = ".".join(p for p in [*base, node.module or ""] if p)
            else:
                src = node.module or ""
            mod.import_modules.add(src)
            for a in node.names:
                if a.name != "*":
                    mod.imports[a.asname or a.name] = f"{src}.{a.name}" if src else a.name


def _collect_defs(mod: Module, tree: ast.Module, classes: dict[str, Klass], funcs: dict[str, Func]) -> None:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            f = _make_func(mod, node, None)
            funcs[f.id] = f
            mod.defs[node.name] = f.id
        elif isinstance(node, ast.ClassDef):
            k = Klass(
                id=f"{mod.name}:{node.name}",
                name=node.name,
                module=mod.name,
                path=mod.path,
                lineno=_start(node),
                end_lineno=node.end_lineno or node.lineno,
                bases=[b for b in (_dotted(x) for x in node.bases) if b],
            )
            classes[k.id] = k
            mod.defs[node.name] = k.id
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    f = _make_func(mod, sub, k)
                    funcs[f.id] = f
                    k.methods[sub.name] = f.id
                elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                    t = _annotation_type(sub.annotation)
                    if t:
                        k.attrs.setdefault(sub.target.id, t)
            init = next((s for s in node.body if isinstance(s, ast.FunctionDef) and s.name == "__init__"), None)
            if init is not None:
                k.attrs.update({a: t for a, t in _self_attr_types(init).items() if a not in k.attrs})


def _make_func(mod: Module, fn: ast.FunctionDef | ast.AsyncFunctionDef, cls: Klass | None) -> Func:
    qual = f"{cls.name}.{fn.name}" if cls else fn.name
    collector = _CallCollector()
    for stmt in fn.body:
        collector.visit(stmt)
    for deco in fn.decorator_list:
        if isinstance(deco, ast.Call):
            collector.visit(deco)
    doc = (ast.get_docstring(fn) or "").strip().split("\n\n")[0][:400]
    is_test = mod.is_test and (fn.name.startswith("test") or (cls is not None and cls.name.startswith("Test")))
    return Func(
        id=f"{mod.name}:{qual}",
        name=fn.name,
        qualname=qual,
        module=mod.name,
        path=mod.path,
        kind="method" if cls else "function",
        cls=cls.id if cls else None,
        lineno=_start(fn),
        end_lineno=fn.end_lineno or fn.lineno,
        is_test=is_test,
        doc=doc,
        signature=_signature(fn)[:300],
        calls=collector.calls,
        local_types=_local_types(fn),
    )


class Resolver:
    """Resolves raw dotted call names to function ids."""

    def __init__(self, modules, classes, funcs):
        self.modules = modules
        self.classes = classes
        self.funcs = funcs
        self.by_method_name: dict[str, list[str]] = {}
        for f in funcs.values():
            if f.kind == "method" and not f.is_test:
                self.by_method_name.setdefault(f.name, []).append(f.id)
        self._base_cache: dict[str, list[str]] = {}
        self._subclasses: dict[str, set[str]] | None = None

    # -- symbol lookup -------------------------------------------------
    def lookup_dotted(self, dotted: str, depth: int = 0) -> str | None:
        """Resolve "pkg.mod.Name" (possibly via re-exports) to a func/class id or module name."""
        if depth > 8:
            return None
        if dotted in self.modules:
            return dotted
        if "." not in dotted:
            return None
        head, attr = dotted.rsplit(".", 1)
        target = self.lookup_dotted(head, depth + 1)
        if target is None:
            return None
        if target in self.modules:
            mod = self.modules[target]
            if attr in mod.defs:
                return mod.defs[attr]
            if attr in mod.imports:
                return self.lookup_dotted(mod.imports[attr], depth + 1)
            sub = f"{target}.{attr}"
            if sub in self.modules:
                return sub
            return None
        if target in self.classes:
            return self.method_in_class(target, attr)
        return None

    def lookup_name(self, mod, name: str) -> str | None:
        if name in mod.defs:
            return mod.defs[name]
        if name in mod.imports:
            return self.lookup_dotted(mod.imports[name])
        return None

    def bases_of(self, cid: str) -> list[str]:
        if cid in self._base_cache:
            return self._base_cache[cid]
        self._base_cache[cid] = []
        k = self.classes[cid]
        mod = self.modules.get(k.module)
        out = []
        for b in k.bases:
            parts = b.split(".")
            r = self.lookup_name(mod, parts[0]) if mod else None
            for p in parts[1:]:
                r = self.lookup_dotted(f"{r}.{p}") if r and r in self.modules else None
            if r and r in self.classes:
                out.append(r)
        self._base_cache[cid] = out
        return out

    def subclasses_of(self, cid: str) -> set[str]:
        if self._subclasses is None:
            direct: dict[str, set[str]] = {}
            for k in self.classes:
                for b in self.bases_of(k):
                    direct.setdefault(b, set()).add(k)
            self._subclasses = direct
        out: set[str] = set()
        stack = [cid]
        while stack:
            for child in self._subclasses.get(stack.pop(), ()):
                if child not in out:
                    out.add(child)
                    stack.append(child)
        return out

    def method_in_class(self, cid: str, name: str, seen=None) -> str | None:
        seen = seen or set()
        if cid in seen or cid not in self.classes:
            return None
        seen.add(cid)
        k = self.classes[cid]
        if name in k.methods:
            return k.methods[name]
        for b in self.bases_of(cid):
            r = self.method_in_class(b, name, seen)
            if r:
                return r
        return None

    # -- call resolution -----------------------------------------------
    def resolve_call(self, f: Func, dotted: str) -> list[tuple[str, str]]:
        mod = self.modules.get(f.module)
        if mod is None:
            return []
        parts = dotted.split(".")
        head = parts[0]
        if head in ("self", "cls") and f.cls and len(parts) == 2:
            r = self.method_in_class(f.cls, parts[1])
            out = [(r, "self")] if r else []
            for sub in sorted(self.subclasses_of(f.cls)):
                m = self.classes[sub].methods.get(parts[1])
                if m and m != r:
                    out.append((m, "override"))
            return out
        if head in ("self", "cls") and f.cls and len(parts) == 3:
            typed = self._attr_type(f.cls, parts[1])
            if typed:
                return self._typed_method(typed, parts[2])
        if head == "super" and f.cls and len(parts) == 2:
            for b in self.bases_of(f.cls):
                r = self.method_in_class(b, parts[1])
                if r:
                    return [(r, "self")]
            return []
        if head in f.local_types and len(parts) == 2:
            cls = self._resolve_type(mod, f.local_types[head])
            if cls:
                return self._typed_method(cls, parts[1])
        if len(parts) == 1:
            r = self.lookup_name(mod, head)
            how = "local" if head in mod.defs else "import"
            return self._callable(r, how)
        # dotted: try to walk from a known symbol
        r = self.lookup_name(mod, head)
        if r is not None:
            cur = r
            for p in parts[1:]:
                if cur in self.modules:
                    cur = self.lookup_dotted(f"{cur}.{p}")
                elif cur in self.classes:
                    cur = self.method_in_class(cur, p)
                else:
                    cur = None
                if cur is None:
                    break
            if cur is not None:
                return self._callable(cur, "class" if r in self.classes else "import")
        # unknown receiver: link by rare method name
        name = parts[-1]
        if name.startswith("__") or name in COMMON_METHOD_NAMES:
            return []
        if not f.path.endswith(".py") and name in COMMON_JS_METHOD_NAMES:
            return []
        cands = self.by_method_name.get(name, [])
        if 0 < len(cands) <= 3:
            return [(c, "name") for c in cands]
        return []

    def _attr_type(self, cid: str, attr: str, seen=None) -> str | None:
        """The class an attribute of ``cid`` (or of one of its bases) is declared to hold."""
        seen = seen or set()
        if cid in seen or cid not in self.classes:
            return None
        seen.add(cid)
        k = self.classes[cid]
        if attr in k.attrs:
            mod = self.modules.get(k.module)
            return self._resolve_type(mod, k.attrs[attr]) if mod else None
        for b in self.bases_of(cid):
            r = self._attr_type(b, attr, seen)
            if r:
                return r
        return None

    def _typed_method(self, cid: str, name: str) -> list[tuple[str, str]]:
        """A method called on a value of a known class or interface, plus the versions that
        subclasses and implementations provide (an interface has only those)."""
        r = self.method_in_class(cid, name)
        out = [(r, "typed")] if r else []
        for sub in sorted(self.subclasses_of(cid)):
            m = self.classes[sub].methods.get(name)
            if m and m != r:
                out.append((m, "override"))
        return out[:8]

    def _resolve_type(self, mod, dotted: str) -> str | None:
        parts = dotted.split(".")
        cur = self.lookup_name(mod, parts[0])
        for p in parts[1:]:
            cur = self.lookup_dotted(f"{cur}.{p}") if cur in self.modules else None
        return cur if cur in self.classes else None

    def _callable(self, r: str | None, how: str) -> list[tuple[str, str]]:
        if r is None:
            return []
        if r in self.modules and "default" in self.modules[r].defs:
            r = self.modules[r].defs["default"]  # a CommonJS module called as a function
        if r in self.funcs:
            return [(r, how)]
        if r in self.classes:
            init = self.method_in_class(r, "__init__")
            return [(init, "class"), (r, "class")] if init else [(r, "class")]
        return []
