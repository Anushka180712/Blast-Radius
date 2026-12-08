"""JavaScript and TypeScript go into the same graph as Python, and every report works on them."""

import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

from blast_radius import impact, jsparse
from blast_radius.diff import resolve_diff
from blast_radius.ingest import ingest
from blast_radius.store import Store

pytestmark = pytest.mark.skipif(not jsparse.available(), reason="tree-sitter grammars are not installed")

FILES = {
    "src/math.ts": """
        /** Adds two numbers. */
        export function add(a: number, b: number): number {
          return a + b;
        }

        export class Calc {
          private items: number[] = [];
          constructor(start: number) {
            this.items.push(start);
          }
          total(): number {
            return this.items.reduce((s, x) => add(s, x), 0);
          }
          double = () => this.total() * 2;
        }

        export default function sum(xs: number[]) {
          const c: Calc = new Calc(0);
          return xs.reduce(add, c.total());
        }
        """,
    "src/report.js": """
        const { add } = require('./math');
        const helpers = require('./helpers');

        function line(a, b) {
          return helpers.pad(String(add(a, b)));
        }

        module.exports = { line };
        """,
    "src/helpers.js": """
        exports.pad = function (s) {
          return s.padStart(8);
        };
        """,
    "src/view.tsx": """
        import sum, { Calc as C } from './math';
        import * as maths from './math';

        export const Total = ({ xs }: { xs: number[] }) => <b>{sum(xs) + maths.add(1, 2)}</b>;
        export function make() {
          return new C(1).double();
        }
        """,
    "test/math.test.ts": """
        import { add, Calc } from '../src/math';

        describe('math', () => {
          it('adds', () => {
            expect(add(1, 2)).toBe(3);
          });
          describe('Calc', () => {
            test('totals', () => {
              expect(new Calc(2).total()).toBe(2);
            });
          });
        });
        """,
    "package.json": json.dumps({"name": "calc", "devDependencies": {"vitest": "^2"}}),
}


def _git(repo, *args, when=1_700_000_000):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Dana Example",
        "GIT_AUTHOR_EMAIL": "dana@example.com",
        "GIT_COMMITTER_NAME": "Dana Example",
        "GIT_COMMITTER_EMAIL": "dana@example.com",
        "GIT_AUTHOR_DATE": f"{when} +0000",
        "GIT_COMMITTER_DATE": f"{when} +0000",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


@pytest.fixture(scope="module")
def js_repo(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("calc")
    _git(root, "init", "-q", "-b", "main")
    for rel, body in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(body).lstrip("\n"))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "Start the calculator")
    math = root / "src/math.ts"
    math.write_text(math.read_text().replace("return a + b;", "return Number(a) + Number(b);"))
    _git(root, "commit", "-q", "-am", "Fix adding numbers passed as strings", when=1_700_100_000)
    return root


@pytest.fixture(scope="module")
def js_db(js_repo, tmp_path_factory):
    path = str(tmp_path_factory.mktemp("store") / "calc.rl")
    ingest(str(js_repo), path)
    with Store(path) as db:
        yield db


def _callers(db, fid):
    return {
        r["id"] for r in db.rows("MATCH (a:Function)-[:CALLS]->(b:Function {id: $id}) RETURN a.id AS id", {"id": fid})
    }


def test_functions_classes_and_tests_are_read(js_db):
    ids = {r["id"] for r in js_db.rows("MATCH (f:Function) RETURN f.id AS id")}
    assert {
        "src.math:add",
        "src.math:Calc.constructor",
        "src.math:Calc.total",
        "src.math:Calc.double",
        "src.math:sum",
        "src.report:line",
        "src.helpers:pad",
        "src.view:Total",
        "test.math_test:math > adds",
        "test.math_test:math > Calc > totals",
    } <= ids
    doc = js_db.one("MATCH (f:Function {id: 'src.math:add'}) RETURN f.doc AS doc, f.signature AS sig")
    assert doc["doc"] == "Adds two numbers." and doc["sig"].startswith("add(a: number, b: number)")


def test_calls_resolve_through_imports_requires_and_classes(js_db):
    assert {"src.math:Calc.total", "src.report:line", "src.view:Total", "test.math_test:math > adds"} <= _callers(
        js_db, "src.math:add"
    )
    assert "src.math:Calc.double" in _callers(js_db, "src.math:Calc.total")  # this.total()
    assert "src.math:sum" in _callers(js_db, "src.math:Calc.total")  # c: Calc, then c.total()
    assert "src.view:Total" in _callers(js_db, "src.math:sum")  # default import
    assert "src.view:make" in _callers(js_db, "src.math:Calc.constructor")  # new C(1), aliased
    assert "src.report:line" in _callers(js_db, "src.helpers:pad")  # exports.pad, required


def test_report_runs_the_projects_own_test_runner(js_db):
    report = impact.analyse(js_db, impact.resolve(js_db, "src/math.ts:3"))
    assert report["target"]["changed"]["items"][0]["id"] == "src.math:add"
    tests = {t["id"] for t in report["tests"]["items"]}
    assert "test.math_test:math > adds" in tests
    assert report["tests"]["command"] == "npx vitest run test/math.test.ts"
    assert any(h["is_fix"] for h in report["history"]["items"])  # history is mapped onto add()


def test_uncommitted_js_changes_map_onto_functions(js_repo, js_db):
    report = js_repo / "src/report.js"
    before = report.read_text()
    try:
        report.write_text(before.replace("String(add(a, b))", "String(add(a, b) + 0)"))
        target = resolve_diff(js_db, str(js_repo))
        assert target.ids == ["src.report:line"]
    finally:
        report.write_text(before)


def test_ranges_for_history():
    ranges = jsparse.function_ranges(textwrap.dedent(FILES["src/math.ts"]), "src/math.ts")
    names = {q for (_, _, q) in ranges}
    assert {"add", "Calc", "Calc.total", "Calc.constructor", "sum"} <= names


def _resolver_for(tmp_path, files):
    from blast_radius.pyparse import Resolver

    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
    modules, classes, funcs = {}, {}, {}
    jsparse.parse_tree(str(tmp_path), modules, classes, funcs)
    return Resolver(modules, classes, funcs), funcs


def test_injected_services_and_interfaces_are_followed(tmp_path):
    r, funcs = _resolver_for(
        tmp_path,
        {
            "src/log.ts": """
                export interface ILogger { log(msg: string): void }
                export class ConsoleLogger implements ILogger { log(msg: string) {} }
                export class FileLogger implements ILogger { log(msg: string) {} }
                export class Clock { now(): number { return 0 } }
                """,
            "src/store.ts": """
                import { ILogger, Clock } from "./log";
                export class Store {
                  private clock = new Clock();
                  private backup: Map<string, Clock>;
                  constructor(@ILogger private readonly logger: ILogger, clock2: Clock) {
                    this.other = clock2;
                  }
                  save() {
                    this.logger.log("saved");
                    this.clock.now();
                    this.other.now();
                  }
                }
                """,
        },
    )
    save = funcs["src.store:Store.save"]
    calls = {d: r.resolve_call(save, d) for d, _ in save.calls}
    assert {t for t, _ in calls["self.logger.log"]} == {"src.log:ConsoleLogger.log", "src.log:FileLogger.log"}
    assert calls["self.clock.now"] == [("src.log:Clock.now", "typed")]
    assert calls["self.other.now"] == [("src.log:Clock.now", "typed")]
