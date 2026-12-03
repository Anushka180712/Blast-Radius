"""Decision memory: why a piece of code is the way it is.

A decision is a short note that a person or a coding agent attaches to the code it
explains: "``term_len`` strips ANSI codes before measuring because coloured help
text wrapped too early (#2148)". Impact reports show the notes on the code being
changed, so nobody undoes a deliberate choice without reading why it was made.

Decisions are kept in two places on purpose:

* the **journal**, a JSON Lines file next to the store (``name.decisions.jsonl``).
  It is plain text, append-only and meant to be committed, so decisions are reviewed
  like code and survive every rebuild of the graph;
* the **graph**, as ``(:Decision)-[:ABOUT]->(:Function)`` with a text embedding,
  which is what reports and searches read.

Writing to the graph needs the store to be free. When another process holds it open
the note is still saved to the journal, and ``blast sync`` (or the next ``blast
ingest``) brings it into the graph.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field

import relate

from .embed import DIM, embed
from .store import Store, StoreError

log = logging.getLogger(__name__)

DECISION_INDEX = "decision_text"
MAX_TEXT = 2000

INDEX_STATEMENT = (
    f"CREATE VECTOR INDEX {DECISION_INDEX} IF NOT EXISTS FOR (n:Decision) ON (n.embedding) "
    f"OPTIONS {{indexConfig: {{`vector.dimensions`: {DIM}, `vector.similarity_function`: 'cosine'}}}}"
)


@dataclass
class Decision:
    text: str
    targets: list[str]
    author: str = ""
    commit: str = ""
    ts: int = field(default_factory=lambda: int(time.time()))
    id: str = ""

    def __post_init__(self) -> None:
        self.text = " ".join(self.text.split())
        if not self.text:
            raise ValueError("a decision needs some text")
        if len(self.text) > MAX_TEXT:
            raise ValueError(f"keep a decision under {MAX_TEXT} characters; link to a longer document instead")
        if not self.targets:
            raise ValueError("a decision must be about at least one function or class")
        self.author = self.author.strip()[:100]
        self.commit = self.commit.strip()[:40]
        if not self.id:
            seed = f"{self.ts}\n{self.text}\n{','.join(sorted(self.targets))}"
            self.id = hashlib.sha1(seed.encode()).hexdigest()[:12]


def journal_path(store_path: str) -> str:
    """``data/click.rl`` keeps its decisions in ``data/click.decisions.jsonl``."""
    base = store_path[: -len(".rl")] if store_path.endswith(".rl") else store_path
    return base + ".decisions.jsonl"


def read_journal(path: str) -> list[Decision]:
    if not os.path.exists(path):
        return []
    out: list[Decision] = []
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                out.append(
                    Decision(
                        text=raw["text"],
                        targets=list(raw["targets"]),
                        author=raw.get("author", ""),
                        commit=raw.get("commit", ""),
                        ts=int(raw["ts"]),
                        id=raw.get("id", ""),
                    )
                )
            except (ValueError, KeyError, TypeError) as exc:
                log.warning("%s line %d is not a valid decision and was skipped: %s", path, n, exc)
    return out


def append_journal(path: str, decision: Decision) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(decision), ensure_ascii=False, sort_keys=True) + "\n")


def write_to_graph(db: Store, decisions: list[Decision]) -> int:
    """Add decisions the graph does not have yet. Returns how many were added."""
    if not decisions:
        return 0
    db.run(INDEX_STATEMENT)
    have = {r["id"] for r in db.rows("MATCH (d:Decision) RETURN d.id AS id")}
    fresh = [d for d in decisions if d.id not in have]
    if not fresh:
        return 0
    with db.transaction():
        db.run_batched(
            "UNWIND $rows AS row CREATE (d:Decision {id: row.id, text: row.text, author: row.author, "
            "commit: row.commit, ts: row.ts, targets: row.targets}) "
            f"SET d.embedding = vector(row.embedding, {DIM}, FLOAT32)",
            ({**asdict(d), "embedding": embed(d.text)} for d in fresh),
        )
        # Attach to the code by id; if the code moved, fall back to a unique qualified name.
        db.run_batched(
            "UNWIND $rows AS row MATCH (d:Decision {id: row.id}) "
            "MATCH (n) WHERE (n:Function OR n:Class) AND n.id = row.target "
            "CREATE (d)-[:ABOUT]->(n)",
            ({"id": d.id, "target": t} for d in fresh for t in d.targets),
        )
        for d in fresh:
            linked = db.one("MATCH (:Decision {id: $id})-[:ABOUT]->(n) RETURN count(n) AS n", {"id": d.id})["n"]
            if linked:
                continue
            for t in d.targets:
                qual = t.split(":", 1)[-1]
                hits = db.rows(
                    "MATCH (n:Function {qualname: $q}) WHERE n.in_tests = false RETURN n.id AS id", {"q": qual}
                )
                if len(hits) == 1:
                    db.run(
                        "MATCH (d:Decision {id: $id}), (n:Function {id: $fn}) CREATE (d)-[:ABOUT]->(n)",
                        {"id": d.id, "fn": hits[0]["id"]},
                    )
                else:
                    log.warning("decision %s is about %s, which is no longer in the code", d.id, t)
        for d in fresh:
            if len(d.commit) < 7:
                continue
            hit = db.one("MATCH (c:Commit) WHERE c.sha STARTS WITH $p RETURN c.sha AS sha LIMIT 2", {"p": d.commit})
            if hit:
                db.run(
                    "MATCH (d:Decision {id: $id}), (c:Commit {sha: $sha}) CREATE (d)-[:EXPLAINS]->(c)",
                    {"id": d.id, "sha": hit["sha"]},
                )
    return len(fresh)


def record(store_path: str, decision: Decision) -> dict:
    """Save a decision to the journal, then to the graph if the store can be written now."""
    append_journal(journal_path(store_path), decision)
    try:
        with Store(store_path, read_only=False) as db:
            db.meta()
            write_to_graph(db, [decision])
        in_graph = True
    except (StoreError, relate.OperationalError) as exc:
        if "locked" not in str(exc):
            raise
        log.info("the store is open elsewhere; %s waits in the journal", decision.id)
        in_graph = False
    return {"id": decision.id, "journal": journal_path(store_path), "in_graph": in_graph}


def sync(store_path: str) -> dict:
    """Bring every journal entry into the graph."""
    entries = read_journal(journal_path(store_path))
    with Store(store_path, read_only=False) as db:
        db.meta()
        added = write_to_graph(db, entries)
    return {"journal": journal_path(store_path), "entries": len(entries), "added": added}


def pending(db: Store) -> int:
    """How many journal entries the graph has not seen yet."""
    entries = read_journal(journal_path(db.path))
    if not entries:
        return 0
    have = {r["id"] for r in db.rows("MATCH (d:Decision) RETURN d.id AS id")}
    return sum(1 for d in entries if d.id not in have)


def about(db: Store, ids: list[str], neighbours: list[str] | None = None) -> list[dict]:
    """Decisions about the given code, then about its direct callers, newest first."""
    rows = db.rows(
        "MATCH (d:Decision)-[:ABOUT]->(n) WHERE n.id IN $ids OR n.id IN $near "
        "WITH d, collect(DISTINCT n.id) AS about, max(CASE WHEN n.id IN $ids THEN 1 ELSE 0 END) AS direct "
        "OPTIONAL MATCH (d)-[:EXPLAINS]->(c:Commit) "
        "RETURN d.id AS id, d.text AS text, d.author AS author, d.ts AS ts, d.commit AS commit, "
        "       c.subject AS commit_subject, about, direct = 1 AS direct "
        "ORDER BY direct DESC, ts DESC",
        {"ids": ids, "near": neighbours or []},
    )
    return rows


def search(db: Store, text: str, limit: int = 8) -> list[dict]:
    """Decisions whose wording is closest to ``text``."""
    if not db.one("MATCH (d:Decision) RETURN count(d) AS n")["n"]:
        return []
    return db.rows(
        "MATCH (d:Decision) "
        f"SEARCH d IN (VECTOR INDEX {DECISION_INDEX} FOR $vec LIMIT $limit) SCORE AS score "
        "OPTIONAL MATCH (d)-[:ABOUT]->(n) "
        "RETURN d.id AS id, d.text AS text, d.author AS author, d.ts AS ts, d.commit AS commit, "
        "       collect(n.id) AS about, round(score, 3) AS score ORDER BY score DESC",
        {"vec": embed(text), "limit": int(limit)},
    )


def recent(db: Store, limit: int = 5) -> list[dict]:
    return db.rows(
        "MATCH (d:Decision) OPTIONAL MATCH (d)-[:ABOUT]->(n) "
        "RETURN d.id AS id, d.text AS text, d.author AS author, d.ts AS ts, collect(n.id) AS about "
        "ORDER BY ts DESC LIMIT $limit",
        {"limit": int(limit)},
    )
