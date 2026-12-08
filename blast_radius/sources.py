"""``blast open``: point Blast Radius at any repository, on disk or behind a git URL.

A local path is analysed where it is, and its store goes next to it as ``blast-radius.rl``,
like ``blast ingest .`` would. A URL is cloned once into the user's cache directory and
pulled again on later runs. Either way the store is rebuilt only when the repository's HEAD
has moved since the last build, so opening the same project twice is instant.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .store import Store, StoreError

log = logging.getLogger("blast_radius")

STORE_NAME = "blast-radius.rl"
# https://host/owner/repo(.git), ssh://..., git@host:owner/repo(.git), file:///path
_URL = re.compile(r"^(?:(?:https|ssh|file)://|git@[\w.-]+:)[^\s]+$")


@dataclass
class Source:
    repo: str  # local working tree
    store: str  # the .rl file for it
    url: str = ""  # where it was cloned from, if anywhere


def is_url(target: str) -> bool:
    return bool(_URL.match(target))


def normalise(target: str) -> str:
    """Accept what people paste: ``github.com/owner/project`` gets its https:// back."""
    target = target.strip()
    if re.match(r"^(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)/[^\s]+$", target):
        return "https://" + target.removeprefix("www.")
    return target


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "blast-radius"


def _name(url: str) -> str:
    name = re.sub(r"\.git$", "", url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]) or "repo"
    return re.sub(r"[^\w.-]", "_", name).lstrip(".-") or "repo"


def _slug(url: str) -> str:
    return f"{_name(url)}-{hashlib.sha1(url.encode()).hexdigest()[:8]}"


def _git(*args: str, cwd: str | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git {args[0]} failed")
    return proc.stdout.strip()


def locate(target: str, store: str | None = None, progress=None) -> Source:
    """Turn a path or URL into a working tree on disk, cloning or updating it if needed."""
    say = progress or (lambda _msg: None)
    target = normalise(target)
    if is_url(target):
        # The folder keeps the project's own name, which is what the explorer shows.
        where = cache_dir() / "repos" / hashlib.sha1(target.encode()).hexdigest()[:8] / _name(target)
        if (where / ".git").is_dir():
            log.info("updating %s", target)
            say(f"Updating the copy of {target}")
            try:
                _git("pull", "--ff-only", "--quiet", cwd=str(where))
            except RuntimeError as exc:
                log.warning("could not update the clone, using it as it is: %s", exc)
        else:
            log.info("cloning %s; history is needed, so this takes a moment for large projects", target)
            say(f"Cloning {target}")
            where.parent.mkdir(parents=True, exist_ok=True)
            _git("clone", "--quiet", "--", target, str(where))
        default_store = cache_dir() / "stores" / f"{_slug(target)}.rl"
        default_store.parent.mkdir(parents=True, exist_ok=True)
        return Source(str(where), store or str(default_store), target)

    if target.startswith("-"):
        raise ValueError(f"not a path or a git URL: {target}")
    repo = os.path.abspath(os.path.expanduser(target))
    if not os.path.isdir(repo):
        raise FileNotFoundError(f"{repo} is not a directory, and {target!r} does not look like a git URL")
    try:
        repo = _git("rev-parse", "--show-toplevel", cwd=repo)
    except RuntimeError as exc:
        raise ValueError(f"{repo} is not inside a git repository") from exc
    return Source(repo, store or os.path.join(repo, STORE_NAME))


def is_current(src: Source) -> bool:
    """True when the store exists and was built from the repository's current HEAD."""
    if not os.path.isfile(src.store):
        return False
    try:
        with Store(src.store) as db:
            built = db.meta().get("head", "")
    except StoreError:
        return False
    try:
        head = _git("rev-parse", "HEAD", cwd=src.repo)
    except RuntimeError:
        return False
    return bool(built) and (head.startswith(built) or built.startswith(head))


def prepare(
    target: str, store: str | None = None, rebuild: bool = False, max_commits: int = 2000, progress=None
) -> tuple[Source, dict]:
    """Make sure there is an up-to-date store for ``target``. Returns it and the build stats
    (empty when the existing store was already current). ``progress`` is called with a short
    sentence at each step."""
    from .ingest import ingest

    say = progress or (lambda _msg: None)
    src = locate(target, store, progress=say)
    if not rebuild and is_current(src):
        return src, {}
    say(f"Reading the code and up to {max_commits:,} commits of history; large projects take a minute")
    return src, ingest(src.repo, src.store, max_commits=max_commits)
