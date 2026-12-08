"""Learning from breakage.

Static analysis says which tests *could* notice a change. Experience says which ones
*did*. When tests fail after a change, ``blast learn`` records which changed functions
were in play and which tests failed, as ``(:Function)-[:BROKE {times, last_ts}]->(:Function)``.

Later reports on the same code put those tests first in the test command, lift the
dependents those tests cover, and say so in the risk reasons. Like decisions, every
breakage is appended to a journal next to the store (``name.breaks.jsonl``) and replayed
on rebuilds, so what the team learned is not lost when the graph is rebuilt.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
import xml.etree.ElementTree as ET

from . import journal
from .store import Store

log = logging.getLogger(__name__)

MAX_FAILURES = 500


def journal_path(store_path: str) -> str:
    return journal.path_for(store_path, "breaks")


def failures_from_junit(path: str) -> list[str]:
    """Failing and erroring test cases from a JUnit XML report, as ``module.Class.test`` names."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise ValueError(f"could not read {path} as JUnit XML: {exc}") from exc
    out = []
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            name = case.get("name", "")
            classname = case.get("classname", "")
            out.append(f"{classname}.{name}" if classname else name)
    return out


_PARAMS = re.compile(r"\[.*\]$")


def resolve_tests(db: Store, names: list[str]) -> tuple[list[str], list[str]]:
    """Map test names onto test functions in the store. Returns (ids, names that did not match).

    Accepts pytest node ids (``tests/test_x.py::TestA::test_b[1]``) and JUnit names
    (``tests.test_x.TestA.test_b``).
    """
    found: list[str] = []
    missing: list[str] = []
    for raw in names[:MAX_FAILURES]:
        name = _PARAMS.sub("", raw.strip())
        candidates: list[str] = []
        if "::" in name:
            path, _, qual = name.partition("::")
            row = db.one(
                "MATCH (f:Function {path: $path, qualname: $qual}) RETURN f.id AS id",
                {"path": path, "qual": qual.replace("::", ".")},
            )
            candidates = [row["id"]] if row else []
        else:
            parts = name.split(".")
            ids = [".".join(parts[:i]) + ":" + ".".join(parts[i:]) for i in range(1, len(parts))]
            candidates = [
                r["id"] for r in db.rows("MATCH (f:Function) WHERE f.id IN $ids RETURN f.id AS id", {"ids": ids})
            ]
        if candidates:
            if candidates[0] not in found:
                found.append(candidates[0])
        else:
            missing.append(raw)
    return found, missing


def entry(changed: list[str], failed: list[str], rev: str = "") -> dict:
    ts = int(time.time())
    return {
        # Two runs can fail the same way in the same second; each one counts.
        "id": uuid.uuid4().hex[:12],
        "ts": ts,
        "changed": sorted(changed),
        "failed": sorted(failed),
        "rev": rev[:40],
    }


def write_to_graph(db: Store, entries: list[dict]) -> int:
    """Add journal entries the graph has not seen. Returns how many were added."""
    if not entries:
        return 0
    seen = set(db.one("MATCH (r:Repo) RETURN coalesce(r.breaks_seen, []) AS seen")["seen"])
    fresh = [e for e in entries if e.get("id") and e["id"] not in seen]
    if not fresh:
        return 0
    with db.transaction():
        for e in fresh:
            pairs = [{"a": a, "b": b} for a in e["changed"] for b in e["failed"] if a != b]
            db.run_batched(
                "UNWIND $rows AS row MATCH (a:Function {id: row.a}), (b:Function {id: row.b}) "
                "OPTIONAL MATCH (a)-[old:BROKE]->(b) "
                "WITH a, b, old WHERE old IS NULL "
                "CREATE (a)-[:BROKE {times: 0, last_ts: 0}]->(b)",
                pairs,
            )
            db.run_batched(
                "UNWIND $rows AS row MATCH (:Function {id: row.a})-[r:BROKE]->(:Function {id: row.b}) "
                "SET r.times = r.times + 1, r.last_ts = CASE WHEN row.ts > r.last_ts THEN row.ts ELSE r.last_ts END",
                ({**p, "ts": e["ts"]} for p in pairs),
            )
        db.run(
            "MATCH (r:Repo) SET r.breaks_seen = coalesce(r.breaks_seen, []) + $ids",
            {"ids": [e["id"] for e in fresh]},
        )
    return len(fresh)


def record(store_path: str, changed: list[str], failed: list[str], rev: str = "") -> dict:
    if not changed:
        raise ValueError("no changed functions to learn from")
    if not failed:
        raise ValueError("no failing tests to learn from")
    item = entry(changed, failed, rev)
    journal.append(journal_path(store_path), item)
    try:
        with journal.writable(store_path) as db:
            write_to_graph(db, [item])
        in_graph = True
    except journal.StoreBusy:
        in_graph = False
    return {"id": item["id"], "changed": len(changed), "failed": len(failed), "in_graph": in_graph}


def sync(db: Store, store_path: str) -> int:
    return write_to_graph(db, journal.read(journal_path(store_path)))


def pending(db: Store) -> int:
    entries = journal.read(journal_path(db.path))
    if not entries:
        return 0
    seen = set(db.one("MATCH (r:Repo) RETURN coalesce(r.breaks_seen, []) AS seen")["seen"])
    return sum(1 for e in entries if e.get("id") not in seen)


def broke_tests(db: Store, ids: list[str]) -> dict[str, dict]:
    """Tests that failed before when this code changed: test id -> {times, last_ts}."""
    # The far end is left unlabelled (BROKE only ever reaches a function): with a label, the
    # planner scans every function to join on, which takes seconds on a very large graph.
    out: dict[str, dict] = {}
    for r in db.rows(
        "MATCH (s:Function) WHERE s.id IN $ids MATCH (s)-[b:BROKE]->(t) "
        "RETURN t.id AS id, t.path AS path, t.qualname AS qualname, b.times AS times, b.last_ts AS last_ts",
        {"ids": ids},
    ):
        hit = out.setdefault(r["id"], {**r, "times": 0, "last_ts": r["last_ts"]})
        hit["times"] += r["times"] or 0
        hit["last_ts"] = max(hit["last_ts"] or 0, r["last_ts"] or 0)
    return out


def broke_dependents(db: Store, ids: list[str]) -> dict[str, int]:
    """Dependents covered by tests that broke before: function id -> number of such tests."""
    seen: dict[str, set[str]] = {}
    for r in db.rows(
        "MATCH (s:Function) WHERE s.id IN $ids MATCH (s)-[:BROKE]->(t)-[:EXERCISES]->(d) "
        "RETURN d.id AS id, t.id AS test",
        {"ids": ids},
    ):
        seen.setdefault(r["id"], set()).add(r["test"])
    return {k: len(v) for k, v in seen.items()}


def fragile(db: Store, limit: int = 10) -> list[dict]:
    """Code whose changes have broken the most tests."""
    return db.rows(
        "MATCH (s:Function)-[b:BROKE]->(t:Function) "
        "RETURN s.id AS id, s.path AS path, s.lineno AS lineno, sum(b.times) AS breaks, "
        "count(DISTINCT t) AS tests, max(b.last_ts) AS last_ts ORDER BY breaks DESC, tests DESC LIMIT $limit",
        {"limit": int(limit)},
    )
