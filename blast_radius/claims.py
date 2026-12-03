"""Claims: several agents (or people) working on one repository without stepping on each other.

Before editing, an agent claims what it is about to change. A claim covers the target
itself (``edit``) and its blast radius (``affected``), so two agents learn they are about to
collide even when they edit different functions, as long as one change reaches the other.

    (:Claim {id, agent, note, created, expires})-[:CLAIMS {role}]->(:Function | :Class)

Checking for overlaps and writing the claim happen in one Relate transaction, and Relate
admits one writer at a time, so two agents claiming at once cannot both miss each other.
Claims expire on their own (``ttl``); expired ones are removed whenever a new claim is made.
They are working state rather than history, so they are not journalled and a rebuild
clears them.
"""

from __future__ import annotations

import time
import uuid

from . import impact, journal
from .store import Store

DEFAULT_TTL_MINUTES = 60
MAX_TTL_MINUTES = 24 * 60
RADIUS_DEPTH = 2


class ClaimConflict(RuntimeError):
    """Raised by a strict claim when another agent is editing the same code."""

    def __init__(self, overlaps: list[dict]):
        super().__init__("another agent is already editing some of this code")
        self.overlaps = overlaps


def radius(db: Store, ids: list[str], depth: int = RADIUS_DEPTH) -> list[str]:
    """The ids a change to ``ids`` reaches: callers up to ``depth`` hops, and instantiations."""
    known = {r["id"] for r in db.rows("MATCH (c:Class) WHERE c.id IN $ids RETURN c.id AS id", {"ids": ids})}
    deps = impact._dependents(db, [i for i in ids if i not in known], [i for i in ids if i in known], depth)
    return [d["id"] for d in deps if d["id"] not in ids]


def claim(
    store_path: str,
    agent: str,
    targets: list[str],
    ttl_minutes: int = DEFAULT_TTL_MINUTES,
    note: str = "",
    strict: bool = False,
) -> dict:
    agent = agent.strip()[:80]
    if not agent:
        raise ValueError("say who is claiming, e.g. --agent refactor-bot")
    ttl = max(1, min(int(ttl_minutes), MAX_TTL_MINUTES))
    now = int(time.time())
    with journal.writable(store_path, wait=3.0) as db:
        edit: list[str] = []
        for t in targets:
            edit.extend(i for i in impact.resolve(db, t).ids if i not in edit)
        affected = radius(db, edit)
        with db.transaction():
            db.run(
                "MATCH (c:Claim) WHERE c.expires <= $now OPTIONAL MATCH (c)-[r:CLAIMS]->() DELETE r, c",
                {"now": now},
            )
            overlaps = _overlaps(db, edit, affected, exclude_agent=agent, now=now)
            if strict and any(o["kind"] == "same code" for o in overlaps):
                raise ClaimConflict(overlaps)
            cid = uuid.uuid4().hex[:10]
            db.run(
                "CREATE (:Claim {id: $id, agent: $agent, note: $note, created: $now, expires: $expires})",
                {"id": cid, "agent": agent, "note": note.strip()[:300], "now": now, "expires": now + ttl * 60},
            )
            _link(db, cid, edit, affected)
    return {
        "id": cid,
        "agent": agent,
        "expires": now + ttl * 60,
        "edit": edit,
        "affected": len(affected),
        "overlaps": overlaps,
    }


def _link(db: Store, cid: str, edit: list[str], affected: list[str]) -> None:
    rows = [{"cid": cid, "node": i, "role": "edit"} for i in edit]
    rows += [{"cid": cid, "node": i, "role": "affected"} for i in affected]
    db.run_batched(
        "UNWIND $rows AS row MATCH (c:Claim {id: row.cid}) "
        "MATCH (n) WHERE (n:Function OR n:Class) AND n.id = row.node "
        "CREATE (c)-[:CLAIMS {role: row.role}]->(n)",
        rows,
    )


def _overlaps(db: Store, edit: list[str], affected: list[str], exclude_agent: str, now: int) -> list[dict]:
    """Active claims by others that touch this change, most serious first.

    * ``same code``: both edit the same function;
    * ``they reach yours``: the code you edit is in their blast radius;
    * ``you reach theirs``: the code they edit is in your blast radius.
    """
    rows = db.rows(
        "MATCH (c:Claim)-[r:CLAIMS]->(n) WHERE c.expires > $now AND c.agent <> $agent "
        "AND (n.id IN $edit OR n.id IN $affected) "
        "RETURN c.id AS id, c.agent AS agent, c.note AS note, c.expires AS expires, "
        "       n.id AS node, r.role AS role",
        {"now": now, "agent": exclude_agent, "edit": edit, "affected": affected},
    )
    mine_edit, by_claim = set(edit), {}
    rank = {"same code": 0, "they reach yours": 1, "you reach theirs": 2}
    for r in rows:
        if r["role"] == "edit" and r["node"] in mine_edit:
            kind = "same code"
        elif r["role"] == "affected" and r["node"] in mine_edit:
            kind = "they reach yours"
        elif r["role"] == "edit":
            kind = "you reach theirs"
        else:
            continue  # both merely affect the same caller: worth knowing, not worth a warning
        o = by_claim.setdefault(
            r["id"],
            {
                "claim": r["id"],
                "agent": r["agent"],
                "note": r["note"],
                "expires": r["expires"],
                "kind": kind,
                "shared": [],
            },
        )
        if rank[kind] < rank[o["kind"]]:
            o["kind"] = kind
        if r["node"] not in o["shared"]:
            o["shared"].append(r["node"])
    return sorted(by_claim.values(), key=lambda o: (rank[o["kind"]], o["agent"]))


def release(store_path: str, claim_id: str | None = None, agent: str | None = None) -> int:
    if not claim_id and not agent:
        raise ValueError("give a claim id or an agent name")
    with journal.writable(store_path, wait=3.0) as db, db.transaction():
        rows = db.rows(
            "MATCH (c:Claim) WHERE c.id = $id OR c.agent = $agent RETURN c.id AS id",
            {"id": claim_id or "", "agent": agent or ""},
        )
        db.run(
            "MATCH (c:Claim) WHERE c.id IN $ids OPTIONAL MATCH (c)-[r:CLAIMS]->() DELETE r, c",
            {"ids": [r["id"] for r in rows]},
        )
    return len(rows)


def active(db: Store) -> list[dict]:
    return db.rows(
        "MATCH (c:Claim) WHERE c.expires > $now "
        "OPTIONAL MATCH (c)-[r:CLAIMS {role: 'edit'}]->(n) "
        "RETURN c.id AS id, c.agent AS agent, c.note AS note, c.created AS created, c.expires AS expires, "
        "       collect(n.id) AS edit ORDER BY created",
        {"now": int(time.time())},
    )


def touching(db: Store, ids: list[str], affected: list[str]) -> list[dict]:
    """Active claims that overlap a report's target or its dependents (read-only)."""
    return _overlaps(db, ids, affected, exclude_agent="", now=int(time.time()))
