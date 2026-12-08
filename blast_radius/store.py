"""Thin wrapper around a Relate connection.

All statements go through Cypher parameters; no query text is ever built from
user input. Identifiers that must be interpolated (labels, index names) come
from the fixed schema below.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

import relate

from .embed import DIM

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
VECTOR_INDEX = "function_text"

SCHEMA = [
    "CREATE INDEX file_path IF NOT EXISTS FOR (n:File) ON (n.path)",
    "CREATE INDEX function_id IF NOT EXISTS FOR (n:Function) ON (n.id)",
    "CREATE INDEX function_name IF NOT EXISTS FOR (n:Function) ON (n.name)",
    "CREATE INDEX class_id IF NOT EXISTS FOR (n:Class) ON (n.id)",
    "CREATE INDEX commit_sha IF NOT EXISTS FOR (n:Commit) ON (n.sha)",
    "CREATE INDEX person_id IF NOT EXISTS FOR (n:Person) ON (n.id)",
    "CREATE INDEX issue_number IF NOT EXISTS FOR (n:Issue) ON (n.number)",
    "CREATE INDEX owner_handle IF NOT EXISTS FOR (n:Owner) ON (n.handle)",
    "CREATE INDEX decision_id IF NOT EXISTS FOR (n:Decision) ON (n.id)",
    f"CREATE VECTOR INDEX {VECTOR_INDEX} IF NOT EXISTS FOR (n:Function) ON (n.embedding) WITH [n.in_tests] "
    f"OPTIONS {{indexConfig: {{`vector.dimensions`: {DIM}, `vector.similarity_function`: 'cosine'}}}}",
]


class StoreError(RuntimeError):
    """Raised for problems a user can fix: a missing store, a stale schema, a bad path."""


class Store:
    def __init__(self, path: str, read_only: bool = True, wait: float = 0.0):
        """Open a store. ``wait`` is how long to keep trying while a writer has it locked."""
        self.path = path
        self.read_only = read_only
        if read_only and path != ":memory:" and not os.path.exists(path):
            raise StoreError(f"no store at {path}; build one with `blast ingest <repo> --store {path}`")
        deadline = time.monotonic() + wait
        delay = 0.05
        while True:
            try:
                self.conn = relate.connect(database=path, read_only=read_only)
                return
            except relate.OperationalError as exc:
                if "locked" not in str(exc) or time.monotonic() >= deadline:
                    raise StoreError(f"could not open {path}: {exc}") from exc
                time.sleep(delay)
                delay = min(delay * 2, 0.4)

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if not self.conn.closed:
            self.conn.close()

    def rows(self, query: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return [dict(r.data()) for r in self.conn.execute(query, params or {}).fetchall()]

    def one(self, query: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        out = self.rows(query, params)
        return out[0] if out else None

    def run(self, query: str, params: dict[str, Any] | None = None) -> None:
        self.conn.execute(query, params or {}).consume()

    def run_batched(self, query: str, rows: Iterable[dict[str, Any]], size: int = 500) -> int:
        """Run ``UNWIND $rows AS row ...`` in chunks. Returns the number of rows sent."""
        total = 0
        for chunk in _chunks(rows, size):
            self.run(query, {"rows": chunk})
            total += len(chunk)
            self._pending += len(chunk)
            if self._commit_every and self._pending >= self._commit_every:
                self.conn.commit()
                self._pending = 0
        return total

    _pending = 0
    _commit_every = 0

    @contextmanager
    def transaction(self, commit_every: int = 0) -> Iterator[None]:
        """One transaction, or with ``commit_every`` a run of them that commit after that many
        batched rows. Relate caps one commit at 256 MB, which a build of a very large repository
        passes; a build writes to a scratch file that is only moved into place once it is
        complete, so committing as it goes gives nothing away."""
        self.conn.autocommit = False
        self._commit_every, self._pending = commit_every, 0
        try:
            yield
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        finally:
            self.conn.autocommit = True
            self._commit_every, self._pending = 0, 0

    def create_schema(self) -> None:
        for stmt in SCHEMA:
            self.run(stmt)

    def meta(self) -> dict[str, Any]:
        row = self.one("MATCH (r:Repo) RETURN r")
        if row is None:
            raise StoreError(f"{self.path} has no repository in it; run `blast ingest` first")
        repo = row["r"]
        if repo.get("schema_version") != SCHEMA_VERSION:
            raise StoreError(
                f"{self.path} was built with schema v{repo.get('schema_version')}, this version reads "
                f"v{SCHEMA_VERSION}; rebuild it with `blast ingest`"
            )
        return repo


def _chunks(rows: Iterable[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    buf: list[dict[str, Any]] = []
    for row in rows:
        buf.append(row)
        if len(buf) >= size:
            yield buf
            buf = []
    if buf:
        yield buf
