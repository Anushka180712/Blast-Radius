import json

import pytest

from blast_radius import claims, impact
from blast_radius.cli import main
from blast_radius.mcp_server import Server
from blast_radius.store import Store


def test_overlap_kinds(scratch_store):
    first = claims.claim(scratch_store, "agent-a", ["normalize"], note="renaming keys")
    assert first["overlaps"] == [] and first["edit"] == ["shop.core:normalize"] and first["affected"] >= 3

    # parse calls normalize: agent-a's change reaches the code agent-b edits.
    second = claims.claim(scratch_store, "agent-b", ["parse"])
    assert [(o["agent"], o["kind"]) for o in second["overlaps"]] == [("agent-a", "they reach yours")]

    third = claims.claim(scratch_store, "agent-c", ["normalize"])
    kinds = {o["agent"]: o["kind"] for o in third["overlaps"]}
    assert kinds == {"agent-a": "same code", "agent-b": "you reach theirs"}
    assert third["overlaps"][0]["note"] == "renaming keys"

    # The same agent never collides with itself.
    assert claims.claim(scratch_store, "agent-a", ["normalize"])["overlaps"][0]["agent"] != "agent-a"


def test_strict_claims_refuse_and_write_nothing(scratch_store):
    claims.claim(scratch_store, "agent-a", ["normalize"])
    with pytest.raises(claims.ClaimConflict):
        claims.claim(scratch_store, "agent-b", ["normalize"], strict=True)
    with Store(scratch_store) as db:
        assert [c["agent"] for c in claims.active(db)] == ["agent-a"]


def test_release_and_expiry(scratch_store, monkeypatch):
    a = claims.claim(scratch_store, "agent-a", ["normalize"], ttl_minutes=1)
    claims.claim(scratch_store, "agent-b", ["parse"])
    assert claims.release(scratch_store, claim_id=a["id"]) == 1
    claims.claim(scratch_store, "agent-a", ["normalize"], ttl_minutes=1)
    later = claims.time.time() + 120
    monkeypatch.setattr(claims.time, "time", lambda: later)
    with Store(scratch_store) as db:
        assert [c["agent"] for c in claims.active(db)] == ["agent-b"]
    # A new claim sweeps expired ones away for good.
    claims.claim(scratch_store, "agent-c", ["monthly"])
    with Store(scratch_store) as db:
        assert db.one("MATCH (c:Claim {agent: 'agent-a'}) RETURN count(c) AS n")["n"] == 0
    assert claims.release(scratch_store, agent="agent-b") == 1


def test_reports_show_work_in_progress(scratch_store):
    claims.claim(scratch_store, "agent-a", ["parse"], note="new payload format")
    with Store(scratch_store) as db:
        report = impact.analyse(db, impact.resolve(db, "normalize"))
    assert report["claims"]["items"][0]["agent"] == "agent-a"
    assert report["risk"]["reasons"][0].startswith("being worked on right now by agent-a")


def test_cli_and_mcp(scratch_store, repo, capsys):
    assert main(["--store", scratch_store, "claim", "normalize", "--agent", "a", "-m", "keys"]) == 0
    assert "claimed normalize" in capsys.readouterr().out
    assert main(["--store", scratch_store, "claim", "normalize", "--agent", "b", "--strict"]) == 4
    assert "same code" in capsys.readouterr().err
    server = Server(scratch_store, repo=str(repo))
    reply = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "claim_blast_radius", "arguments": {"targets": ["parse"], "agent": "c"}},
        }
    )
    data = json.loads(reply["result"]["content"][0]["text"])
    assert data["overlaps"][0]["agent"] == "a"
    reply = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_claims"}})
    assert len(json.loads(reply["result"]["content"][0]["text"])) == 2
    reply = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "release_claim", "arguments": {"agent": "c"}},
        }
    )
    assert json.loads(reply["result"]["content"][0]["text"]) == {"released": 1}
    assert main(["--store", scratch_store, "claims"]) == 0
    assert " a " in capsys.readouterr().out
