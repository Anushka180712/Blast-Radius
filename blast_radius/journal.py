"""Plain-text journals that sit next to a store, and short write access to the store.

Anything people or agents add to the graph by hand (decisions, test breakages) is first
appended to a JSON Lines journal beside the store. Journals are meant to be committed:
they are reviewed like code and replayed into the graph on every rebuild.

Relate lets one process write a store only while nobody else has it open, so writers
retry for a moment and then report the store as busy instead of waiting forever.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager

import relate

from .store import Store, StoreError

log = logging.getLogger(__name__)


class StoreBusy(StoreError):
    """Another process has the store open, so it cannot be written right now."""


def path_for(store_path: str, kind: str) -> str:
    """``data/click.rl`` keeps its decisions in ``data/click.decisions.jsonl``."""
    base = store_path[: -len(".rl")] if store_path.endswith(".rl") else store_path
    return f"{base}.{kind}.jsonl"


def read(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    out: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                log.warning("%s line %d is not valid JSON and was skipped", path, n)
                continue
            if isinstance(record, dict):
                out.append(record)
    return out


def append(path: str, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


@contextmanager
def writable(store_path: str, wait: float = 2.0) -> Iterator[Store]:
    """Open the store for writing, retrying while another process briefly holds it."""
    deadline = time.monotonic() + wait
    delay = 0.05
    while True:
        try:
            db = Store(store_path, read_only=False)
            break
        except (StoreError, relate.OperationalError) as exc:
            if "locked" not in str(exc):
                raise
            if time.monotonic() >= deadline:
                raise StoreBusy(f"{store_path} is open in another process") from exc
            time.sleep(delay)
            delay = min(delay * 2, 0.4)
    try:
        db.meta()
        yield db
    finally:
        db.close()
