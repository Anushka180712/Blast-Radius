"""Change-impact analysis over a Blast Radius store.

Four signals are read from the graph and blended into one report:

* **structure**  - who calls the changed code, transitively (``CALLS``)
* **verification** - which tests reach it, and which dependents no test reaches (``EXERCISES``)
* **history**    - which files tend to change with it although nothing imports them (``CO_CHANGES_WITH``)
* **ownership**  - who has written this code and its callers recently (``KNOWS``)

Every list is bounded and reports whether it was truncated, so the output can be
handed to an agent without blowing its context.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

from . import breaks as breakage
from . import decisions as decision_memory
from .embed import embed
from .store import VECTOR_INDEX, Store

DEPTH_DECAY = 0.6
OWNERSHIP_HALF_LIFE_DAYS = 540
MAX_DEPTH = 6

_SOURCE = r"\.(?:py|[cm]?[jt]sx?)"
_PATH_LINE = re.compile(rf"^(?P<path>[^:]+{_SOURCE}):(?P<line>\d+)$")
_PATH = re.compile(rf"^[^:]+{_SOURCE}$")


class TargetError(LookupError):
    """The target could not be resolved to code in the store.

    ``code`` is a stable machine-readable reason and ``candidates`` holds the
    closest matches, so a caller (human or agent) can retry without guessing.
    """

    def __init__(self, code: str, message: str, candidates: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.candidates = candidates or []

    def to_dict(self) -> dict:
        return {
            "error": self.code,
            "message": self.message,
            "candidates": self.candidates,
            "hint": "pass one of the candidate ids, a file path, or path:line",
        }


@dataclass
class Target:
    ids: list[str]  # function or class ids
    label: str
    kind: str  # function | class | file | diff | search


def _fn_summary(row: dict) -> dict:
    return {k: row[k] for k in ("id", "path", "lineno") if k in row}


def find(db: Store, text: str, limit: int = 10, include_tests: bool = False) -> list[dict]:
    """Rank functions by how well their names and docstrings match ``text``."""
    where = "" if include_tests else "WHERE f.in_tests = false "
    return db.rows(
        "MATCH (f:Function) "
        f"SEARCH f IN (VECTOR INDEX {VECTOR_INDEX} FOR $vec {where}LIMIT $limit) SCORE AS score "
        "RETURN f.id AS id, f.signature AS signature, f.path AS path, f.lineno AS lineno, "
        "f.doc AS doc, round(score, 3) AS score ORDER BY score DESC",
        {"vec": embed(text), "limit": int(limit)},
    )


def resolve(db: Store, query: str) -> Target:
    """Turn what a person or agent typed into concrete graph nodes.

    Accepted forms, tried in order: a full id (``pkg.mod:Class.method``), a
    ``path.py:line``, a file path, a qualified name (``Class.method``), a bare
    name. Anything else falls back to a vector search and is reported as an
    error with suggestions, never silently guessed.
    """
    query = query.strip()
    if not query:
        raise TargetError("empty_target", "no target given")

    if ":" in query and not _PATH.match(query) and not _PATH_LINE.match(query):
        hit = db.one(
            "MATCH (n) WHERE (n:Function OR n:Class) AND n.id = $id RETURN n.id AS id, labels(n) AS labels",
            {"id": query},
        )
        if hit:
            return _expand(db, hit["id"], "Class" in hit["labels"])

    m = _PATH_LINE.match(query)
    if m:
        path, line = _normalise_path(db, m["path"]), int(m["line"])
        hit = db.one(
            "MATCH (f:Function {path: $path}) WHERE f.lineno <= $line AND f.end_lineno >= $line "
            "RETURN f.id AS id ORDER BY f.end_lineno - f.lineno ASC LIMIT 1",
            {"path": path, "line": line},
        )
        if hit:
            return Target([hit["id"]], hit["id"], "function")
        raise TargetError("no_function_at_line", f"no function covers {path}:{line}")

    if _PATH.match(query):
        path = _normalise_path(db, query)
        ids = [r["id"] for r in db.rows("MATCH (f:Function {path: $path}) RETURN f.id AS id", {"path": path})]
        if ids:
            return Target(ids, path, "file")
        raise TargetError("file_not_found", f"{query} is not in the store", _file_candidates(db, query))

    rows = db.rows(
        "MATCH (n) WHERE (n:Function AND (n.qualname = $q OR n.name = $q)) OR (n:Class AND n.name = $q) "
        "RETURN n.id AS id, n.path AS path, n.lineno AS lineno, labels(n) AS labels, "
        "coalesce(n.in_tests, false) AS is_test ORDER BY is_test, id LIMIT 25",
        {"q": query},
    )
    prod = [r for r in rows if not r["is_test"]] or rows
    if len(prod) == 1:
        return _expand(db, prod[0]["id"], "Class" in prod[0]["labels"])
    if len(prod) > 1:
        raise TargetError(
            "ambiguous_target", f"'{query}' matches {len(prod)} definitions", [_fn_summary(r) for r in prod[:10]]
        )

    suggestions = find(db, query, limit=5)
    raise TargetError(
        "target_not_found",
        f"nothing named '{query}'",
        [{"id": s["id"], "path": s["path"], "lineno": s["lineno"], "score": s["score"]} for s in suggestions],
    )


def _expand(db: Store, node_id: str, is_class: bool) -> Target:
    if not is_class:
        return Target([node_id], node_id, "function")
    methods = [
        r["id"]
        for r in db.rows("MATCH (:Class {id: $id})-[:HAS_METHOD]->(m:Function) RETURN m.id AS id", {"id": node_id})
    ]
    return Target([node_id, *methods], node_id, "class")


def _normalise_path(db: Store, path: str) -> str:
    path = path.replace("\\", "/").removeprefix("./")
    if db.one("MATCH (f:File {path: $p}) RETURN f.path AS p", {"p": path}):
        return path
    rows = db.rows("MATCH (f:File) WHERE f.path ENDS WITH $tail RETURN f.path AS p", {"tail": "/" + path})
    return rows[0]["p"] if len(rows) == 1 else path


def _file_candidates(db: Store, query: str) -> list[dict]:
    stem = os.path.basename(query)[:-3]
    return db.rows("MATCH (f:File) WHERE f.path CONTAINS $s RETURN f.path AS path LIMIT 5", {"s": stem})


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


def analyse(db: Store, target: Target, depth: int = 3, limit: int = 15) -> dict[str, Any]:
    depth = max(1, min(int(depth), MAX_DEPTH))
    limit = max(1, min(int(limit), 200))
    meta = db.meta()
    seeds = target.ids
    class_ids = _class_ids(db, seeds)
    fn_seeds = [s for s in seeds if s not in class_ids]
    class_seeds = [s for s in seeds if s in class_ids]

    changed = db.rows(
        "MATCH (f:Function) WHERE f.id IN $ids RETURN f.id AS id, f.path AS path, f.lineno AS lineno, "
        "f.signature AS signature, f.fan_in AS fan_in, f.test_count AS test_count, f.churn AS churn, "
        "f.fix_commits AS fix_commits ORDER BY f.fan_in DESC",
        {"ids": fn_seeds},
    )
    dependents = _dependents(db, fn_seeds, class_seeds, depth)
    _learned_from_breakage(db, fn_seeds, dependents)
    tests = _tests(db, fn_seeds)
    blind = [d for d in dependents if d["test_count"] == 0]
    untested_changed = [c for c in changed if not c["test_count"]]
    coupling = _coupling(db, seeds)
    reviewers = _reviewers(db, fn_seeds, dependents[:25], meta["head_ts"])
    history = _history(db, seeds)
    direct_callers = [d["id"] for d in dependents if d["depth"] == 1]
    notes = decision_memory.about(db, seeds, direct_callers)
    escalation = _escalation(db, fn_seeds, sorted({c["path"] for c in changed}), dependents, blind, meta["head_ts"])
    risk = _risk(changed, dependents, blind, tests, history, coupling, [n for n in notes if n["direct"]])
    _breakage_reason(risk, tests)
    from .claims import touching  # claims builds on this module

    in_progress = touching(db, seeds, [d["id"] for d in dependents])
    if in_progress:
        agents = sorted({c["agent"] for c in in_progress})
        risk["reasons"].insert(0, f"being worked on right now by {', '.join(agents)}; see claims")

    return {
        "target": {
            "query": target.label,
            "kind": target.kind,
            "functions": len(fn_seeds),
            "changed": _bounded(changed, limit),
        },
        "repo": {"name": meta["name"], "head": meta["head"][:12]},
        "risk": risk,
        "dependents": _bounded(dependents, limit),
        "tests": {**_bounded(tests, limit), "command": _test_command(tests, meta.get("js_test") or "")},
        "blind_spots": {
            **_bounded(blind + untested_changed, limit),
            "note": "code in the blast radius that no test reaches through the call graph",
        },
        "co_change": _bounded(coupling, limit),
        "decisions": _bounded(notes, limit),
        "claims": _bounded(in_progress, limit),
        "escalation": _bounded(escalation, 5),
        "reviewers": _bounded(reviewers, min(limit, 5)),
        "history": _bounded(history, min(limit, 8)),
    }


def _class_ids(db: Store, ids: list[str]) -> set[str]:
    return {r["id"] for r in db.rows("MATCH (c:Class) WHERE c.id IN $ids RETURN c.id AS id", {"ids": ids})}


def _bounded(items: list, limit: int) -> dict:
    return {"total": len(items), "items": items[:limit], "truncated": len(items) > limit}


def _dependents(db: Store, fn_seeds: list[str], class_seeds: list[str], depth: int) -> list[dict]:
    if not fn_seeds and not class_seeds:
        return []
    # Instantiating a class counts as depending on it: treat the instantiation as a first hop.
    rows = _callers_within(db, fn_seeds, depth) if fn_seeds else []
    seen = {r["id"] for r in rows}
    if class_seeds:
        for r in db.rows(
            "MATCH (c:Function {in_tests: false})-[:INSTANTIATES]->(k:Class) WHERE k.id IN $ids "
            "RETURN c.id AS id, c.path AS path, c.lineno AS lineno, 1 AS depth, 1.0 AS confidence, "
            "c.fan_in AS fan_in, c.test_count AS test_count, [c.id, k.id] AS via",
            {"ids": class_seeds},
        ):
            if r["id"] not in seen and r["id"] not in fn_seeds:
                rows.append(r)
                seen.add(r["id"])
    for r in rows:
        # Nearer, surer, and more widely used dependents matter more.
        reach = 1.0 + min(r["fan_in"] or 0, 50) / 50
        r["score"] = round(r["confidence"] * DEPTH_DECAY ** (r["depth"] - 1) * reach, 3)
        r["test_count"] = r["test_count"] or 0
    rows.sort(key=lambda r: (-r["score"], r["depth"], r["id"]))
    return rows


def _callers_within(db: Store, seeds: list[str], depth: int) -> list[dict]:
    """Every non-test function that reaches a seed in at most ``depth`` calls.

    For each: the fewest calls it takes (``depth``), one shortest chain (``via``), and the
    surest chain within reach (``confidence``, the product of edge weights). Walked one hop
    at a time, each hop a single anchored query: a variable-length match over a graph the
    size of VS Code's spends seconds enumerating paths that are thrown away.
    """
    seed_set = set(seeds)
    nearest: dict[str, int] = {s: 0 for s in seeds}
    nxt: dict[str, str] = {}  # caller -> the callee one step nearer a seed on a shortest chain
    best: dict[str, float] = {s: 1.0 for s in seeds}  # surest chain of at most k calls so far
    in_tests: dict[str, bool] = {}
    frontier = set(seeds)
    for k in range(1, depth + 1):
        if not frontier:
            break
        edges = db.rows(
            "MATCH (c:Function)-[r:CALLS]->(t:Function) WHERE t.id IN $ids "
            "RETURN c.id AS c, t.id AS t, r.weight AS w, c.in_tests AS in_tests",
            {"ids": sorted(frontier)},
        )
        improved: dict[str, float] = {}
        for e in sorted(edges, key=lambda e: (e["c"], e["t"])):
            c, t = e["c"], e["t"]
            in_tests[c] = bool(e["in_tests"])
            conf = best[t] * (e["w"] if e["w"] is not None else 1.0)
            if conf > max(best.get(c, 0.0), improved.get(c, 0.0)):
                improved[c] = conf
            if c not in nearest:
                nearest[c], nxt[c] = k, t
        best.update(improved)
        frontier = set(improved)
    rows = [c for c in nearest if c not in seed_set and not in_tests.get(c, True)]
    if not rows:
        return []
    attrs = {
        r["id"]: r
        for r in db.rows(
            "MATCH (c:Function) WHERE c.id IN $ids "
            "RETURN c.id AS id, c.path AS path, c.lineno AS lineno, c.fan_in AS fan_in, c.test_count AS test_count",
            {"ids": rows},
        )
    }
    out = []
    for c in rows:
        via = [c]
        while via[-1] in nxt:
            via.append(nxt[via[-1]])
        out.append({**attrs[c], "depth": nearest[c], "confidence": best[c], "via": via})
    return out


def _learned_from_breakage(db: Store, fn_seeds: list[str], dependents: list[dict]) -> None:
    """Lift dependents covered by tests that failed before when this code changed."""
    hit = breakage.broke_dependents(db, fn_seeds) if fn_seeds else {}
    for d in dependents:
        d["broke_before"] = hit.get(d["id"], 0)
        if d["broke_before"]:
            d["score"] = round(d["score"] * 1.5, 3)
    if hit:
        dependents.sort(key=lambda r: (-r["score"], r["depth"], r["id"]))


def _breakage_reason(risk: dict, tests: list[dict]) -> None:
    broke = [t for t in tests if t.get("broke_before")]
    if not broke:
        return
    times = sum(t["broke_before"] for t in broke)
    risk["score"] = min(100, risk["score"] + min(12, 4 * len(broke)))
    risk["level"] = "high" if risk["score"] >= 60 else "medium" if risk["score"] >= 30 else "low"
    n = len(broke)
    count = f"{_times(times)} in all" if times > n else "each once"
    if n == 1:
        count = _times(times)
    risk["reasons"].append(
        f"changes here have broken {n} {_plural(n, 'test', 'tests')} before ({count}); they run first"
    )


def _tests(db: Store, fn_seeds: list[str]) -> list[dict]:
    if not fn_seeds:
        return []
    rows = _reachable_tests(db, fn_seeds)
    broke = breakage.broke_tests(db, fn_seeds)
    by_id = {r["id"]: r for r in rows}
    for tid, b in broke.items():
        if tid not in by_id:
            # A test that broke but no call path reaches: history knows something the graph does not.
            row = {
                "id": tid,
                "path": b["path"],
                "name": b["qualname"].split(".")[-1],
                "qualname": b["qualname"],
                "lineno": 0,
                "depth": 0,
                "covers": 0,
            }
            rows.append(row)
            by_id[tid] = row
    for r in rows:
        r["broke_before"] = broke.get(r["id"], {}).get("times", 0)
    rows.sort(key=lambda r: (-r["broke_before"], r["depth"] or 99, -r["covers"], r["id"]))
    return rows


def _reachable_tests(db: Store, fn_seeds: list[str]) -> list[dict]:
    return db.rows(
        "MATCH (t:Function)-[e:EXERCISES]->(f:Function) WHERE f.id IN $ids "
        "WITH t, min(e.depth) AS depth, count(f) AS covers "
        "RETURN t.id AS id, t.path AS path, t.name AS name, t.qualname AS qualname, t.lineno AS lineno, "
        "depth, covers ORDER BY depth, covers DESC, id",
        {"ids": fn_seeds},
    )


def _test_command(tests: list[dict], js_runner: str = "") -> str | None:
    """The narrowest command that runs these tests: pytest for Python, the project's own runner
    (from package.json) for JavaScript and TypeScript; both, joined, for a mixed project."""
    py = [t for t in tests if t["path"].endswith(".py")]
    js = [t for t in tests if not t["path"].endswith(".py")]
    parts = [c for c in (_pytest_command(py), _js_command(js, js_runner)) if c]
    return " && ".join(parts) or None


def _js_command(tests: list[dict], runner: str, max_files: int = 12) -> str | None:
    if not tests:
        return None
    learned = [t for t in tests if t.get("broke_before")]
    direct = [t for t in tests if t["depth"] == 1 and not t.get("broke_before")] or tests
    files = list(dict.fromkeys(t["path"] for t in learned + direct))[:max_files]
    return f"{runner or 'npx jest'} {' '.join(files)}"


def _pytest_command(tests: list[dict], max_ids: int = 12) -> str | None:
    if not tests:
        return None
    # Tests that broke here before come first, then the ones that call the change directly.
    learned = [t for t in tests if t.get("broke_before")]
    rest = [t for t in tests if not t.get("broke_before")]
    direct = [t for t in rest if t["depth"] == 1] or rest
    chosen = learned + direct
    if len(chosen) <= max_ids:
        first = [_node_id(t) for t in learned]
        nodes = list(dict.fromkeys(first)) + sorted({_node_id(t) for t in direct} - set(first))
    else:
        nodes = list(dict.fromkeys(t["path"] for t in chosen))
    return "pytest " + " ".join(nodes)


def _node_id(test: dict) -> str:
    return f"{test['path']}::{test['qualname'].replace('.', '::')}"


def _coupling(db: Store, seeds: list[str]) -> list[dict]:
    """Files that historically change with the target's files. ``hidden`` marks pairs with no
    import, call or test path between them: coupling static analysis cannot see."""
    return db.rows(
        "MATCH (f:File)-[:DEFINES]->(n) WHERE n.id IN $ids "
        "WITH DISTINCT f "
        "MATCH (f)-[r:CO_CHANGES_WITH]->(o:File) "
        "RETURN o.path AS path, f.path AS with_file, r.commits AS commits, r.confidence AS confidence, "
        "       o.is_test AS is_test, "
        "       NOT EXISTS { (f)-[:IMPORTS]-(o) } "
        "       AND NOT EXISTS { (f)-[:DEFINES]->(:Function)-[:CALLS|EXERCISES]-(:Function)<-[:DEFINES]-(o) } "
        "       AS hidden "
        "ORDER BY confidence DESC, commits DESC",
        {"ids": seeds},
    )


def _reviewers(db: Store, fn_seeds: list[str], dependents: list[dict], head_ts: int) -> list[dict]:
    weights = {s: 1.0 for s in fn_seeds}
    for d in dependents:
        weights.setdefault(d["id"], 0.35 * d["score"])
    if not weights:
        return []
    rows = db.rows(
        "MATCH (p:Person)-[k:KNOWS]->(f:Function) WHERE f.id IN $ids "
        "RETURN p.id AS id, p.name AS name, f.id AS fn, k.commits AS commits, k.last_ts AS last_ts",
        {"ids": list(weights)},
    )
    # A commit that touched several of these functions is still one commit.
    distinct = {
        r["id"]: r["commits"]
        for r in db.rows(
            "MATCH (p:Person)-[:AUTHORED]->(c:Commit)-[:MODIFIED]->(f:Function) WHERE f.id IN $ids "
            "RETURN p.id AS id, count(DISTINCT c) AS commits",
            {"ids": list(weights)},
        )
    }
    half_life = OWNERSHIP_HALF_LIFE_DAYS * 86400
    people: dict[str, dict] = {}
    for r in rows:
        age = max(0, head_ts - r["last_ts"])
        s = weights[r["fn"]] * r["commits"] * 0.5 ** (age / half_life)
        p = people.setdefault(
            r["id"],
            {"name": r["name"], "score": 0.0, "commits": distinct.get(r["id"], 0), "last_ts": 0, "knows": []},
        )
        p["score"] += s
        p["last_ts"] = max(p["last_ts"], r["last_ts"])
        p["knows"].append((s, r["fn"]))
    out = []
    for p in sorted(people.values(), key=lambda p: -p["score"]):
        if p["score"] < 0.01:
            continue
        p["knows"] = [fn for _, fn in sorted(p["knows"], reverse=True)[:3]]
        p["score"] = round(p["score"], 3)
        out.append(p)
    return out


ACTIVE_DAYS = 365


def _escalation(
    db: Store, fn_seeds: list[str], files: list[str], dependents: list[dict], blind: list[dict], head_ts: int
) -> list[dict]:
    """Who to contact, in order, if this change breaks something.

    1. owners named in CODEOWNERS for the changed files;
    2. people who changed this code and are still active (changed anything in the last year);
    3. if nobody is active, whoever knows it best, marked as possibly moved on;
    4. whoever knows the most exposed dependent: untested first, then the highest ranked.
    """
    steps: list[dict] = []
    seen: set[str] = set()

    def add(who: str, kind: str, why: str) -> None:
        if who.lower() in seen or len(steps) >= 5:
            return
        seen.add(who.lower())
        steps.append({"step": len(steps) + 1, "who": who, "kind": kind, "why": why})

    for row in db.rows(
        "MATCH (o:Owner)-[r:OWNS]->(f:File) WHERE f.path IN $files "
        "RETURN o.handle AS handle, collect(DISTINCT f.path) AS paths, min(r.line) AS line ORDER BY line",
        {"files": files},
    ):
        where = row["paths"][0] if len(row["paths"]) == 1 else f"{len(row['paths'])} of the changed files"
        add(row["handle"], "codeowner", f"listed in CODEOWNERS for {where}")

    if fn_seeds:
        cutoff = head_ts - ACTIVE_DAYS * 86400
        experts = db.rows(
            "MATCH (p:Person)-[k:KNOWS]->(f:Function) WHERE f.id IN $ids "
            "WITH p, sum(k.commits) AS commits, max(k.last_ts) AS last_ts "
            "OPTIONAL MATCH (p)-[:AUTHORED]->(c:Commit) "
            "RETURN p.name AS name, commits, last_ts, max(c.ts) AS active_ts "
            "ORDER BY last_ts DESC, commits DESC",
            {"ids": fn_seeds},
        )
        active = [e for e in experts if (e["active_ts"] or 0) >= cutoff]
        for e in sorted(active, key=lambda e: (-e["commits"], -e["last_ts"]))[:2]:
            add(e["name"], "expert", f"changed this code {_times(e['commits'])}, most recently {_month(e['last_ts'])}")
        if not active and experts:
            e = max(experts, key=lambda e: (e["commits"], e["last_ts"]))
            add(
                e["name"],
                "former",
                f"knows it best ({_times(e['commits'])}) but has not committed since {_month(e['active_ts'] or 0)}",
            )

    for dep in (blind or dependents)[:3]:
        row = db.one(
            "MATCH (p:Person)-[k:KNOWS]->(:Function {id: $id}) "
            "RETURN p.name AS name, k.commits AS commits ORDER BY k.last_ts DESC, k.commits DESC LIMIT 1",
            {"id": dep["id"]},
        )
        if row:
            tail = "which no test reaches" if dep["test_count"] == 0 else "which depends on this code"
            add(row["name"], "neighbour", f"knows {dep['id'].split(':', 1)[-1]}, {tail}")
            break
    return steps


def _times(n: int) -> str:
    return "once" if n == 1 else "twice" if n == 2 else f"{n} times"


def _month(ts: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%B %Y") if ts else "a long time"


def _history(db: Store, seeds: list[str]) -> list[dict]:
    return db.rows(
        "MATCH (p:Person)-[:AUTHORED]->(c:Commit)-[:MODIFIED]->(n) WHERE n.id IN $ids "
        "WITH DISTINCT c, p "
        "OPTIONAL MATCH (c)-[:REFERENCES]->(i:Issue) "
        "RETURN c.short AS sha, c.subject AS subject, c.ts AS ts, c.is_fix AS is_fix, p.name AS author, "
        "       [x IN collect(i) | {number: x.number, url: x.url}] AS refs "
        "ORDER BY ts DESC",
        {"ids": seeds},
    )


def _risk(changed, dependents, blind, tests, history, coupling, notes=()) -> dict:
    """A 0-100 score with the reasons that produced it, so it can be argued with."""
    reasons: list[str] = []
    score = 0.0
    n_dep = len(dependents)
    if n_dep:
        part = min(35.0, 8.0 * (n_dep**0.5))
        score += part
        reasons.append(f"{n_dep} functions depend on this code")
    if dependents:
        untested_share = len(blind) / len(dependents)
        if untested_share > 0:
            score += 25.0 * untested_share
            reasons.append(f"{len(blind)} of them {_plural(len(blind), 'is', 'are')} not reached by any test")
    if not tests:
        score += 20.0
        reasons.append("no test reaches the changed code")
    elif not any(t["depth"] == 1 for t in tests):
        score += 8.0
        reasons.append("only indirect tests reach the changed code")
    fixes = sum(1 for h in history if h["is_fix"])
    if history:
        share = fixes / len(history)
        if fixes >= 2 and share >= 0.3:
            score += 12.0 * share
            reasons.append(f"{fixes} of {len(history)} past changes here were fixes")
    hidden = [c for c in coupling if c["hidden"] and not c["is_test"]]
    if hidden:
        score += min(8.0, 3.0 * len(hidden))
        reasons.append(
            f"{len(hidden)} {_plural(len(hidden), 'file usually changes', 'files usually change')} "
            "alongside it with no import linking them"
        )
    if notes:
        score += min(10.0, 5.0 * len(notes))
        reasons.append(
            f"{len(notes)} recorded {_plural(len(notes), 'decision explains', 'decisions explain')} "
            "why this code is the way it is; read before changing it"
        )
    score = round(min(score, 100.0))
    level = "high" if score >= 60 else "medium" if score >= 30 else "low"
    if not reasons:
        reasons.append("nothing depends on this code and its history is quiet")
    return {"score": score, "level": level, "reasons": reasons}


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def hotspots(db: Store, limit: int = 15) -> list[dict]:
    """Functions where a change travels far and little catches it.

    exposure = callers x log2(2 + commits that touched it) / (1 + tests that reach it)
    """
    db.meta()
    return db.rows(
        "MATCH (f:Function {in_tests: false}) WHERE f.fan_in > 0 "
        "WITH f, f.fan_in * (log(2.0 + f.churn) / log(2.0)) / (1.0 + f.test_count) AS exposure "
        "RETURN f.id AS id, f.path AS path, f.lineno AS lineno, f.fan_in AS fan_in, f.churn AS churn, "
        "f.test_count AS test_count, round(exposure, 2) AS exposure "
        "ORDER BY exposure DESC LIMIT $limit",
        {"limit": int(limit)},
    )


def hidden_coupling(db: Store, limit: int = 10, min_confidence: float = 0.3) -> list[dict]:
    """File pairs that keep changing in the same commits although nothing in the code links them.

    These are the couplings a reviewer cannot find by reading imports: shared formats,
    mirrored logic, a docstring that documents another module's behaviour. ``confidence``
    is the stronger of the two directions.
    """
    db.meta()
    rows = db.rows(
        "MATCH (a:File {is_test: false})-[r:CO_CHANGES_WITH]->(b:File {is_test: false}) "
        "WHERE r.confidence >= $min "
        "AND NOT EXISTS { (a)-[:IMPORTS]-(b) } "
        "AND NOT EXISTS { (a)-[:DEFINES]->(:Function)-[:CALLS]-(:Function)<-[:DEFINES]-(b) } "
        "RETURN a.path AS a, b.path AS b, r.commits AS commits, r.confidence AS confidence",
        {"min": float(min_confidence)},
    )
    pairs: dict[tuple[str, str], dict] = {}
    for r in rows:
        a, b = sorted((r["a"], r["b"]))
        best = pairs.get((a, b))
        if best is None or r["confidence"] > best["confidence"]:
            pairs[(a, b)] = {"a": a, "b": b, "commits": r["commits"], "confidence": r["confidence"]}
    ranked = sorted(pairs.values(), key=lambda p: (-p["commits"], -p["confidence"], p["a"], p["b"]))
    return ranked[: max(1, int(limit))]


def suggest(db: Store, prefix: str, limit: int = 8) -> list[dict]:
    """Functions and classes whose name starts with ``prefix``, most widely used first."""
    prefix = prefix.strip()
    if not prefix:
        return []
    return db.rows(
        "MATCH (f:Function {in_tests: false}) "
        "WHERE toLower(f.name) STARTS WITH toLower($q) OR toLower(f.qualname) STARTS WITH toLower($q) "
        "RETURN f.id AS id, f.path AS path, f.lineno AS lineno ORDER BY f.fan_in DESC, size(f.qualname) LIMIT $limit",
        {"q": prefix, "limit": int(limit)},
    )


def summary(db: Store) -> dict:
    """Headline numbers for the store, read in one pass."""
    meta = db.meta()
    counts = db.one(
        "CALL { MATCH (f:Function {in_tests: false}) RETURN count(f) AS functions } "
        "CALL { MATCH (t:Function {is_test: true}) RETURN count(t) AS tests } "
        "CALL { MATCH (c:Commit) RETURN count(c) AS commits } "
        "CALL { MATCH (p:Person) RETURN count(p) AS people } "
        "CALL { MATCH ()-[r:CALLS]->() RETURN count(r) AS calls } "
        "CALL { MATCH (f:Function {in_tests: false}) WHERE f.fan_in > 0 AND f.test_count = 0 "
        "       RETURN count(f) AS untested_called } "
        "RETURN functions, tests, commits, people, calls, untested_called"
    )
    return {"name": meta["name"], "url": meta.get("url", ""), "head": meta["head"][:12], **(counts or {})}
