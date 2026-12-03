"""A small, fully known repository with history, built fresh for the test session."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from blast_radius.ingest import ingest
from blast_radius.store import Store

ALICE = ("Alice Example", "alice@example.com")
BOB = ("Bob Example", "bob@example.com")

FILES_V1 = {
    "src/shop/__init__.py": "from .core import parse as parse\n",
    "src/shop/core.py": '''
        import json


        def parse(raw):
            """Parse a raw order payload."""
            return normalize(json.loads(raw))


        def normalize(data):
            return {k.lower(): v for k, v in data.items()}


        class Store:
            def save(self, order):
                self._write(order)

            def _write(self, order):
                raise NotImplementedError


        class FileStore(Store):
            def _write(self, order):
                return order
        ''',
    "src/shop/api.py": """
        from .core import FileStore, parse


        def handle(raw):
            order = parse(raw)
            store = FileStore()
            store.save(order)
            return order


        def checkout(ctx: "Session", raw):
            ctx.commit(raw)
            return handle(raw)


        class Session:
            def commit(self, raw):
                return raw
        """,
    "src/shop/reports.py": '''
        from shop.core import normalize


        def monthly(rows):
            """Summarise orders per month."""
            return [normalize(r) for r in rows]
        ''',
    "tests/test_api.py": """
        from shop.api import handle


        def test_handle():
            assert handle('{"A": 1}') == {"a": 1}
        """,
    "pyproject.toml": "[project]\nname = 'shop'\n",
    ".github/CODEOWNERS": "# Everything defaults to the core team.\n*  @shop/core\n/src/shop/reports.py  @carol\n",
}


def _git(repo: Path, *args: str, author=ALICE, when: int = 1_700_000_000) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": author[0],
        "GIT_AUTHOR_EMAIL": author[1],
        "GIT_COMMITTER_NAME": author[0],
        "GIT_COMMITTER_EMAIL": author[1],
        "GIT_AUTHOR_DATE": f"{when} +0000",
        "GIT_COMMITTER_DATE": f"{when} +0000",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"))


def _touch_parse(repo: Path, n: int) -> None:
    """Edit the body of ``parse`` and the test file together, as a bug fix would."""
    core = repo / "src/shop/core.py"
    core.write_text(
        re.sub(r"Parse a raw order payload[^.]*\.", f"Parse a raw order payload, take {n}.", core.read_text())
    )
    test = repo / "tests/test_api.py"
    test.write_text(test.read_text() + f"\n\n# take {n}\n")


@pytest.fixture(scope="session")
def repo(tmp_path_factory) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    root = tmp_path_factory.mktemp("shop")
    _git(root, "init", "-q", "-b", "main")
    _write(root, FILES_V1)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "Initial import", when=1_600_000_000)
    for i in range(3):
        _touch_parse(root, i)
        _git(
            root,
            "commit",
            "-q",
            "-am",
            f"Fix parsing of mixed-case keys (#{10 + i})",
            author=BOB,
            when=1_690_000_000 + i * 1000,
        )
    reports = root / "src/shop/reports.py"
    reports.write_text(reports.read_text() + "\n\ndef yearly(rows):\n    return monthly(rows)\n")
    _git(root, "commit", "-q", "-am", "Add yearly report", when=1_695_000_000)
    return root


@pytest.fixture(scope="session")
def store_path(repo: Path, tmp_path_factory) -> str:
    path = str(tmp_path_factory.mktemp("store") / "shop.rl")
    ingest(str(repo), path)
    return path


@pytest.fixture()
def scratch_store(store_path: str, tmp_path) -> str:
    """A private copy of the store, for tests that write to it."""
    path = tmp_path / "scratch.rl"
    shutil.copyfile(store_path, path)
    return str(path)


@pytest.fixture()
def db(store_path: str):
    with Store(store_path) as handle:
        yield handle
