"""``blast guard``: a short briefing before an edit, for agents that run a command first.

Many coding agents can run a command before each file edit and pass the edit as JSON on
stdin. Pointed at ``blast guard --stdin``, it finds the function the edit lands in and says,
in a few lines, what an agent should know first: recorded decisions, other agents working
on the same code, how far the change reaches and which tests to run afterwards.

It stays quiet for files it does not know and for low-risk edits with nothing to say. With
``--block-above`` or ``--block-on-claims`` it exits with status 2, which agents that support
pre-edit commands treat as "do not make this edit", and the briefing becomes the reason.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass

from . import impact
from .languages import is_source
from .store import Store

BLOCK = 2


@dataclass
class Edit:
    path: str
    line: int | None = None


def edit_from_payload(payload: dict) -> Edit | None:
    """Accept ``{"tool_input": {"file_path", "old_string"}}`` and flatter shapes alike."""
    data = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else payload
    path = data.get("file_path") or data.get("path") or data.get("filename")
    if not isinstance(path, str) or not path:
        return None
    line = data.get("line")
    old = data.get("old_string") or data.get("old_str") or data.get("search")
    if not isinstance(line, int) and isinstance(old, str) and old.strip() and os.path.isfile(path):
        line = _line_of(path, old)
    return Edit(path, line if isinstance(line, int) else None)


def _line_of(path: str, snippet: str) -> int | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    at = text.find(snippet)
    return text.count("\n", 0, at) + 1 if at >= 0 else None


def brief(
    db: Store,
    edit: Edit,
    repo: str = ".",
    block_above: int | None = None,
    block_on_claims: bool = False,
    agent: str = "",
) -> tuple[int, str]:
    """Returns (exit status, text). An empty text means there is nothing worth saying."""
    full = os.path.abspath(edit.path)
    root = os.path.abspath(repo)
    if not is_source(full) or os.path.commonpath([full, root]) != root:
        return 0, ""
    rel = os.path.relpath(full, root).replace(os.sep, "/")
    query = f"{rel}:{edit.line}" if edit.line else rel
    try:
        target = impact.resolve(db, query)
    except impact.TargetError:
        return 0, ""  # new code, or a line outside any function
    report = impact.analyse(db, target, depth=2, limit=5)
    risk = report["risk"]
    notes = [n for n in report["decisions"]["items"] if n["direct"]]
    others = [c for c in report["claims"]["items"] if c["agent"] != agent]
    clashes = [c for c in others if c["kind"] == "same code"]
    blind = report["blind_spots"]

    if risk["level"] == "low" and not notes and not others:
        return 0, ""

    what = target.label.split(":", 1)[-1] if target.kind == "function" else target.label
    lines = [f"blast radius: {what}, risk {risk['score']}/100 ({risk['level']})"]
    for n in notes:
        lines.append(f"  decision: {n['text']}" + (f" ({n['author']})" if n["author"] else ""))
    for c in others:
        note = f", {c['note']}" if c["note"] else ""
        lines.append(f"  in progress: {c['agent']} ({c['kind']}{note})")
    dep = report["dependents"]
    if dep["total"]:
        names = ", ".join(d["id"].split(":", 1)[-1] for d in dep["items"][:3])
        lines.append(f"  {dep['total']} dependents, nearest {names}; {blind['total']} functions in reach have no test")
    if report["tests"]["command"]:
        lines.append(f"  afterwards run: {report['tests']['command']}")

    status = 0
    if block_on_claims and clashes:
        status = BLOCK
        lines.append(f"  stopped: {clashes[0]['agent']} is editing this code; coordinate first")
    elif block_above is not None and risk["score"] > block_above:
        status = BLOCK
        lines.append(f"  stopped: risk is above {block_above}; confirm this edit with the person you are working for")
    return status, "\n".join(lines) + "\n"


def run(store_path: str, edit: Edit | None, **options) -> int:
    if edit is None:
        return 0
    with Store(store_path, wait=2.0) as db:
        db.meta()
        status, text = brief(db, edit, **options)
    if text:
        sys.stderr.write(text)
    return status


def read_stdin() -> Edit | None:
    raw = sys.stdin.read()
    if not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    return edit_from_payload(payload) if isinstance(payload, dict) else None
