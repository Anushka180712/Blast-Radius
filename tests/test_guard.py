import io
import json

from blast_radius import claims, guard
from blast_radius.cli import main
from blast_radius.store import Store


def test_payload_shapes(repo):
    core = repo / "src/shop/core.py"
    nested = {"tool_input": {"file_path": str(core), "old_string": "return {k.lower()"}}
    edit = guard.edit_from_payload(nested)
    expected = next(i for i, ln in enumerate(core.read_text().splitlines(), 1) if "k.lower()" in ln)
    assert edit == guard.Edit(str(core), expected)
    assert guard.edit_from_payload({"path": "x.py", "line": 3}) == guard.Edit("x.py", 3)
    assert guard.edit_from_payload({"command": "ls"}) is None


def test_quiet_outside_the_store(db, repo):
    assert guard.brief(db, guard.Edit(str(repo / "README.md")), repo=str(repo)) == (0, "")
    assert guard.brief(db, guard.Edit("/elsewhere/x.py"), repo=str(repo)) == (0, "")


def test_briefing_and_blocking(scratch_store, repo):
    from blast_radius import decisions

    decisions.record(
        scratch_store, decisions.Decision("Keys are lower-cased for the payment API.", ["shop.core:normalize"])
    )
    claims.claim(scratch_store, "other-agent", ["normalize"], note="renaming")
    edit = guard.Edit(str(repo / "src/shop/core.py"), 10)
    with Store(scratch_store) as db:
        status, text = guard.brief(db, edit, repo=str(repo))
        assert status == 0
        assert "decision: Keys are lower-cased" in text
        assert "in progress: other-agent (same code, renaming)" in text
        assert "afterwards run: pytest" in text
        assert guard.brief(db, edit, repo=str(repo), block_on_claims=True)[0] == guard.BLOCK
        assert guard.brief(db, edit, repo=str(repo), block_on_claims=True, agent="other-agent")[0] == 0
        assert guard.brief(db, edit, repo=str(repo), block_above=0)[0] == guard.BLOCK


def test_cli_reads_stdin(scratch_store, repo, monkeypatch, capsys):
    from blast_radius import decisions

    decisions.record(scratch_store, decisions.Decision("Normalise on purpose.", ["shop.core:normalize"]))
    payload = {"tool_input": {"file_path": str(repo / "src/shop/core.py"), "old_string": "k.lower()"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = main(["--store", scratch_store, "guard", "--stdin", "--repo", str(repo), "--block-above", "0"])
    err = capsys.readouterr().err
    assert code == 2 and "Normalise on purpose." in err and "stopped" in err
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert main(["--store", scratch_store, "guard", "--stdin", "--repo", str(repo)]) == 0
