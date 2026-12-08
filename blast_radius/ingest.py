"""Build a Relate store from a Python repository and its git history."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from itertools import combinations

from . import breaks, decisions, gitlog, journal, jsparse, owners
from .embed import DIM, embed, function_text
from .pyparse import Resolver, parse_tree
from .store import SCHEMA_VERSION, Store

log = logging.getLogger(__name__)

# How much to trust a call edge, by how it was resolved (see pyparse). A possible subclass
# override or a match on a rare method name is real more often than not, but not always.
EDGE_WEIGHT = {
    "local": 1.0,
    "import": 1.0,
    "self": 1.0,
    "class": 1.0,
    "typed": 1.0,
    "override": 0.7,
    "name": 0.5,
}
# Ignore co-change pairs from sweeping commits (formatting, renames, licence headers).
MAX_FILES_PER_COMMIT_FOR_COUPLING = 25
MIN_CO_CHANGES = 3
TEST_REACH_DEPTH = 4
# Rows written per commit while building. Small projects fit in one; very large ones need several.
BUILD_COMMIT_ROWS = 20_000


def person_id(email: str, name: str) -> str:
    """A stable, non-reversible key for an author, so raw addresses never enter the store."""
    return hashlib.sha256((email or name).strip().lower().encode()).hexdigest()[:16]


def ingest(repo: str, store_path: str, max_commits: int = 2000) -> dict:
    if not store_path.endswith(".rl"):
        raise ValueError(f"store path must end in .rl so Relate keeps it as a single file: {store_path}")
    repo = os.path.abspath(repo)
    if not os.path.isdir(repo):
        raise FileNotFoundError(f"{repo} is not a directory")
    started = time.monotonic()

    modules, classes, funcs = parse_tree(repo)
    js_files = jsparse.parse_tree(repo, modules, classes, funcs)
    if js_files:
        log.info("read %d JavaScript and TypeScript files", js_files)
    if not funcs:
        hint = "" if jsparse.available() else " (JavaScript and TypeScript need: pip install tree-sitter-javascript)"
        raise ValueError(
            f"found no functions in {repo}. Blast Radius reads Python, JavaScript and TypeScript; "
            f"other languages are not read yet{hint}"
        )
    log.info("parsed %d modules, %d classes, %d functions", len(modules), len(classes), len(funcs))

    resolver = Resolver(modules, classes, funcs)
    calls: dict[tuple[str, str], dict] = {}
    instantiates: set[tuple[str, str]] = set()
    for f in funcs.values():
        for dotted, _line in f.calls:
            for target, how in resolver.resolve_call(f, dotted):
                if target == f.id:
                    continue
                if target in classes:
                    instantiates.add((f.id, target))
                    continue
                edge = calls.setdefault((f.id, target), {"how": how, "count": 0})
                edge["count"] += 1
                if EDGE_WEIGHT[how] > EDGE_WEIGHT[edge["how"]]:
                    edge["how"] = how
    log.info("resolved %d call edges", len(calls))

    commits = gitlog.mine(repo, max_commits=max_commits)
    head = gitlog.head_info(repo)
    log.info("read %d commits of history", len(commits))

    # Build next to the target and swap it in at the end, so a reader never opens half a graph.
    tmp = store_path[: -len(".rl")] + ".partial.rl"
    _remove(tmp)
    try:
        stats = _build(tmp, repo, modules, classes, funcs, calls, instantiates, resolver, commits, head)
        stats["Decision"] = _replay_decisions(tmp, store_path)
        stats["breakages"] = _replay_breaks(tmp, store_path)
    except BaseException:
        _remove(tmp)
        raise
    if os.path.isdir(store_path):
        shutil.rmtree(store_path)
    os.replace(tmp, store_path)
    stats["seconds"] = round(time.monotonic() - started, 1)
    log.info("wrote %s in %.1fs", store_path, stats["seconds"])
    return stats


def _replay_decisions(tmp: str, store_path: str) -> int:
    """Decisions live in a journal next to the store, so a rebuild keeps every one of them."""
    entries = decisions.read_journal(decisions.journal_path(store_path))
    if not entries:
        return 0
    with Store(tmp, read_only=False) as db:
        added = decisions.write_to_graph(db, entries)
    log.info("replayed %d decisions from %s", added, decisions.journal_path(store_path))
    return added


def _replay_breaks(tmp: str, store_path: str) -> int:
    entries = journal.read(breaks.journal_path(store_path))
    if not entries:
        return 0
    with Store(tmp, read_only=False) as db:
        return breaks.write_to_graph(db, entries)


def _write_owners(db: Store, repo: str, modules) -> None:
    path = owners.find(repo)
    if path is None:
        return
    with open(path, encoding="utf-8", errors="replace") as fh:
        rules = owners.parse(fh.read())
    rows = []
    for m in modules.values():
        handles, rule = owners.owners_of(m.path, rules)
        rows.extend({"handle": h, "path": m.path, "rule": rule.pattern, "line": rule.line} for h in handles)
    db.run_batched(
        "UNWIND $rows AS row CREATE (:Owner {handle: row.handle})",
        ({"handle": h} for h in sorted({r["handle"] for r in rows})),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (o:Owner {handle: row.handle}), (f:File {path: row.path}) "
        "CREATE (o)-[:OWNS {rule: row.rule, line: row.line}]->(f)",
        rows,
    )
    log.info("read %d ownership rules from %s", len(rules), os.path.relpath(path, repo))


def _build(path, repo, modules, classes, funcs, calls, instantiates, resolver, commits, head) -> dict:
    with Store(path, read_only=False) as db:
        db.create_schema()
        with db.transaction(commit_every=BUILD_COMMIT_ROWS):
            _write_code(db, modules, classes, funcs, calls, instantiates, resolver)
            _write_history(db, commits, modules, funcs, classes, head.get("url", ""))
            _write_owners(db, repo, modules)
        with db.transaction(commit_every=BUILD_COMMIT_ROWS):
            _derive(db, modules, funcs, calls)
            db.run(
                "CREATE (r:Repo {name: $name, url: $url, head: $head, head_ts: $head_ts, "
                "ingested_at: $now, commits_read: $n, schema_version: $v, embedding_dim: $dim, js_test: $js})",
                {
                    "name": os.path.basename(repo),
                    "url": head.get("url", ""),
                    "head": head.get("head", ""),
                    "head_ts": head.get("head_ts", int(time.time())),
                    "now": int(time.time()),
                    "n": len(commits),
                    "v": SCHEMA_VERSION,
                    "dim": DIM,
                    "js": js_test_command(repo),
                },
            )
        return _stats(db)


def js_test_command(repo: str) -> str:
    """How this project runs its JavaScript tests, from package.json; empty when unknown."""
    try:
        with open(os.path.join(repo, "package.json"), encoding="utf-8") as fh:
            pkg = json.load(fh)
    except (OSError, ValueError):
        return ""
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})} if isinstance(pkg, dict) else {}
    script = str((pkg.get("scripts") or {}).get("test", "")) if isinstance(pkg, dict) else ""
    tools = (("vitest", "npx vitest run"), ("jest", "npx jest"), ("mocha", "npx mocha"), ("ava", "npx ava"))
    for tool, command in tools:
        if tool in deps or tool in script:
            return command
    return "npm test --" if script else ""


def _remove(path: str) -> None:
    if os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def _write_code(db: Store, modules, classes, funcs, calls, instantiates, resolver) -> None:
    db.run_batched(
        "UNWIND $rows AS row CREATE (:File {path: row.path, module: row.module, loc: row.loc, "
        "is_test: row.is_test, is_package: row.is_package})",
        (
            {"path": m.path, "module": m.name, "loc": m.loc, "is_test": m.is_test, "is_package": m.is_package}
            for m in modules.values()
        ),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (f:File {path: row.path}) "
        "CREATE (f)-[:DEFINES]->(:Class {id: row.id, name: row.name, path: row.path, "
        "lineno: row.lineno, end_lineno: row.end_lineno})",
        (
            {"id": k.id, "name": k.name, "path": k.path, "lineno": k.lineno, "end_lineno": k.end_lineno}
            for k in classes.values()
        ),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (f:File {path: row.path}) "
        "CREATE (f)-[:DEFINES]->(fn:Function {id: row.id, name: row.name, qualname: row.qualname, "
        "module: row.module, path: row.path, kind: row.kind, lineno: row.lineno, end_lineno: row.end_lineno, "
        "loc: row.end_lineno - row.lineno + 1, is_test: row.is_test, in_tests: row.in_tests, doc: row.doc, "
        "signature: row.signature}) "
        f"SET fn.embedding = vector(row.embedding, {DIM}, FLOAT32)",
        (
            {
                "id": f.id,
                "name": f.name,
                "qualname": f.qualname,
                "module": f.module,
                "path": f.path,
                "kind": f.kind,
                "lineno": f.lineno,
                "end_lineno": f.end_lineno,
                "is_test": f.is_test,
                "in_tests": modules[f.module].is_test,
                "doc": f.doc,
                "signature": f.signature,
                "embedding": embed(function_text(f.name, f.qualname, f.path, f.doc)),
            }
            for f in funcs.values()
        ),
        size=200,
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (c:Class {id: row.cls}), (fn:Function {id: row.fn}) CREATE (c)-[:HAS_METHOD]->(fn)",
        ({"cls": f.cls, "fn": f.id} for f in funcs.values() if f.cls),
    )
    inherits = [{"a": cid, "b": base} for cid in classes for base in resolver.bases_of(cid)]
    db.run_batched(
        "UNWIND $rows AS row MATCH (a:Class {id: row.a}), (b:Class {id: row.b}) CREATE (a)-[:INHERITS]->(b)",
        inherits,
    )
    imports = []
    for m in modules.values():
        targets = set()
        for name in m.import_modules:
            hit = name if name in modules else resolver.lookup_dotted(name)
            if hit in modules and hit != m.name:
                targets.add(modules[hit].path)
        imports.extend({"a": m.path, "b": t} for t in sorted(targets))
    db.run_batched(
        "UNWIND $rows AS row MATCH (a:File {path: row.a}), (b:File {path: row.b}) CREATE (a)-[:IMPORTS]->(b)",
        imports,
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (a:Function {id: row.a}), (b:Function {id: row.b}) "
        "CREATE (a)-[:CALLS {how: row.how, count: row.count, weight: row.weight}]->(b)",
        (
            {"a": a, "b": b, "how": e["how"], "count": e["count"], "weight": EDGE_WEIGHT[e["how"]]}
            for (a, b), e in calls.items()
        ),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (a:Function {id: row.a}), (b:Class {id: row.b}) CREATE (a)-[:INSTANTIATES]->(b)",
        ({"a": a, "b": b} for a, b in instantiates),
    )


def _current_path(path: str, known: set[str], cache: dict[str, str | None]) -> str | None:
    """Map a historical path onto a file that exists today (handles moves into ``src/``)."""
    if path in cache:
        return cache[path]
    hit = path if path in known else None
    if hit is None:
        tails = [k for k in known if k.endswith("/" + path) or path.endswith("/" + k)]
        hit = tails[0] if len(tails) == 1 else None
    cache[path] = hit
    return hit


def _write_history(db: Store, commits: list[gitlog.Commit], modules, funcs, classes, url: str) -> None:
    if not commits:
        log.warning("no git history found; ownership and co-change signals will be empty")
        return
    known_files = {m.path for m in modules.values()}
    by_path_qual = {(f.path, f.qualname): f.id for f in funcs.values()}
    by_path_qual.update({(k.path, k.name): k.id for k in classes.values()})
    path_cache: dict[str, str | None] = {}

    people: dict[str, str] = {}
    for c in commits:
        people.setdefault(person_id(c.email, c.author), c.author)
    db.run_batched(
        "UNWIND $rows AS row CREATE (:Person {id: row.id, name: row.name})",
        ({"id": k, "name": v} for k, v in people.items()),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (p:Person {id: row.person}) "
        "CREATE (p)-[:AUTHORED]->(:Commit {sha: row.sha, short: row.short, subject: row.subject, "
        "ts: row.ts, is_fix: row.is_fix})",
        (
            {
                "sha": c.sha,
                "short": c.sha[:9],
                "subject": c.subject[:200],
                "ts": c.ts,
                "is_fix": c.fixes,
                "person": person_id(c.email, c.author),
            }
            for c in commits
        ),
    )
    issues = sorted({n for c in commits for n in c.issues})
    base = _issue_base(url)
    db.run_batched(
        "UNWIND $rows AS row CREATE (:Issue {number: row.n, url: row.url})",
        ({"n": n, "url": f"{base}/{n}" if base else ""} for n in issues),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (c:Commit {sha: row.sha}), (i:Issue {number: row.n}) CREATE (c)-[:REFERENCES]->(i)",
        ({"sha": c.sha, "n": n} for c in commits for n in c.issues),
    )

    changed, modified = [], []
    pair_counts: Counter[tuple[str, str]] = Counter()
    file_commits: Counter[str] = Counter()
    for c in commits:
        paths = sorted({p for p in (_current_path(p, known_files, path_cache) for p in c.files) if p})
        for p in paths:
            a, d = next((v for k, v in c.files.items() if _current_path(k, known_files, path_cache) == p), (0, 0))
            changed.append({"sha": c.sha, "path": p, "added": a, "deleted": d})
            file_commits[p] += 1
        if 1 < len(paths) <= MAX_FILES_PER_COMMIT_FOR_COUPLING:
            pair_counts.update(combinations(paths, 2))
        for (path, qual), lines in c.functions.items():
            cur = _current_path(path, known_files, path_cache)
            target = by_path_qual.get((cur, qual)) if cur else None
            if target:
                modified.append({"sha": c.sha, "id": target, "lines": lines})
    db.run_batched(
        "UNWIND $rows AS row MATCH (c:Commit {sha: row.sha}), (f:File {path: row.path}) "
        "CREATE (c)-[:CHANGED {added: row.added, deleted: row.deleted}]->(f)",
        changed,
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (c:Commit {sha: row.sha}), (f:Function {id: row.id}) "
        "CREATE (c)-[:MODIFIED {lines: row.lines}]->(f)",
        (r for r in modified if r["id"] in funcs),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (c:Commit {sha: row.sha}), (k:Class {id: row.id}) "
        "CREATE (c)-[:MODIFIED {lines: row.lines}]->(k)",
        (r for r in modified if r["id"] in classes),
    )
    db.run_batched(
        "UNWIND $rows AS row MATCH (a:File {path: row.a}), (b:File {path: row.b}) "
        "CREATE (a)-[:CO_CHANGES_WITH {commits: row.n, confidence: row.conf}]->(b)",
        _coupling(pair_counts, file_commits),
    )


def _coupling(pairs: Counter, totals: Counter) -> Iterable[dict]:
    """Directed association rules a -> b with confidence P(b changes | a changes)."""
    for (a, b), n in pairs.items():
        if n < MIN_CO_CHANGES:
            continue
        for x, y in ((a, b), (b, a)):
            conf = n / totals[x]
            if conf >= 0.2:
                yield {"a": x, "b": y, "n": n, "conf": round(conf, 3)}


def _issue_base(url: str) -> str:
    url = url.strip()
    if url.startswith("git@github.com:"):
        url = "https://github.com/" + url.split(":", 1)[1]
    if url.startswith("https://github.com/"):
        return url.removesuffix(".git").rstrip("/") + "/issues"
    return ""


def _exercises(modules, funcs, calls) -> Iterator[dict]:
    """Which tests exercise a function, and how directly.

    The chain may pass through test helpers; only the shortest one is kept. A
    breadth-first walk per test is done here rather than as a variable-length
    match, which on a suite the size of Django's would enumerate every path.
    Rows are yielded, not collected: VS Code has 3.4 million of them.
    """
    out: dict[str, list[str]] = {}
    for a, b in calls:
        out.setdefault(a, []).append(b)
    in_tests = {f.id: modules[f.module].is_test for f in funcs.values()}
    for t in sorted(f.id for f in funcs.values() if f.is_test):
        seen = {t}
        frontier = [t]
        for depth in range(1, TEST_REACH_DEPTH + 1):
            nxt = []
            for a in frontier:
                for b in out.get(a, ()):
                    if b in seen:
                        continue
                    seen.add(b)
                    nxt.append(b)
                    if not in_tests.get(b, True):
                        yield {"t": t, "f": b, "depth": depth}
            frontier = nxt
            if not frontier:
                break


def _derive(db: Store, modules, funcs, calls) -> None:
    """Materialise edges and counts that every query needs, so reads stay one or two hops."""
    step = time.monotonic()
    tests: dict[str, int] = {}  # how many tests reach each function, counted on the way past

    def counted(rows):
        for row in rows:
            tests[row["f"]] = tests.get(row["f"], 0) + 1
            yield row

    linked = db.run_batched(
        "UNWIND $rows AS row MATCH (t:Function {id: row.t}), (f:Function {id: row.f}) "
        "CREATE (t)-[:EXERCISES {depth: row.depth}]->(f)",
        counted(_exercises(modules, funcs, calls)),
    )
    log.debug("linked %d tests to the code they reach (%.1fs)", linked, time.monotonic() - step)
    step = time.monotonic()
    # Expertise: how often each person changed a function, and when they last did.
    db.run(
        "MATCH (p:Person)-[:AUTHORED]->(c:Commit)-[m:MODIFIED]->(f:Function) "
        "WITH p, f, count(c) AS commits, sum(m.lines) AS lines, max(c.ts) AS last_ts "
        "CREATE (p)-[:KNOWS {commits: commits, lines: lines, last_ts: last_ts}]->(f)"
    )
    db.run(
        "MATCH (f:Function) OPTIONAL MATCH (c:Commit)-[:MODIFIED]->(f) "
        "WITH f, count(c) AS churn, sum(CASE WHEN c.is_fix THEN 1 ELSE 0 END) AS fixes "
        "SET f.churn = churn, f.fix_commits = fixes"
    )
    log.debug("counted expertise and churn (%.1fs)", time.monotonic() - step)
    step = time.monotonic()
    # Callers outside the tests, and tests that reach each function. Counted here
    # from the edges already in memory instead of re-reading them from the store.
    in_tests = {f.id: modules[f.module].is_test for f in funcs.values()}
    callers: dict[str, set[str]] = {f: set() for f in funcs}
    for a, b in calls:
        if not in_tests.get(a, True) and b in callers:
            callers[b].add(a)
    db.run_batched(
        "UNWIND $rows AS row MATCH (f:Function {id: row.id}) SET f.fan_in = row.fan_in, f.test_count = row.tests",
        (
            {"id": fid, "fan_in": len(callers[fid]), "tests": None if in_tests[fid] else tests.get(fid, 0)}
            for fid in funcs
        ),
    )
    log.debug("counted callers and tests (%.1fs)", time.monotonic() - step)


def _stats(db: Store) -> dict:
    out = {}
    for label in ("File", "Class", "Function", "Commit", "Person", "Issue", "Owner"):
        out[label] = db.one(f"MATCH (n:{label}) RETURN count(n) AS n")["n"]
    for rel in ("CALLS", "EXERCISES", "MODIFIED", "CO_CHANGES_WITH", "KNOWS", "OWNS"):
        out[rel] = db.one(f"MATCH ()-[r:{rel}]->() RETURN count(r) AS n")["n"]
    return out
