"""``blast backtest``: did the blast radius point at the code that later needed fixing?

For each past commit, the blast radius of what it changed is a prediction: if this change
breaks something, the trouble will show up somewhere in here. History tells us where it
did show up: in the fix commits that followed within a few weeks. This module scores the
prediction against those fixes, next to the obvious baseline of "the files you touched".

It uses today's graph to stand in for the code as it was, so functions that have since
been deleted cannot be predicted or found. Treat the numbers as an estimate of how much
the call graph and co-change history add, not as an exact accuracy.
"""

from __future__ import annotations

from collections import defaultdict

from . import impact
from .store import Store

MAX_FILES = 25  # sweeping commits (formatting, renames) say little about impact


def run(db: Store, last: int = 200, window_days: int = 30, depth: int = 3) -> dict:
    db.meta()
    path_of = {
        r["id"]: r["path"] for r in db.rows("MATCH (f:Function {in_tests: false}) RETURN f.id AS id, f.path AS path")
    }
    coupled: dict[str, set[str]] = defaultdict(set)
    for r in db.rows("MATCH (a:File)-[:CO_CHANGES_WITH]->(b:File {is_test: false}) RETURN a.path AS a, b.path AS b"):
        coupled[r["a"]].add(r["b"])
    commits = db.rows(
        "MATCH (c:Commit)-[:MODIFIED]->(f:Function {in_tests: false}) "
        "RETURN c.sha AS sha, c.short AS short, c.subject AS subject, c.ts AS ts, c.is_fix AS fix, "
        "collect(DISTINCT f.id) AS fns ORDER BY ts"
    )
    window = window_days * 86400
    fixes = [c for c in commits if c["fix"]]

    scored, examples = [], []
    totals = {"actual": 0, "radius": 0, "touched": 0, "radius_size": 0, "touched_size": 0, "chance": 0.0}
    all_files = len(set(path_of.values())) or 1
    fn_totals = {"actual": 0, "radius": 0, "touched": 0}
    candidates = [c for c in commits if len({path_of[f] for f in c["fns"]}) <= MAX_FILES]
    for c in candidates[-last:]:
        later = [f for f in fixes if c["ts"] < f["ts"] <= c["ts"] + window and f["sha"] != c["sha"]]
        if not later:
            continue
        touched_fns = set(c["fns"])
        deps = impact._dependents(db, sorted(touched_fns), [], depth)
        radius_fns = touched_fns | {d["id"] for d in deps}
        touched_files = {path_of[f] for f in touched_fns}
        radius_files = {path_of.get(f) for f in radius_fns if f in path_of} | {
            o for p in touched_files for o in coupled.get(p, ())
        }
        actual_fns = {f for x in later for f in x["fns"]}
        actual_files = {path_of[f] for f in actual_fns}

        totals["actual"] += len(actual_files)
        totals["radius"] += len(actual_files & radius_files)
        totals["touched"] += len(actual_files & touched_files)
        totals["radius_size"] += len(radius_files)
        totals["touched_size"] += len(touched_files)
        # What picking that many files at random would be expected to find.
        totals["chance"] += len(actual_files) * min(1.0, len(radius_files) / all_files)
        fn_totals["actual"] += len(actual_fns)
        fn_totals["radius"] += len(actual_fns & radius_fns)
        fn_totals["touched"] += len(actual_fns & touched_fns)
        scored.append(c["sha"])

        caught = (actual_fns & radius_fns) - touched_fns
        if caught:
            fn = sorted(caught)[0]
            fix = next(x for x in later if fn in x["fns"])
            via = next((d["via"] for d in deps if d["id"] == fn), [])
            examples.append(
                {
                    "commit": c["short"],
                    "subject": c["subject"],
                    "fix": fix["short"],
                    "fix_subject": fix["subject"],
                    "days_later": round((fix["ts"] - c["ts"]) / 86400),
                    "function": fn,
                    "via": via,
                }
            )

    n = len(scored)

    def share(hit: int, of: int) -> float | None:
        return round(hit / of, 3) if of else None

    return {
        "commits_scored": n,
        "window_days": window_days,
        "files": {
            "radius_recall": share(totals["radius"], totals["actual"]),
            "touched_recall": share(totals["touched"], totals["actual"]),
            "chance_recall": round(totals["chance"] / totals["actual"], 3) if totals["actual"] else None,
            "files_in_repo": all_files,
            "radius_size": round(totals["radius_size"] / n, 1) if n else None,
            "touched_size": round(totals["touched_size"] / n, 1) if n else None,
        },
        "functions": {
            "radius_recall": share(fn_totals["radius"], fn_totals["actual"]),
            "touched_recall": share(fn_totals["touched"], fn_totals["actual"]),
        },
        "examples": sorted(examples, key=lambda e: e["days_later"])[:5],
        "note": "today's graph stands in for the code at each commit; deleted functions are not counted",
    }
