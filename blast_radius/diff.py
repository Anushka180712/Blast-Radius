"""Map an uncommitted (or ranged) git diff onto functions in the store."""

from __future__ import annotations

import os
import re
import subprocess

from .impact import Target, TargetError
from .languages import GIT_PATHSPECS, ranges_for
from .store import Store

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_SAFE_REV = re.compile(r"^[\w./~^@{}-]{1,100}$")


def changed_lines(repo: str, rev: str | None = None) -> dict[str, list[tuple[int, int]]]:
    """New-side line ranges per changed source file. ``rev`` compares the work tree to a commit."""
    if rev is not None and (not _SAFE_REV.match(rev) or rev.startswith("-")):
        raise ValueError(f"refusing unusual revision {rev!r}")
    args = ["git", "-C", repo, "diff", "-U0", "--no-color", "--no-ext-diff"]
    if rev:
        args.append(rev)
    args += ["--", *GIT_PATHSPECS]
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git diff failed")
    out: dict[str, list[tuple[int, int]]] = {}
    path = None
    for line in proc.stdout.splitlines():
        if line.startswith("+++ "):
            p = line[4:]
            path = p[2:] if p.startswith("b/") else None
        elif line.startswith("@@") and path:
            m = _HUNK.match(line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) or 1)
                out.setdefault(path, []).append((start, start + max(count, 1) - 1))
    return out


def resolve_diff(db: Store, repo: str, rev: str | None = None) -> Target:
    hunks = changed_lines(repo, rev)
    if not hunks:
        raise TargetError("empty_diff", "git reports no changed Python lines")
    ids: list[str] = []
    for path, ranges in hunks.items():
        full = os.path.join(repo, path)
        if not os.path.isfile(full):
            continue  # deleted file: nothing at HEAD to map onto
        with open(full, encoding="utf-8", errors="replace") as fh:
            spans = ranges_for(path, fh.read())
        quals = {q for (s, e, q) in spans for (lo, hi) in ranges if s <= hi and e >= lo}
        # A class is only reported when no method inside it changed.
        quals = {q for q in quals if "." in q or not any(o.startswith(q + ".") for o in quals)}
        if not quals:
            continue
        rows = db.rows(
            "MATCH (n) WHERE (n:Function OR n:Class) AND n.path = $path "
            "AND (n.qualname IN $quals OR (n:Class AND n.name IN $quals)) RETURN n.id AS id",
            {"path": path, "quals": sorted(quals)},
        )
        ids.extend(r["id"] for r in rows)
    if not ids:
        raise TargetError(
            "diff_not_in_store",
            "the changed lines are outside every function the store knows; re-run `blast ingest` if the code moved",
        )
    return Target(sorted(set(ids)), f"diff {rev or 'working tree'}", "diff")
