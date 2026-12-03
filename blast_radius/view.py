"""Write a self-contained HTML page showing one blast radius."""

from __future__ import annotations

import html
import json
from importlib import resources

from .impact import Target, analyse
from .store import Store

MAX_TESTS_DRAWN = 30


def build_graph(db: Store, report: dict) -> dict:
    """Nodes and edges for the page: the changed code, its dependents, and the tests nearest to them.

    Each dependent carries ``parent``, the next hop on its shortest path towards the
    change, so the page can draw a readable tree instead of every call edge.
    """
    nodes: dict[str, dict] = {}
    for c in report["target"]["changed"]["items"]:
        nodes[c["id"]] = {
            "id": c["id"],
            "kind": "target",
            "ring": 0,
            "path": c["path"],
            "line": c["lineno"],
            "tests": c["test_count"] or 0,
        }
    for d in report["dependents"]["items"]:
        if d["id"] in nodes:
            continue
        nodes[d["id"]] = {
            "id": d["id"],
            "kind": "dependent",
            "ring": d["depth"],
            "path": d["path"],
            "line": d["lineno"],
            "tests": d["test_count"],
            "score": d["score"],
            "parent": d["via"][1] if len(d["via"]) > 1 else None,
        }

    code_ids = list(nodes)
    tests: dict[str, dict] = {}
    edges: list[dict] = []
    for row in db.rows(
        "MATCH (t:Function)-[e:EXERCISES]->(f:Function) WHERE f.id IN $ids AND e.depth = 1 "
        "RETURN t.id AS t, t.path AS path, t.lineno AS line, f.id AS f ORDER BY t.id",
        {"ids": code_ids},
    ):
        if row["t"] not in tests:
            if len(tests) >= MAX_TESTS_DRAWN:
                continue
            tests[row["t"]] = {"id": row["t"], "kind": "test", "path": row["path"], "line": row["line"]}
        edges.append({"source": row["t"], "target": row["f"]})

    people = [
        {"name": p["name"], "knows": [fn for fn in p["knows"] if fn in nodes]} for p in report["reviewers"]["items"]
    ]
    return {"nodes": list(nodes.values()), "tests": list(tests.values()), "test_edges": edges, "people": people}


def render(db: Store, target: Target, depth: int = 3, limit: int = 40) -> str:
    report = analyse(db, target, depth=depth, limit=limit)
    payload = json.dumps({"report": report, "graph": build_graph(db, report)}, separators=(",", ":"))
    # Neutralise anything that could close the script element early.
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    template = resources.files("blast_radius").joinpath("assets/view.html").read_text(encoding="utf-8")
    return template.replace("{{TITLE}}", html.escape(f"{target.label} - blast radius")).replace(
        "/*{{DATA}}*/null", payload
    )
