import pytest

from blast_radius import impact
from blast_radius.ingest import person_id
from blast_radius.store import Store, StoreError


def ids(block):
    return [item["id"] for item in block["items"]]


def test_store_contents(db):
    meta = db.meta()
    assert meta["name"].startswith("shop")
    assert meta["commits_read"] == 5
    people = {r["name"] for r in db.rows("MATCH (p:Person) RETURN p.name AS name")}
    assert people == {"Alice Example", "Bob Example"}
    # Addresses are never written; only a one-way key.
    assert db.one("MATCH (p:Person) WHERE p.id = $id RETURN p.id AS id", {"id": person_id("bob@example.com", "")})
    assert not db.rows(
        "MATCH (n) WHERE NOT n:Owner AND any(k IN keys(n) WHERE toString(n[k]) CONTAINS '@') RETURN n LIMIT 1"
    )
    # CODEOWNERS handles are public names like @carol; owners given as email addresses are dropped.
    assert all(r["h"].startswith("@") for r in db.rows("MATCH (o:Owner) RETURN o.handle AS h"))


@pytest.mark.parametrize(
    "query, expected",
    [
        ("shop.core:normalize", ["shop.core:normalize"]),
        ("normalize", ["shop.core:normalize"]),
        ("Store.save", ["shop.core:Store.save"]),
        ("src/shop/core.py:6", ["shop.core:parse"]),
        ("shop/core.py:6", ["shop.core:parse"]),
    ],
)
def test_resolve_forms(db, query, expected):
    assert impact.resolve(db, query).ids == expected


def test_resolve_file_and_class(db):
    assert set(impact.resolve(db, "src/shop/api.py").ids) == {
        "shop.api:handle",
        "shop.api:checkout",
        "shop.api:Session.commit",
    }
    target = impact.resolve(db, "FileStore")
    assert target.kind == "class"
    assert target.ids == ["shop.core:FileStore", "shop.core:FileStore._write"]


def test_resolve_errors_are_actionable(db):
    with pytest.raises(impact.TargetError) as err:
        impact.resolve(db, "_write")
    assert err.value.code == "ambiguous_target"
    assert {c["id"] for c in err.value.candidates} == {"shop.core:Store._write", "shop.core:FileStore._write"}

    with pytest.raises(impact.TargetError) as err:
        impact.resolve(db, "summarise monthly orders")
    assert err.value.code == "target_not_found"
    assert err.value.candidates[0]["id"] == "shop.reports:monthly"

    with pytest.raises(impact.TargetError) as err:
        impact.resolve(db, "   ")
    assert err.value.code == "empty_target"


def test_dependents_tests_and_blind_spots(db):
    report = impact.analyse(db, impact.resolve(db, "normalize"))
    deps = {d["id"]: d for d in report["dependents"]["items"]}
    assert deps["shop.core:parse"]["depth"] == 1
    assert deps["shop.reports:monthly"]["depth"] == 1
    assert deps["shop.api:handle"]["depth"] == 2
    assert deps["shop.api:handle"]["via"] == ["shop.api:handle", "shop.core:parse", "shop.core:normalize"]
    assert deps["shop.reports:yearly"]["depth"] == 2
    assert ids(report["tests"]) == ["tests.test_api:test_handle"]
    assert report["tests"]["items"][0]["depth"] == 3
    assert report["tests"]["command"] == "pytest tests/test_api.py::test_handle"
    blind = set(ids(report["blind_spots"]))
    assert {"shop.reports:monthly", "shop.reports:yearly", "shop.api:checkout"} <= blind
    assert "shop.core:parse" not in blind


def test_ranking_prefers_near_dependents(db):
    report = impact.analyse(db, impact.resolve(db, "normalize"))
    scores = [d["score"] for d in report["dependents"]["items"]]
    assert scores == sorted(scores, reverse=True)
    depths = [d["depth"] for d in report["dependents"]["items"]]
    assert depths[0] == 1


def test_history_ownership_and_coupling(db):
    report = impact.analyse(db, impact.resolve(db, "parse"))
    assert report["reviewers"]["items"][0]["name"] == "Bob Example"
    assert report["reviewers"]["items"][0]["commits"] == 3
    assert [h["is_fix"] for h in report["history"]["items"]][:3] == [True, True, True]
    assert report["history"]["items"][0]["refs"] == [{"number": 12, "url": ""}]  # no remote, so no link
    coupled = {c["path"]: c for c in report["co_change"]["items"]}
    assert coupled["tests/test_api.py"]["commits"] == 4  # three fixes plus the initial import
    assert coupled["tests/test_api.py"]["hidden"] is False  # the test calls into the file


def test_override_counts_as_dependency(db):
    report = impact.analyse(db, impact.resolve(db, "FileStore._write"))
    assert "shop.core:Store.save" in ids(report["dependents"])


def test_class_target_includes_instantiation(db):
    report = impact.analyse(db, impact.resolve(db, "FileStore"))
    assert "shop.api:handle" in ids(report["dependents"])


def test_limits_and_truncation(db):
    report = impact.analyse(db, impact.resolve(db, "normalize"), limit=1)
    assert len(report["dependents"]["items"]) == 1
    assert report["dependents"]["truncated"] is True
    assert report["dependents"]["total"] > 1


def test_risk_explains_itself(db):
    quiet = impact.analyse(db, impact.resolve(db, "yearly"))
    busy = impact.analyse(db, impact.resolve(db, "normalize"))
    assert busy["risk"]["score"] > quiet["risk"]["score"]
    assert all(isinstance(r, str) and r for r in busy["risk"]["reasons"])
    assert busy["risk"]["level"] in {"low", "medium", "high"}


def test_find_and_hotspots(db):
    assert impact.find(db, "monthly report summary", limit=3)[0]["id"] == "shop.reports:monthly"
    assert all(not r["id"].startswith("tests.") for r in impact.find(db, "handle", limit=20))
    spots = impact.hotspots(db, limit=5)
    assert any(s["id"] == "shop.reports:monthly" and s["test_count"] == 0 for s in spots)
    assert all(s["fan_in"] > 0 for s in spots)


def test_missing_store(tmp_path):
    with pytest.raises(StoreError):
        Store(str(tmp_path / "missing.rl"))


def test_reviewer_commits_are_distinct(db):
    # Alice's first commit touched every function in the blast radius; it still counts once.
    report = impact.analyse(db, impact.resolve(db, "normalize"))
    alice = next(p for p in report["reviewers"]["items"] if p["name"] == "Alice Example")
    authored = db.one(
        "MATCH (:Person {name: 'Alice Example'})-[:AUTHORED]->(c:Commit) RETURN count(c) AS n",
    )["n"]
    assert 1 <= alice["commits"] <= authored


def test_hidden_coupling_skips_tests_and_linked_files(db):
    rows = impact.hidden_coupling(db, min_confidence=0.0)
    assert all(not r["a"].startswith("tests/") and not r["b"].startswith("tests/") for r in rows)
    linked = {("src/shop/api.py", "src/shop/core.py"), ("src/shop/core.py", "src/shop/reports.py")}
    assert not {(r["a"], r["b"]) for r in rows} & linked


def test_summary(db):
    s = impact.summary(db)
    assert s["functions"] >= 8 and s["commits"] == 5 and s["people"] == 2


def test_escalation_starts_with_codeowners(db):
    steps = impact.analyse(db, impact.resolve(db, "monthly"))["escalation"]["items"]
    assert steps[0] == {
        "step": 1,
        "who": "@carol",
        "kind": "codeowner",
        "why": "listed in CODEOWNERS for src/shop/reports.py",
    }
    assert [s["step"] for s in steps] == list(range(1, len(steps) + 1))
    assert len({s["who"] for s in steps}) == len(steps)
    core = impact.analyse(db, impact.resolve(db, "normalize"))["escalation"]["items"]
    assert core[0]["who"] == "@shop/core"
    assert any(s["kind"] in ("expert", "former") for s in core)


def test_a_build_committed_in_small_pieces_is_the_same(repo, store_path, tmp_path, monkeypatch):
    # Very large repositories are written in several commits; the result must not change.
    from blast_radius import ingest as ingest_mod

    monkeypatch.setattr(ingest_mod, "BUILD_COMMIT_ROWS", 3)
    stats = ingest_mod.ingest(str(repo), str(tmp_path / "pieces.rl"))
    with Store(store_path) as whole, Store(str(tmp_path / "pieces.rl")) as pieces:
        for q in (
            "MATCH (f:Function) RETURN f.id AS id, f.fan_in AS a, f.test_count AS b, f.churn AS c ORDER BY id",
            "MATCH (t)-[e:EXERCISES]->(f) RETURN t.id AS t, f.id AS f, e.depth AS d ORDER BY t, f",
            "MATCH (p)-[k:KNOWS]->(f) RETURN p.id AS p, f.id AS f, k.commits AS n ORDER BY p, f",
        ):
            assert whole.rows(q) == pieces.rows(q)
    assert stats["Function"] > 0
