import ast

from blast_radius.pyparse import Resolver, _annotation_type, function_ranges, parse_tree


def _resolved(repo):
    modules, classes, funcs = parse_tree(str(repo))
    resolver = Resolver(modules, classes, funcs)
    edges = {}
    for f in funcs.values():
        for dotted, _ in f.calls:
            for target, how in resolver.resolve_call(f, dotted):
                edges[(f.id, target)] = how
    return modules, classes, funcs, edges


def test_modules_use_src_layout(repo):
    modules, _, funcs, _ = _resolved(repo)
    assert {"shop", "shop.core", "shop.api", "shop.reports", "tests.test_api"} <= set(modules)
    assert modules["shop"].is_package
    assert funcs["tests.test_api:test_handle"].is_test
    assert not funcs["shop.core:parse"].is_test


def test_call_resolution_kinds(repo):
    _, _, _, edges = _resolved(repo)
    assert edges[("shop.api:handle", "shop.core:parse")] == "import"
    assert edges[("shop.core:parse", "shop.core:normalize")] == "local"
    assert edges[("shop.core:Store.save", "shop.core:Store._write")] == "self"
    assert edges[("shop.core:Store.save", "shop.core:FileStore._write")] == "override"
    assert edges[("shop.api:handle", "shop.core:Store.save")] == "typed"
    assert edges[("shop.api:checkout", "shop.api:Session.commit")] == "typed"
    assert edges[("shop.reports:monthly", "shop.core:normalize")] == "import"
    assert edges[("tests.test_api:test_handle", "shop.api:handle")] == "import"


def test_constructor_call_targets_class(repo):
    _, classes, _, edges = _resolved(repo)
    assert ("shop.api:handle", "shop.core:FileStore") in edges
    assert "shop.core:FileStore" in classes


def test_function_ranges_prefer_methods():
    src = "class A:\n    def f(self):\n        return 1\n\n\ndef g():\n    pass\n"
    ranges = function_ranges(src)
    assert (2, 3, "A.f") in ranges
    assert (6, 7, "g") in ranges
    assert any(q == "A" for _, _, q in ranges)


def test_function_ranges_tolerates_bad_source():
    assert function_ranges("def broken(:\n") == []


def test_annotation_unwrapping():
    parse = lambda s: ast.parse(s, mode="eval").body  # noqa: E731
    assert _annotation_type(parse("Context")) == "Context"
    assert _annotation_type(parse("t.Optional[Context]")) == "Context"
    assert _annotation_type(parse("Context | None")) == "Context"
    assert _annotation_type(parse("'core.Context'")) == "core.Context"
    assert _annotation_type(parse("list[int]")) is None


def test_attributes_set_up_in_init_are_typed(tmp_path):
    from blast_radius.pyparse import Resolver, parse_tree

    (tmp_path / "app.py").write_text(
        "class Engine:\n"
        "    def start(self):\n"
        "        pass\n\n"
        "class Car:\n"
        "    wheels: 'Engine'\n\n"
        "    def __init__(self, spare: Engine):\n"
        "        self.engine = Engine()\n"
        "        self.spare = spare\n\n"
        "    def go(self):\n"
        "        self.engine.start()\n"
        "        self.spare.start()\n"
        "        self.wheels.start()\n"
    )
    modules, classes, funcs = parse_tree(str(tmp_path))
    r = Resolver(modules, classes, funcs)
    go = funcs["app:Car.go"]
    for d, _ in go.calls:
        assert r.resolve_call(go, d) == [("app:Engine.start", "typed")], d
