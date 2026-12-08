"""Mine git history: commits, authors, touched files, touched functions, issue refs.

Function-level history is exact for the version of the file *at that commit*:
each diff hunk's new-side line range is mapped onto the function ranges of the
post-commit blob (parsed with ``ast``), so a change to ``Context.invoke`` in
2019 is attributed to ``Context.invoke`` even if the file has moved since.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from .languages import GIT_PATHSPECS, ranges_for

ISSUE_RE = re.compile(r"(?:(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?|see)\s+)?(?<![\w/])#(\d{1,6})\b", re.I)
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
SEP_C, SEP_F = "\x1e", "\x1f"


@dataclass
class Commit:
    sha: str
    author: str
    email: str
    ts: int
    subject: str
    files: dict = field(default_factory=dict)  # path -> (added, deleted)
    functions: dict = field(default_factory=dict)  # (path, qualname) -> lines changed
    issues: set = field(default_factory=set)
    fixes: bool = False


def _git(repo: str, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", repo, *args], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace"
    ).stdout


class _BlobReader:
    def __init__(self, repo: str):
        self.p = subprocess.Popen(
            ["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.cache: dict[str, list] = {}

    def ranges(self, sha: str, path: str):
        key = f"{sha}:{path}"
        if key in self.cache:
            return self.cache[key]
        self.p.stdin.write((key + "\n").encode())
        self.p.stdin.flush()
        header = self.p.stdout.readline().decode().split()
        if len(header) < 3 or header[1] == "missing":
            self.cache[key] = []
            return []
        size = int(header[2])
        data = self.p.stdout.read(size)
        self.p.stdout.read(1)
        r = ranges_for(path, data.decode("utf-8", "replace"))
        self.cache[key] = r
        return r

    def close(self):
        self.p.stdin.close()
        self.p.wait()


def _touched(ranges: list, lo: int, hi: int) -> list[str]:
    """Qualnames whose body overlaps [lo, hi]; a class counts only when none of its methods do."""
    hits = [q for (s, e, q) in ranges if s <= hi and e >= lo]
    return [q for q in hits if "." in q or not any(h.startswith(q + ".") for h in hits)]


def is_git_repo(repo: str) -> bool:
    return os.path.isdir(os.path.join(repo, ".git")) or os.path.isfile(os.path.join(repo, ".git"))


def head_info(repo: str) -> dict:
    if not is_git_repo(repo):
        return {}
    out = _git(repo, "log", "-1", f"--format=%H{SEP_F}%ct")
    sha, ts = out.strip().split(SEP_F)
    try:
        url = _git(repo, "remote", "get-url", "origin").strip()
    except subprocess.CalledProcessError:
        url = ""
    return {"head": sha, "head_ts": int(ts), "url": public_url(url)}


def public_url(url: str) -> str:
    """The remote URL without credentials, so a token in ``origin`` never reaches the store."""
    if "://" not in url:
        return url  # scp-style "git@host:path" has no place for a secret
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def mine(repo: str, max_commits: int = 2000) -> list[Commit]:
    if not is_git_repo(repo):
        return []
    fmt = f"{SEP_C}%H{SEP_F}%an{SEP_F}%ae{SEP_F}%at{SEP_F}%s"
    commits: dict[str, Commit] = {}
    order: list[str] = []
    # 1) numstat for every file
    out = _git(repo, "log", "--no-merges", f"-n{max_commits}", "--numstat", f"--format={fmt}")
    for chunk in out.split(SEP_C)[1:]:
        lines = chunk.split("\n")
        sha, an, ae, at, subj = (lines[0].split(SEP_F) + [""] * 5)[:5]
        c = Commit(sha=sha, author=an, email=ae.lower(), ts=int(at or 0), subject=subj)
        c.issues = {int(m) for m in ISSUE_RE.findall(subj)}
        c.fixes = bool(re.search(r"\b(fix|bug|regression|crash|error|broken)", subj, re.I))
        for ln in lines[1:]:
            parts = ln.split("\t")
            if len(parts) == 3:
                a, d, path = parts
                if "=>" in path:  # rename notation: keep new path
                    path = re.sub(r"\{(.*?) => (.*?)\}", r"\2", path).split(" => ")[-1].replace("//", "/")
                c.files[path] = (int(a) if a.isdigit() else 0, int(d) if d.isdigit() else 0)
        commits[sha] = c
        order.append(sha)

    # 2) -U0 patches for source files, mapped to function ranges of the post-commit blob
    out = _git(
        repo,
        "log",
        "--no-merges",
        f"-n{max_commits}",
        "-p",
        "-U0",
        "--no-color",
        f"--format={fmt}",
        "--",
        *GIT_PATHSPECS,
    )
    reader = _BlobReader(repo)
    try:
        for chunk in out.split(SEP_C)[1:]:
            lines = chunk.split("\n")
            sha = lines[0].split(SEP_F)[0]
            c = commits.get(sha)
            if c is None:
                continue
            path = None
            for ln in lines[1:]:
                if ln.startswith("+++ "):
                    p = ln[4:]
                    path = p[2:] if p.startswith("b/") else None
                elif ln.startswith("@@") and path:
                    m = HUNK_RE.match(ln)
                    if not m:
                        continue
                    start = int(m.group(1))
                    count = int(m.group(2)) if m.group(2) is not None else 1
                    lo, hi = (start, start + count - 1) if count > 0 else (start, start + 1)
                    for qualname in _touched(reader.ranges(sha, path), lo, hi):
                        key = (path, qualname)
                        c.functions[key] = c.functions.get(key, 0) + max(count, 1)
    finally:
        reader.close()
    return [commits[s] for s in order]
