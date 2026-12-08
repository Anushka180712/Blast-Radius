"""Write a self-contained HTML page showing one blast radius."""

from __future__ import annotations

import html
import json
import re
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
    return {
        "nodes": list(nodes.values()),
        "tests": list(tests.values()),
        "test_edges": edges,
        "people": people,
        "timeline": timeline(db, code_ids),
    }


MAX_TIMELINE = 160


def timeline(db: Store, ids: list[str]) -> list[dict]:
    """Commits that changed any function in the picture, oldest first, for the history replay."""
    rows = db.rows(
        "MATCH (p:Person)-[:AUTHORED]->(c:Commit)-[:MODIFIED]->(f:Function) WHERE f.id IN $ids "
        "RETURN c.short AS sha, c.ts AS ts, c.subject AS subject, c.is_fix AS fix, p.name AS author, "
        "collect(DISTINCT f.id) AS touched ORDER BY ts DESC LIMIT $limit",
        {"ids": ids, "limit": MAX_TIMELINE},
    )
    rows.reverse()
    return rows


MARK_SVG = (
    '<svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">'
    '<circle cx="9" cy="9" r="8" fill="none" stroke="#d9d5cb"/>'
    '<circle cx="9" cy="9" r="4.5" fill="none" stroke="#b9b3a6"/>'
    '<circle cx="9" cy="9" r="2" fill="#cf4f1c"/></svg>'
)


def asset(name: str) -> str:
    return resources.files("blast_radius").joinpath(f"assets/{name}").read_text(encoding="utf-8")


def header(live: bool, query: str = "", depth: int = 3, site: dict | None = None) -> str:
    """The page header. A static page names the store; a served page carries the search box;
    a page of a static site links home and searches the pages the site has."""
    if site is not None:
        options = "".join(f'<option value="{html.escape(name)}"></option>' for name in sorted(site["pages"]))
        return (
            f'<header class="top"><a class="mark" href="{html.escape(site["home"])}">{MARK_SVG} Blast Radius</a>'
            '<form class="search" id="site-search" role="search" autocomplete="off">'
            f'<input type="search" list="site-pages" value="{html.escape(query)}" '
            f'placeholder="Jump to one of {len(site["pages"])} functions" aria-label="Jump to a function" '
            f'spellcheck="false"><datalist id="site-pages">{options}</datalist>'
            '<button type="submit">Show</button></form>'
            '<div class="crumb" id="crumb"></div></header>'
        )
    if not live:
        return (
            f'<header class="top"><div class="mark">{MARK_SVG} Blast Radius</div>'
            '<div class="crumb" id="crumb"></div></header>'
        )
    options = "".join(
        f'<option value="{d}"{" selected" if d == depth else ""}>{d} {"hop" if d == 1 else "hops"}</option>'
        for d in range(1, 5)
    )
    return (
        f'<header class="top"><a class="mark" href="/">{MARK_SVG} Blast Radius</a>'
        '<form class="search" action="/radius" method="get" role="search" autocomplete="off">'
        f'<input type="search" name="target" value="{html.escape(query)}" '
        'placeholder="Search a function, or path.py:line" '
        'aria-label="What are you changing?" aria-autocomplete="list" aria-expanded="false" spellcheck="false">'
        f'<select name="depth" aria-label="How far to follow callers">{options}</select>'
        '<button type="submit">Show</button><ul class="hints" role="listbox" hidden></ul></form>'
        '<div class="crumb" id="crumb"></div></header>'
    )


def script_tag(source: str) -> str:
    return "<script>\n" + source.replace("</", "<\\/") + "</script>"


def embed_json(payload: dict) -> str:
    """JSON that is safe inside a script element: nothing in it can close the element early."""
    return json.dumps(payload, separators=(",", ":")).replace("</", "<\\/").replace("<!--", "<\\!--")


def render(
    db: Store, target: Target, depth: int = 3, limit: int = 40, live: bool = False, site: dict | None = None
) -> str:
    """One report page. ``site`` (from ``blast site``) maps function ids to page URLs relative to
    this page, under "links", and short names to the same URLs, under "pages", for the jump box."""
    report = analyse(db, target, depth=depth, limit=limit)
    links = site["links"] if site else None
    payload = embed_json({"report": report, "graph": build_graph(db, report), "live": live, "pages": links})
    scripts = script_tag(asset("search.js")) if live else ""
    if site:
        scripts = site_script(site["pages"])
    return fill(
        asset("view.html"),
        BASE_CSS=asset("base.css"),
        HEADER=header(live, target.label if target.kind != "diff" else "", depth, site=site),
        SCRIPTS=scripts,
        TITLE=html.escape(f"{target.label} - blast radius"),
        DATA=payload,
    )


def site_script(pages: dict[str, str]) -> str:
    """The jump box of a static site: pick a name, go to its page."""
    return (
        '<script type="application/json" id="site-map">'
        + embed_json(pages)
        + "</script>"
        + script_tag(
            "(() => {\n"
            '  const map = JSON.parse(document.getElementById("site-map").textContent);\n'
            '  const form = document.getElementById("site-search");\n'
            "  if (!form) return;\n"
            '  const input = form.querySelector("input");\n'
            "  const go = () => { const url = map[input.value.trim()]; if (url) location.href = url; };\n"
            '  input.addEventListener("change", go);\n'
            '  form.addEventListener("submit", (ev) => { ev.preventDefault(); go(); });\n'
            "})();\n"
        )
    )


_SLOT = re.compile(r"/\*\{\{(\w+)\}\}\*/null|\{\{(\w+)\}\}")


def fill(template: str, **values: str) -> str:
    """Substitute ``{{NAME}}`` slots in one pass, so inserted text is never scanned for more slots."""
    return _SLOT.sub(lambda m: values[m.group(1) or m.group(2)], template)
