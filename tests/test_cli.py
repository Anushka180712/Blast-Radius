import json

from blast_radius.cli import main


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_impact_text(capsys, store_path):
    code, out, _ = run(capsys, "--store", store_path, "impact", "normalize")
    assert code == 0
    assert out.startswith("shop.core:normalize")
    assert "Depends on it" in out and "Tests to run" in out
    assert "\033[" not in out  # no colour when not a terminal


def test_impact_json(capsys, store_path):
    code, out, _ = run(capsys, "impact", "normalize", "--json", "--store", store_path, "--limit", "2")
    data = json.loads(out)
    assert code == 0
    assert len(data["dependents"]["items"]) == 2
    assert {"target", "risk", "dependents", "tests", "blind_spots", "co_change", "reviewers", "history"} <= set(data)


def test_errors_have_exit_codes(capsys, store_path, tmp_path):
    code, _, err = run(capsys, "--store", store_path, "impact", "_write")
    assert code == 2 and "did you mean" in err
    code, out, _ = run(capsys, "--store", store_path, "impact", "_write", "--json")
    assert code == 2 and json.loads(out)["error"] == "ambiguous_target"
    code, _, err = run(capsys, "--store", str(tmp_path / "none.rl"), "hotspots")
    assert code == 1 and "blast ingest" in err


def test_find_and_hotspots(capsys, store_path):
    code, out, _ = run(capsys, "--store", store_path, "find", "monthly", "report", "--json")
    assert code == 0 and json.loads(out)[0]["id"] == "shop.reports:monthly"
    code, out, _ = run(capsys, "--store", store_path, "hotspots")
    assert code == 0 and "callers" in out


def test_view_writes_page(capsys, store_path, tmp_path):
    page = tmp_path / "out.html"
    code, out, _ = run(capsys, "--store", store_path, "view", "normalize", "-o", str(page))
    assert code == 0 and str(page) in out
    assert "shop.core:normalize" in page.read_text()


def test_ingest_command(capsys, repo, tmp_path):
    target = tmp_path / "fresh.rl"
    code, out, _ = run(capsys, "ingest", str(repo), "--store", str(target), "--json")
    stats = json.loads(out)
    assert code == 0 and target.is_file()
    assert stats["Function"] >= 10 and stats["Commit"] == 5
    assert not (tmp_path / "fresh.partial.rl").exists()


def test_env_var_selects_store(capsys, store_path, monkeypatch):
    monkeypatch.setenv("BLAST_RADIUS_STORE", store_path)
    code, out, _ = run(capsys, "impact", "parse", "--json")
    assert code == 0 and json.loads(out)["target"]["query"] == "shop.core:parse"


def test_query_is_read_only(capsys, store_path):
    code, out, _ = run(capsys, "--store", store_path, "query", "MATCH (f:File) RETURN count(f) AS n", "--json")
    assert code == 0 and json.loads(out)[0]["n"] >= 5
    code, _, err = run(capsys, "--store", store_path, "query", "CREATE (:Intruder)")
    assert code == 1 and "read-only" in err
    code, out, _ = run(
        capsys,
        "--store",
        store_path,
        "query",
        "MATCH (f:Function {name: $n}) RETURN f.id AS id",
        "--params",
        '{"n": "parse"}',
    )
    assert code == 0 and "shop.core:parse" in out


def test_ingest_requires_single_file_store(capsys, repo, tmp_path):
    code, _, err = run(capsys, "ingest", str(repo), "--store", str(tmp_path / "graph"))
    assert code == 1 and ".rl" in err


def test_max_risk_gate(capsys, store_path):
    code, out, _ = run(capsys, "--store", store_path, "impact", "normalize", "--json")
    score = json.loads(out)["risk"]["score"]
    code, _, err = run(capsys, "--store", store_path, "impact", "normalize", "--max-risk", str(max(0, score - 1)))
    assert (code, "above the limit" in err) == ((3, True) if score > 0 else (0, False))
    code, _, _ = run(capsys, "--store", store_path, "impact", "normalize", "--max-risk", "100")
    assert code == 0


def test_coupling_command(capsys, store_path):
    code, out, _ = run(capsys, "--store", store_path, "coupling", "--json")
    assert code == 0 and isinstance(json.loads(out), list)


def test_remember_and_why(capsys, scratch_store):
    code, out, _ = run(
        capsys, "--store", scratch_store, "remember", "normalize", "-m", "Keys are lower-cased for the payment API."
    )
    assert code == 0 and "saved" in out
    code, out, _ = run(capsys, "--store", scratch_store, "why", "normalize")
    assert code == 0 and "payment API" in out
    code, out, _ = run(capsys, "--store", scratch_store, "why", "--search", "payment", "--json")
    assert json.loads(out)[0]["about"] == ["shop.core:normalize"]
    code, out, _ = run(capsys, "--store", scratch_store, "impact", "normalize")
    assert "Why it is this way" in out and "If it breaks, call" in out
    code, out, _ = run(capsys, "--store", scratch_store, "sync", "--json")
    assert code == 0 and json.loads(out)["added"] == 0
