import json
from pathlib import Path

import pytest

from blast_radius import decisions, impact
from blast_radius.ingest import ingest
from blast_radius.store import Store


def note(text="Normalise lower-cases keys because the payment API sends mixed case (#12).", **kw):
    return decisions.Decision(text=text, targets=kw.pop("targets", ["shop.core:normalize"]), **kw)


def test_record_writes_journal_and_graph(scratch_store):
    result = decisions.record(scratch_store, note(author="Alice Example", commit="HEAD"))
    assert result["in_graph"]
    lines = Path(decisions.journal_path(scratch_store)).read_text().splitlines()
    assert json.loads(lines[0])["targets"] == ["shop.core:normalize"]
    with Store(scratch_store) as db:
        rows = decisions.about(db, ["shop.core:normalize"])
        assert [r["author"] for r in rows] == ["Alice Example"] and rows[0]["direct"]
        assert decisions.pending(db) == 0


def test_reports_surface_decisions_and_raise_risk(scratch_store):
    with Store(scratch_store) as db:
        before = impact.analyse(db, impact.resolve(db, "normalize"))["risk"]["score"]
    decisions.record(scratch_store, note())
    decisions.record(scratch_store, note("parse rejects empty payloads on purpose.", targets=["shop.core:parse"]))
    with Store(scratch_store) as db:
        report = impact.analyse(db, impact.resolve(db, "normalize"))
    texts = [d["text"] for d in report["decisions"]["items"]]
    assert texts[0].startswith("Normalise lower-cases keys")
    # parse calls normalize directly, so its decision is shown too, after the direct one.
    assert any(t.startswith("parse rejects") for t in texts[1:])
    assert report["risk"]["score"] > before
    assert any("recorded decision" in r for r in report["risk"]["reasons"])


def test_search_by_meaning(scratch_store):
    decisions.record(scratch_store, note())
    decisions.record(scratch_store, note("Monthly reports round totals to cents.", targets=["shop.reports:monthly"]))
    with Store(scratch_store) as db:
        hits = decisions.search(db, "rounding money in reports")
    assert hits[0]["about"] == ["shop.reports:monthly"]


def test_locked_store_keeps_the_note_in_the_journal(scratch_store):
    with Store(scratch_store):  # another reader holds the store
        result = decisions.record(scratch_store, note())
    assert not result["in_graph"]
    with Store(scratch_store) as db:
        assert decisions.pending(db) == 1
    assert decisions.sync(scratch_store)["added"] == 1
    with Store(scratch_store) as db:
        assert decisions.pending(db) == 0


def test_rebuild_replays_the_journal(repo, tmp_path):
    store = str(tmp_path / "fresh.rl")
    decisions.append_journal(decisions.journal_path(store), note())
    decisions.append_journal(decisions.journal_path(store), note("Gone.", targets=["shop.core:removed_long_ago"]))
    stats = ingest(str(repo), store)
    assert stats["Decision"] == 2
    with Store(store) as db:
        assert len(decisions.about(db, ["shop.core:normalize"])) == 1


@pytest.mark.parametrize("bad", [{"text": "  "}, {"text": "x" * 2001}, {"targets": []}])
def test_invalid_decisions_are_refused(bad):
    with pytest.raises(ValueError):
        decisions.Decision(**{"text": "fine", "targets": ["a:b"], **bad})


def test_bad_journal_lines_are_skipped(tmp_path):
    path = tmp_path / "x.decisions.jsonl"
    path.write_text('{"text": "ok", "targets": ["a:b"], "ts": 1}\nnot json\n{"text": ""}\n')
    assert [d.text for d in decisions.read_journal(str(path))] == ["ok"]
