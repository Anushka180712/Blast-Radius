"""Static analysis of JavaScript and TypeScript, into the same shapes as ``pyparse``.

Files are parsed with tree-sitter's JavaScript and TypeScript grammars and turned into the
``Module``, ``Klass`` and ``Func`` records the Python side produces, so the resolver, the
graph and every report work the same for both. Nothing is executed.

What is read:

* functions (``function f``, ``const f = () => ...``, ``export default function``), classes,
  their methods and arrow-function fields; ``constructor`` stands in for ``__init__``;
* ES imports and exports (named, default, namespace, re-exports) and CommonJS ``require`` /
  ``module.exports``, resolved to files with the usual extension and ``index`` rules, plus
  the common ``@/`` and ``~/`` aliases for ``src/``;
* calls as dotted names (``this.x()`` reads as ``self.x``, ``new Foo()`` as a constructor
  call), and local types from TypeScript annotations and ``new`` expressions;
* tests: every ``it(...)`` / ``test(...)`` in a test file becomes a test function named after
  its title (inside its ``describe`` blocks), calling whatever its callback calls.

Dynamic patterns (computed property calls, functions passed around as values, framework
magic) are missed, as they are for Python; the blast radius stays a lower bound.
"""

from __future__ import annotations

import os
import posixpath
import re

from .pyparse import Func, Klass, Module

EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
SKIP_DIRS = {
    "node_modules",
    "dist",
    "build",
    "out",
    "coverage",
    "vendor",
    "bower_components",
    "storybook-static",
    "docs",
    "examples",
}
TEST_CALLS = {"it", "test", "specify"}
SUITE_CALLS = {"describe", "context", "suite"}
_TEST_FILE = re.compile(r"\.(test|spec|e2e)\.[cm]?[jt]sx?$")

_parsers: dict[str, object] = {}


def available() -> bool:
    try:
        import tree_sitter  # noqa: F401
        import tree_sitter_javascript  # noqa: F401
        import tree_sitter_typescript  # noqa: F401
    except ImportError:
        return False
    return True


def is_source(path: str) -> bool:
    return path.endswith(EXTENSIONS) and not path.endswith((".d.ts", ".min.js"))


def is_test_path(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return bool(_TEST_FILE.search(parts[-1])) or any(
        p in ("__tests__", "test", "tests", "e2e", "cypress", "spec") for p in parts[:-1]
    )


def module_name(rel: str) -> str:
    stem = rel.replace("\\", "/").rsplit(".", 1)[0]
    # Dots inside a segment ("app.test") would read as nesting, so they become underscores.
    return ".".join(seg.replace(".", "_") for seg in stem.split("/"))


def _parser(path: str):
    from tree_sitter import Language, Parser

    kind = "tsx" if path.endswith(".tsx") else "ts" if path.endswith((".ts", ".mts", ".cts")) else "js"
    if kind not in _parsers:
        if kind == "js":
            import tree_sitter_javascript as grammar

            lang = Language(grammar.language())
        else:
            import tree_sitter_typescript as grammar

            lang = Language(grammar.language_tsx() if kind == "tsx" else grammar.language_typescript())
        _parsers[kind] = Parser(lang)
    return _parsers[kind]


def _text(node) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""


def _string(node) -> str | None:
    """The value of a string or simple template literal."""
    if node is None or node.type not in ("string", "template_string"):
        return None
    if node.type == "template_string" and any(c.type == "template_substitution" for c in node.named_children):
        return None
    return _text(node)[1:-1]


class _File:
    """One source file being read: its module record and what it defines."""

    def __init__(self, rel: str, modname: str, resolve_import, with_calls: bool = True):
        self.rel = rel
        self.with_calls = with_calls  # history only needs where functions are, not what they call
        self.mod = Module(name=modname, path=rel, loc=0, is_test=is_test_path(rel), is_package=False)
        self.resolve_import = resolve_import
        self.classes: dict[str, Klass] = {}
        self.funcs: dict[str, Func] = {}
        self.aliases: dict[str, str] = {}  # exported name -> local name, applied at the end
        self.test_names: dict[str, int] = {}

    # ---------------------------------------------------------------- definitions
    def new_func(self, name, qualname, node, cls=None, kind="function", params=None, ret=None, decl=None) -> Func:
        fid = f"{self.mod.name}:{qualname}"
        n = 2
        while fid in self.funcs:  # overloads and redeclarations keep the first, number the rest
            fid = f"{self.mod.name}:{qualname}#{n}"
            n += 1
        sig_params = " ".join(_text(params).split()) if params is not None else "()"
        sig = f"{name}{sig_params}" + (f": {' '.join(_text(ret).split()).lstrip(':').strip()}" if ret else "")
        f = Func(
            id=fid,
            name=name,
            qualname=fid.split(":", 1)[1],
            module=self.mod.name,
            path=self.rel,
            kind=kind,
            cls=cls.id if cls else None,
            lineno=(decl or node).start_point[0] + 1,
            end_lineno=node.end_point[0] + 1,
            is_test=self.mod.is_test,
            doc=_doc(decl or node),
            signature=sig[:200],
        )
        self.funcs[fid] = f
        return f

    def function_like(self, name: str, node, decl=None, cls: Klass | None = None) -> Func | None:
        """``node`` is a function, arrow function or method; read its calls into a Func."""
        body = node.child_by_field_name("body")
        params = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
        qual = f"{cls.name}.{name}" if cls else name
        f = self.new_func(
            name, qual, node, cls=cls, kind="method" if cls else "function", params=params,
            ret=node.child_by_field_name("return_type"), decl=decl,
        )  # fmt: skip
        _param_types(params, f.local_types)
        if body is not None and self.with_calls:
            _collect_calls(body, f)
        return f

    def klass(self, node, decl=None, name: str | None = None) -> Klass | None:
        name = name or _text(node.child_by_field_name("name")) or "default"
        cid = f"{self.mod.name}:{name}"
        if cid in self.classes:
            return None
        bases = []
        for h in node.named_children:
            if h.type == "class_heritage":
                for c in h.named_children:
                    # An implemented interface counts as a base, so a call through the
                    # interface reaches the classes that implement it.
                    targets = [c.child_by_field_name("value")] if c.type == "extends_clause" else c.named_children
                    for target in targets:
                        d = _dotted(_strip_generic(target))
                        if d and not d.startswith("?"):
                            bases.append(d)
        k = Klass(
            id=cid,
            name=name,
            module=self.mod.name,
            path=self.rel,
            lineno=(decl or node).start_point[0] + 1,
            end_lineno=node.end_point[0] + 1,
            bases=bases,
        )
        self.classes[cid] = k
        body = node.child_by_field_name("body")
        for m in body.named_children if body is not None else []:
            if m.type == "method_definition":
                mname = _text(m.child_by_field_name("name"))
                f = self.function_like(mname, m, cls=k)
                k.methods.setdefault(mname, f.id)
                if mname == "constructor":
                    k.methods["__init__"] = f.id
            elif m.type in ("public_field_definition", "field_definition"):
                value = m.child_by_field_name("value")
                prop = m.child_by_field_name("name") or m.child_by_field_name("property")
                if value is not None and value.type in ("arrow_function", "function_expression", "function"):
                    f = self.function_like(_text(prop), value, decl=m, cls=k)
                    k.methods.setdefault(f.name, f.id)
                elif prop is not None:
                    typ = _annotated(m) or _constructed(value)
                    if typ:
                        k.attrs.setdefault(_text(prop), typ)
        members = body.named_children if body is not None else []
        ctor = next(
            (
                m
                for m in members
                if m.type == "method_definition" and _text(m.child_by_field_name("name")) == "constructor"
            ),
            None,
        )
        if ctor is not None:
            _constructor_attrs(ctor, k.attrs)
        return k

    def interface(self, node) -> list[str]:
        """An interface is kept as a class with no methods of its own; the classes that
        implement it list it as a base."""
        name = _text(node.child_by_field_name("name"))
        cid = f"{self.mod.name}:{name}"
        if not name or cid in self.classes:
            return []
        bases = []
        for h in node.named_children:
            if h.type == "extends_type_clause":
                bases += [d for d in (_dotted(_strip_generic(c)) for c in h.named_children) if d and d[0] != "?"]
        self.classes[cid] = Klass(
            id=cid, name=name, module=self.mod.name, path=self.rel,
            lineno=node.start_point[0] + 1, end_lineno=node.end_point[0] + 1, bases=bases,
        )  # fmt: skip
        self.mod.defs.setdefault(name, cid)
        return [name]

    def declaration(self, node, decl=None, default: bool = False) -> list[str]:
        """Read a top-level declaration; returns the local names it defines."""
        t = node.type
        if t in ("function_declaration", "generator_function_declaration", "function_expression", "function"):
            name = _text(node.child_by_field_name("name")) or "default"
            f = self.function_like(name, node, decl=decl)
            self.mod.defs.setdefault(name, f.id)
            return [name]
        if t == "interface_declaration":
            return self.interface(node)
        if t in ("class_declaration", "abstract_class_declaration", "class"):
            k = self.klass(node, decl=decl)
            if k:
                self.mod.defs.setdefault(k.name, k.id)
                return [k.name]
            return []
        if t == "arrow_function" and default:
            f = self.function_like("default", node, decl=decl)
            self.mod.defs.setdefault("default", f.id)
            return ["default"]
        if t in ("lexical_declaration", "variable_declaration"):
            names = []
            for d in node.named_children:
                if d.type != "variable_declarator":
                    continue
                name_node, value = d.child_by_field_name("name"), d.child_by_field_name("value")
                if value is None:
                    continue
                if _is_require(value):
                    self.require(name_node, value)
                    continue
                if name_node is None or name_node.type != "identifier":
                    continue
                name = _text(name_node)
                if value.type in ("arrow_function", "function_expression", "function", "generator_function"):
                    f = self.function_like(name, value, decl=decl or node)
                    self.mod.defs.setdefault(name, f.id)
                    names.append(name)
                elif value.type == "class":
                    k = self.klass(value, decl=decl or node, name=name)
                    if k:
                        self.mod.defs.setdefault(name, k.id)
                        names.append(name)
            return names
        return []

    # ---------------------------------------------------------------- imports and exports
    def import_statement(self, node) -> None:
        target = self.resolve_import(_string(node.child_by_field_name("source")) or "")
        self.mod.import_modules.add(target)
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for c in clause.named_children:
                if c.type == "identifier":  # default import
                    self.mod.imports[_text(c)] = f"{target}.default"
                elif c.type == "namespace_import":
                    ident = next((x for x in c.named_children if x.type == "identifier"), None)
                    if ident is not None:
                        self.mod.imports[_text(ident)] = target
                elif c.type == "named_imports":
                    for spec in c.named_children:
                        if spec.type == "import_specifier":
                            name = _text(spec.child_by_field_name("name"))
                            alias = _text(spec.child_by_field_name("alias")) or name
                            self.mod.imports[alias] = f"{target}.{name}"

    def require(self, pattern, call) -> None:
        args = call.child_by_field_name("arguments")
        spec = _string(args.named_children[0]) if args is not None and args.named_children else None
        if spec is None:
            return
        target = self.resolve_import(spec)
        self.mod.import_modules.add(target)
        if pattern is None:
            return
        if pattern.type == "identifier":
            self.mod.imports[_text(pattern)] = target
        elif pattern.type == "object_pattern":
            for p in pattern.named_children:
                if p.type == "shorthand_property_identifier_pattern":
                    self.mod.imports[_text(p)] = f"{target}.{_text(p)}"
                elif p.type == "pair_pattern":
                    key, value = p.child_by_field_name("key"), p.child_by_field_name("value")
                    if value is not None and value.type == "identifier":
                        self.mod.imports[_text(value)] = f"{target}.{_text(key)}"

    def export_statement(self, node) -> None:
        default = any(c.type == "default" for c in node.children)
        source = _string(node.child_by_field_name("source"))
        target = self.resolve_import(source) if source is not None else None
        if target:
            self.mod.import_modules.add(target)
        decl = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        if decl is not None:
            names = self.declaration(decl, decl=node, default=default)
            if default and names:
                self.aliases["default"] = names[0]
            return
        if value is not None:
            if value.type == "identifier":
                self.aliases["default"] = _text(value)
            else:
                names = self.declaration(value, decl=node, default=True)
                if names and names[0] != "default":
                    self.aliases["default"] = names[0]
            return
        for clause in node.named_children:
            if clause.type == "export_clause":
                for spec in clause.named_children:
                    if spec.type != "export_specifier":
                        continue
                    name = _text(spec.child_by_field_name("name"))
                    alias = _text(spec.child_by_field_name("alias")) or name
                    if target:
                        self.mod.imports[alias] = f"{target}.{name}"
                    else:
                        self.aliases[alias] = name

    def commonjs_export(self, node) -> None:
        """``module.exports = x``, ``module.exports = {a, b: c}`` and ``exports.a = function``."""
        expr = node.named_children[0] if node.named_children else None
        if expr is None or expr.type != "assignment_expression":
            return
        left, right = _dotted(expr.child_by_field_name("left")), expr.child_by_field_name("right")
        if left is None or right is None:
            return
        if left == "module.exports":
            if right.type == "identifier":
                self.aliases["default"] = _text(right)
            elif right.type == "object":
                for p in right.named_children:
                    if p.type == "shorthand_property_identifier":
                        self.aliases[_text(p)] = _text(p)
                    elif p.type == "pair":
                        key, value = p.child_by_field_name("key"), p.child_by_field_name("value")
                        if value is not None and value.type == "identifier":
                            self.aliases[_text(key)] = _text(value)
                        elif value is not None and value.type in ("arrow_function", "function_expression", "function"):
                            f = self.function_like(_text(key), value, decl=p)
                            self.mod.defs.setdefault(f.name, f.id)
            elif right.type in ("arrow_function", "function_expression", "function", "class"):
                self.declaration(right, decl=node, default=True)
        elif left.startswith(("exports.", "module.exports.")) and left.count(".") <= 2:
            name = left.rsplit(".", 1)[1]
            if right.type in ("arrow_function", "function_expression", "function"):
                f = self.function_like(name, right, decl=node)
                self.mod.defs.setdefault(name, f.id)
            elif right.type == "identifier":
                self.aliases[name] = _text(right)
        elif right.type in ("arrow_function", "function_expression", "function") and not left.startswith("?"):
            # Prototype-style methods: ``res.send = function``, ``Foo.prototype.bar = function``.
            parts = [p for p in left.split(".") if p != "prototype"]
            if len(parts) == 2:
                owner, name = parts
                f = self.function_like(name, right, decl=node)
                f.kind, f.qualname = "method", f"{owner}.{name}"
                fid = f"{self.mod.name}:{owner}.{name}"
                if fid not in self.funcs:
                    del self.funcs[f.id]
                    f.id = fid
                    self.funcs[fid] = f
                owner_id = self.mod.defs.get(owner)
                if owner_id in self.classes:
                    self.classes[owner_id].methods.setdefault(name, f.id)

    # ---------------------------------------------------------------- tests
    def tests(self, node, suites: list[str]) -> None:
        """Find ``it``/``test`` blocks anywhere in a test file, inside their ``describe``s."""
        stack = [(node, suites)]
        while stack:
            n, path = stack.pop()
            if n.type == "call_expression":
                fn = _dotted(n.child_by_field_name("function")) or ""
                head = fn.split(".")[0]
                args = n.child_by_field_name("arguments")
                first = args.named_children[0] if args is not None and args.named_children else None
                title = _string(first)
                callback = next(
                    (a for a in (args.named_children if args is not None else [])
                     if a.type in ("arrow_function", "function_expression", "function")),
                    None,
                )  # fmt: skip
                if title is not None and callback is not None and head in SUITE_CALLS:
                    stack.append((callback, [*path, title]))
                    continue
                if title is not None and callback is not None and head in TEST_CALLS:
                    self.test_func(title, path, callback, n)
                    continue
            stack.extend((c, path) for c in reversed(n.named_children))

    def test_func(self, title: str, suites: list[str], callback, node) -> None:
        clean = lambda s: " ".join(s.replace(".", " ").replace(":", " ").split())[:80]  # noqa: E731
        qual = " > ".join(clean(s) for s in [*suites, title] if clean(s)) or "test"
        f = self.new_func(clean(title) or "test", qual, node, kind="function", params=None, decl=node)
        f.is_test = True
        f.signature = f"{'it' if not suites else suites[-1][:40] + ' > it'}({title[:80]!r})"
        body = callback.child_by_field_name("body")
        if body is not None and self.with_calls:
            _collect_calls(body, f)

    # ---------------------------------------------------------------- the file
    def read(self, root) -> None:
        for node in root.named_children:
            t = node.type
            if t == "import_statement":
                self.import_statement(node)
            elif t == "export_statement":
                self.export_statement(node)
            elif t == "expression_statement":
                self.commonjs_export(node)
            else:
                self.declaration(node, decl=node)
        for alias, local in self.aliases.items():
            hit = self.mod.defs.get(local)
            if hit:
                self.mod.defs.setdefault(alias, hit)
            elif local in self.mod.imports:
                self.mod.imports.setdefault(alias, self.mod.imports[local])
        if self.mod.is_test:
            self.tests(root, [])


def _is_require(node) -> bool:
    return node.type == "call_expression" and _text(node.child_by_field_name("function")) == "require"


def _doc(node) -> str:
    prev = node.prev_named_sibling
    if prev is None or prev.type != "comment":
        return ""
    text = _text(prev)
    if not text.startswith("/**"):
        return ""
    lines = [ln.strip().lstrip("*").strip() for ln in text[3:-2].splitlines()]
    body = " ".join(ln for ln in lines if ln and not ln.startswith("@"))
    return body[:300]


def _dotted(node) -> str | None:
    """``a.b.c`` for an expression, ``self`` for ``this``; an unknown receiver reads as ``?``."""
    if node is None:
        return None
    t = node.type
    if t in ("identifier", "property_identifier", "private_property_identifier", "type_identifier"):
        return _text(node)
    if t == "this":
        return "self"
    if t == "super":
        return "super"
    if t in ("non_null_expression", "parenthesized_expression") and node.named_children:
        return _dotted(node.named_children[0])
    if t in ("member_expression", "nested_type_identifier", "member_type"):
        obj = node.child_by_field_name("object") or node.child_by_field_name("module")
        prop = node.child_by_field_name("property") or node.child_by_field_name("name")
        if prop is None:
            return None
        return f"{_dotted(obj) or '?'}.{_text(prop)}"
    return None


def _strip_generic(node):
    """``Foo`` for ``Foo<T>``."""
    if node is not None and node.type == "generic_type":
        return node.child_by_field_name("name") or (node.named_children[0] if node.named_children else None)
    return node


def _annotated(node) -> str | None:
    ann = node.child_by_field_name("type")
    typ = _strip_generic(next(iter(ann.named_children), None)) if ann is not None else None
    d = _dotted(typ)
    return d if d and d[0] != "?" else None


def _constructed(value) -> str | None:
    if value is not None and value.type == "new_expression":
        d = _dotted(_strip_generic(value.child_by_field_name("constructor")))
        return d if d and d[0] != "?" else None
    return None


def _constructor_attrs(ctor, attrs: dict) -> None:
    """Attribute types a constructor sets up: TypeScript parameter properties
    (``constructor(private readonly log: Logger)``), ``this.x = new X()`` and
    ``this.x = param`` for a typed parameter."""
    params = ctor.child_by_field_name("parameters")
    types: dict[str, str] = {}
    _param_types(params, types)
    for p in params.named_children if params is not None else []:
        is_property = any(c.type in ("accessibility_modifier", "readonly", "override_modifier") for c in p.children)
        name = _text(p.child_by_field_name("pattern"))
        if is_property and name in types:
            attrs.setdefault(name, types[name])
    body = ctor.child_by_field_name("body")
    stack = [body] if body is not None else []
    while stack:
        n = stack.pop()
        if n.type == "assignment_expression":
            left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
            d = _dotted(left)
            if d and d.startswith("self.") and d.count(".") == 1:
                typ = _constructed(right) or (
                    types.get(_text(right)) if right is not None and right.type == "identifier" else None
                )
                if typ:
                    attrs.setdefault(d[5:], typ)
        elif n.type in ("function_declaration", "class_declaration", "class"):
            continue
        stack.extend(n.named_children)


def _param_types(params, out: dict) -> None:
    if params is None:
        return
    for p in params.named_children:
        if p.type in ("required_parameter", "optional_parameter"):
            pattern, ann = p.child_by_field_name("pattern"), p.child_by_field_name("type")
            if pattern is not None and pattern.type == "identifier" and ann is not None:
                typ = _strip_generic(next((c for c in ann.named_children), None))
                d = _dotted(typ)
                if d:
                    out[_text(pattern)] = d


def _collect_calls(body, f: Func) -> None:
    stack = [body]
    while stack:
        n = stack.pop()
        t = n.type
        if t == "call_expression":
            callee = n.child_by_field_name("function")
            if callee is not None and callee.type == "super":
                f.calls.append(("super.__init__", n.start_point[0] + 1))
            else:
                d = _dotted(callee)
                if d and d != "require":
                    f.calls.append((d, n.start_point[0] + 1))
        elif t == "new_expression":
            d = _dotted(n.child_by_field_name("constructor"))
            if d:
                f.calls.append((d, n.start_point[0] + 1))
        elif t == "variable_declarator":
            name, value = n.child_by_field_name("name"), n.child_by_field_name("value")
            ann = n.child_by_field_name("type")
            if name is not None and name.type == "identifier":
                typ = None
                if ann is not None and ann.named_children:
                    typ = _dotted(_strip_generic(ann.named_children[0]))
                else:
                    typ = _constructed(value)
                if typ:
                    f.local_types[_text(name)] = typ
        stack.extend(reversed(n.named_children))


# ---------------------------------------------------------------------- the tree
def list_files(root: str) -> list[str]:
    rels = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            if is_source(fn):
                rels.append(os.path.relpath(os.path.join(dirpath, fn), root).replace("\\", "/"))
    return rels


def _resolver_for(rel: str, files: dict[str, str]):
    """How a file's import specifiers map to module names, given every file in the tree."""

    def resolve(spec: str) -> str:
        if spec.startswith((".", "/")):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec))
        elif spec.startswith(("@/", "~/")):
            base = "src/" + spec[2:]
        else:
            return spec  # a package: kept as written, never matches a module here
        stem = re.sub(r"\.[cm]?[jt]sx?$", "", base)
        for cand in [base] + [stem + e for e in EXTENSIONS] + [f"{base}/index{e}" for e in EXTENSIONS]:
            if cand in files:
                return files[cand]
        return spec

    return resolve


def parse_tree(root: str, modules: dict, classes: dict, funcs: dict, max_file_bytes: int = 1_000_000) -> int:
    """Add every JavaScript and TypeScript file under ``root`` to the given maps; returns how
    many files were read. Does nothing (returns 0) when the grammars are not installed."""
    if not available():
        return 0
    root = os.path.abspath(root)
    rels = [r for r in list_files(root) if os.path.getsize(os.path.join(root, r)) <= max_file_bytes]
    files = {r: module_name(r) for r in rels}
    for rel in rels:
        with open(os.path.join(root, rel), "rb") as fh:
            source = fh.read()
        if b"\n" not in source[:5000] and len(source) > 5000:
            continue  # minified or generated
        tree = _parser(rel).parse(source)
        f = _File(rel, files[rel], _resolver_for(rel, files))
        f.mod.loc = source.count(b"\n") + 1
        f.read(tree.root_node)
        modules[f.mod.name] = f.mod
        classes.update(f.classes)
        funcs.update(f.funcs)
    return len(rels)


def function_ranges(source: str, path: str) -> list[tuple[int, int, str]]:
    """(start, end, qualname) for each function, method, class and test in one file version."""
    if not available():
        return []
    tree = _parser(path).parse(source.encode("utf-8", "replace"))
    f = _File(path, "m", lambda spec: spec, with_calls=False)
    f.read(tree.root_node)
    out = [(fn.lineno, fn.end_lineno, fn.qualname) for fn in f.funcs.values()]
    out += [(k.lineno, k.end_lineno, k.name) for k in f.classes.values()]
    return out
