import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from http import HTTPStatus

import pytest

from blast_radius.serve import App, _hostname


@pytest.fixture()
def app(store_path):
    a = App(store_path)
    yield a
    a.close()


def test_home_lists_hotspots_and_links(app):
    page = app.home()
    assert page.startswith("<!doctype html>")
    assert "What will this change <em>touch</em>?" in page
    assert 'href="/radius?target=' in page
    assert "{{" not in page


def test_home_shows_what_the_graph_connects(app):
    page = app.home()
    assert "One graph, one file" in page
    assert "(Function)-[:CALLS]->(Function)" in page
    assert "[:CLAIMS]" not in page  # only shown once someone has claimed something


def test_radius_page_is_live(app):
    status, page = app.radius("normalize", "2")
    assert status == HTTPStatus.OK
    assert '"live":true' in page
    assert 'name="target" value="shop.core:normalize"' in page
    assert '<option value="2" selected>' in page


def test_unknown_target_returns_suggestions(app):
    status, page = app.radius("summarise monthly orders", "3")
    assert status == HTTPStatus.NOT_FOUND
    assert 'role="alert"' in page and "/radius?target=shop.reports%3Amonthly" in page


def test_query_text_cannot_reach_the_template(app):
    status, page = app.radius('/*{{DATA}}*/null"><script>alert(1)</script>', "x")
    assert status == HTTPStatus.NOT_FOUND
    assert "<script>alert(1)" not in page
    assert page.count('<script id="data"') == 0


def test_suggest(app):
    assert [r["id"] for r in app.suggest("norm")] == ["shop.core:normalize"]
    assert app.suggest("   ") == []


@pytest.mark.parametrize(
    "header, expected",
    [
        ("localhost:8765", "localhost"),
        ("127.0.0.1", "127.0.0.1"),
        ("[::1]:80", "[::1]"),
        ("Evil.example:1", "evil.example"),
    ],
)
def test_hostname(header, expected):
    assert _hostname(header) == expected


def test_http_round_trip(store_path):
    # Run the real command, as a user would, and talk to it over a socket.
    proc = subprocess.Popen(
        [sys.executable, "-m", "blast_radius", "--store", store_path, "serve", "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline()
        match = re.search(r"http://localhost:(\d+)/", line)
        assert match, line + proc.stderr.read() if proc.poll() is not None else line
        base = f"http://127.0.0.1:{match.group(1)}"
        with urllib.request.urlopen(base + "/api/suggest?q=mon", timeout=30) as res:
            assert res.headers["Content-Security-Policy"].startswith("default-src 'none'")
            assert json.load(res)[0]["id"] == "shop.reports:monthly"
        with urllib.request.urlopen(base + "/radius?target=parse", timeout=30) as res:
            assert res.status == 200 and b"shop.core:parse" in res.read()
        req = urllib.request.Request(base + "/", headers={"Host": "attacker.example"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=30)
        assert err.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/nowhere", timeout=30)
        assert err.value.code == 404 and b"Back to the front page" in err.value.read()
    finally:
        proc.terminate()
        proc.wait(10)
        proc.stdout.close()
        proc.stderr.close()


def test_journal_entries_appear_on_reload(scratch_store):
    from blast_radius import decisions

    app = App(scratch_store)
    try:
        # As if another process had held the store: the note only reached the journal.
        note = decisions.Decision("Lower-case keys on purpose.", ["shop.core:normalize"])
        decisions.append_journal(decisions.journal_path(scratch_store), note)
        status, page = app.radius("normalize", "3")
        assert status == HTTPStatus.OK and "Lower-case keys on purpose." in page
        assert "Lower-case keys on purpose." in app.home()
    finally:
        app.close()
