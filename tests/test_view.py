import json
import re

from blast_radius import impact
from blast_radius.view import render


def test_page_embeds_report(db):
    page = render(db, impact.resolve(db, "normalize"))
    assert page.startswith("<!doctype html>")
    blob = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
    data = json.loads(blob)
    kinds = {n["kind"] for n in data["graph"]["nodes"]}
    assert kinds == {"target", "dependent"}
    assert data["graph"]["tests"] and all(t["kind"] == "test" for t in data["graph"]["tests"])
    parents = {n["id"]: n.get("parent") for n in data["graph"]["nodes"]}
    assert parents["shop.api:handle"] == "shop.core:parse"
    assert "<title>shop.core:normalize - blast radius</title>" in page


def test_page_has_no_external_resources(db):
    page = render(db, impact.resolve(db, "parse"))
    assert not re.search(r'(src|href)="https?://', page)


def test_script_breakout_is_neutralised(db, monkeypatch):
    import blast_radius.view as view

    real = view.analyse

    def poisoned(*args, **kwargs):
        report = real(*args, **kwargs)
        report["history"]["items"].append(
            {
                "subject": "</script><script>alert(1)</script>",
                "sha": "x",
                "ts": 0,
                "is_fix": False,
                "author": "x",
                "refs": [],
            }
        )
        return report

    monkeypatch.setattr(view, "analyse", poisoned)
    page = render(db, impact.resolve(db, "parse"))
    assert page.count("</script>") == 2


def test_history_timeline_is_oldest_first(db):
    page = render(db, impact.resolve(db, "normalize"))
    blob = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
    timeline = json.loads(blob)["graph"]["timeline"]
    assert [c["ts"] for c in timeline] == sorted(c["ts"] for c in timeline)
    assert timeline[0]["subject"] == "Initial import"
    fixes = [c for c in timeline if c["fix"]]
    assert fixes and all("shop.core:parse" in c["touched"] for c in fixes)
    assert 'id="history-tab"' in page
