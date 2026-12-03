"""Read a repository's CODEOWNERS file.

GitHub and GitLab use the same rules: patterns follow ``.gitignore`` syntax, each line
lists owners after the pattern, and the last matching line wins.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS", ".gitlab/CODEOWNERS")


@dataclass
class Rule:
    pattern: str
    owners: list[str]
    line: int
    regex: re.Pattern


def find(repo: str) -> str | None:
    for rel in LOCATIONS:
        path = os.path.join(repo, rel)
        if os.path.isfile(path):
            return path
    return None


def parse(text: str) -> list[Rule]:
    rules: list[Rule] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", "[")):  # blank, comment, or a GitLab section header
            continue
        line = line.split(" #", 1)[0]
        parts = line.split()
        # Owners may also be email addresses; those are left out so no address reaches the store.
        pattern, owners = parts[0], [o for o in parts[1:] if o.startswith("@")]
        rules.append(Rule(pattern, owners, n, _compile(pattern)))
    return rules


def owners_of(path: str, rules: list[Rule]) -> tuple[list[str], Rule | None]:
    """Owners for ``path`` (relative, forward slashes). An empty owner list means "explicitly unowned"."""
    hit = None
    for rule in rules:
        if rule.regex.match(path):
            hit = rule
    return (hit.owners, hit) if hit else ([], None)


def _compile(pattern: str) -> re.Pattern:
    directory = pattern.endswith("/")
    body = pattern.strip("/") if pattern != "/" else ""
    # A slash anywhere but the end ties the pattern to the repository root.
    anchored = pattern.startswith("/") or "/" in body
    out = []
    i = 0
    while i < len(body):
        if body.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif body.startswith("/**", i) and i + 3 == len(body):
            out.append("/.*")
            i += 3
        elif body.startswith("**", i):
            out.append(".*")
            i += 2
        elif body[i] == "*":
            out.append("[^/]*")
            i += 1
        elif body[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(body[i]))
            i += 1
    prefix = "^" if anchored else "^(?:.*/)?"
    suffix = "/.*$" if directory else "(?:/.*)?$"
    return re.compile(prefix + "".join(out) + suffix)
