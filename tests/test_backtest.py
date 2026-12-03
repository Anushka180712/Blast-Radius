import json

from blast_radius import backtest
from blast_radius.cli import main


def test_scores_commits_followed_by_fixes(db):
    r = backtest.run(db, window_days=30)
    # The first two parse fixes are each followed by another fix within the window.
    assert r["commits_scored"] == 2
    files = r["files"]
    assert files["radius_recall"] == 1.0
    assert files["touched_recall"] == 1.0
    assert 0 < files["chance_recall"] <= 1.0
    assert files["radius_size"] >= files["touched_size"]


def test_a_short_window_scores_nothing(db):
    r = backtest.run(db, window_days=0)
    assert r["commits_scored"] == 0
    assert r["files"]["radius_recall"] is None


def test_cli_text_and_json(store_path, capsys):
    assert main(["--store", store_path, "backtest"]) == 0
    out = capsys.readouterr().out
    assert "inside the blast radius" in out
    assert "by chance" in out
    assert main(["--store", store_path, "backtest", "--window", "0", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["commits_scored"] == 0
    assert main(["--store", store_path, "backtest", "--window", "0"]) == 0
    assert "nothing to score" in capsys.readouterr().out
