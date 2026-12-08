"""``blast site``: a static snapshot of the explorer that any web host can serve.

The front page and one report per chosen function are written as plain HTML files that link
to each other with relative URLs, so the folder works from GitHub Pages, any static host, or
straight from disk. Functions without a page of their own appear as plain names. It is a
window onto a store for people who have not installed anything; the live explorer (`blast
serve`, `blast open`) answers for every function.
"""

from __future__ import annotations

import os
import re

from . import decisions, impact
from .serve import EXAMPLES, _resolves, home_page
from .store import Store
from .view import render


def _file_name(target: str) -> str:
    return re.sub(r"[^\w.-]+", "-", target.replace(":", "--")).strip("-") + ".html"


def choose(db: Store, limit: int) -> list[str]:
    """What gets a page: everything the front page links to, always, then the most
    depended-on functions until ``limit`` is reached."""
    chosen: list[str] = [x for x in EXAMPLES if _resolves(db, x)]
    chosen += [h["id"] for h in impact.hotspots(db, limit=12)]
    for d in decisions.recent(db, limit=4):
        chosen += d["about"][:1]
    rows = db.rows(
        "MATCH (f:Function {in_tests: false}) RETURN f.id AS id ORDER BY f.fan_in DESC, f.churn DESC, f.id LIMIT $n",
        {"n": limit * 2},
    )
    front = list(dict.fromkeys(chosen))
    extra = [r["id"] for r in rows if r["id"] not in front]
    return front + extra[: max(0, limit - len(front))]


def build(db: Store, out: str, limit: int = 60, depth: int = 3) -> dict:
    files: dict[str, str] = {}  # what a link may name (a short name or an id) -> page file
    names: dict[str, str] = {}  # what the jump box offers -> page file
    pages: dict[str, impact.Target] = {}  # page file -> what it reports on
    seen: dict[tuple[str, ...], str] = {}
    for t in choose(db, limit):
        target = impact.resolve(db, t)
        key = tuple(target.ids)
        name = seen.get(key) or _file_name(target.label)
        seen[key] = name
        pages.setdefault(name, target)
        files[t] = name
        if target.kind in ("function", "class") and len(target.ids) == 1:
            files.setdefault(target.ids[0], name)
        names.setdefault(target.label.split(":", 1)[-1], name)

    os.makedirs(os.path.join(out, "f"), exist_ok=True)
    inner = {"home": "../index.html", "links": files, "pages": names}
    for name, target in pages.items():
        with open(os.path.join(out, "f", name), "w", encoding="utf-8") as fh:
            fh.write(render(db, target, depth=depth, site=inner))

    outer = {
        "home": "index.html",
        "links": {k: "f/" + v for k, v in files.items()},
        "pages": {k: "f/" + v for k, v in names.items()},
    }
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(home_page(db, site=outer))
    return {"pages": len(pages), "out": out}
