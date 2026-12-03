import json
import shutil

import pytest

from blast_radius import breaks, impact
from blast_radius.cli import main
from blast_radius.ingest import ingest
from blast_radius.store import Store

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="2" failures="1">
  <testcase classname="tests.test_api" name="test_handle"><failure message="boom"/></testcase>
  <testcase classname="tests.test_api" name="test_other"/>
</testsuite></testsuites>
"""


def test_junit_failures(tmp_path):
    path = tmp_path / "report.xml"
    path.write_text(JUNIT)
    assert breaks.failures_from_junit(str(path)) == ["tests.test_api.test_handle"]
    (tmp_path / "bad.xml").write_text("<nope")
    with pytest.raises(ValueError):
        breaks.failures_from_junit(str(tmp_path / "bad.xml"))


def test_resolve_test_names(db):
    found, missing = breaks.resolve_tests(
        db, ["tests/test_api.py::test_handle[case-1]", "tests.test_api.test_handle", "tests/test_api.py::nope"]
    )
    assert found == ["tests.test_api:test_handle"]
    assert missing == ["tests/test_api.py::nope"]


def test_learning_changes_later_reports(scratch_store):
    with Store(scratch_store) as db:
        before = impact.analyse(db, impact.resolve(db, "normalize"))
    breaks.record(scratch_store, ["shop.core:normalize"], ["tests.test_api:test_handle"])
    breaks.record(scratch_store, ["shop.core:normalize"], ["tests.test_api:test_handle"])
    with Store(scratch_store) as db:
        after = impact.analyse(db, impact.resolve(db, "normalize"))
        assert breaks.fragile(db)[0] == {**breaks.fragile(db)[0], "id": "shop.core:normalize", "breaks": 2}
    first = after["tests"]["items"][0]
    assert first["id"] == "tests.test_api:test_handle" and first["broke_before"] == 2
    assert after["tests"]["command"].startswith("pytest tests/test_api.py::test_handle")
    lifted = {d["id"]: d for d in after["dependents"]["items"]}
    old = {d["id"]: d for d in before["dependents"]["items"]}
    assert lifted["shop.api:handle"]["broke_before"] == 1
    assert lifted["shop.api:handle"]["score"] > old["shop.api:handle"]["score"]
    assert after["risk"]["score"] > before["risk"]["score"]
    assert any("broken 1 test before" in r for r in after["risk"]["reasons"])


def test_busy_store_and_rebuild_keep_what_was_learned(scratch_store, repo, tmp_path):
    with Store(scratch_store):
        result = breaks.record(scratch_store, ["shop.core:parse"], ["tests.test_api:test_handle"])
    assert not result["in_graph"]
    with Store(scratch_store) as db:
        assert breaks.pending(db) == 1
    fresh = str(tmp_path / "fresh.rl")
    shutil.copyfile(breaks.journal_path(scratch_store), breaks.journal_path(fresh))
    assert ingest(str(repo), fresh)["breakages"] == 1
    with Store(fresh) as db:
        assert breaks.pending(db) == 0
        assert "tests.test_api:test_handle" in breaks.broke_tests(db, ["shop.core:parse"])


def test_learn_command(repo, scratch_store, tmp_path, capsys):
    work = tmp_path / "work"
    shutil.copytree(repo, work)
    core = work / "src/shop/core.py"
    core.write_text(core.read_text().replace("k.lower()", "k.upper()"))
    report = tmp_path / "report.xml"
    report.write_text(JUNIT)
    code = main(["--store", scratch_store, "learn", "--repo", str(work), "--junit", str(report), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["changed"] == 1 and out["failed"] == 1 and out["in_graph"]
    assert main(["--store", scratch_store, "fragile"]) == 0
    assert "normalize" in capsys.readouterr().out
