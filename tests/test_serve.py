import json
import threading
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import HTTPServer

import pytest

from blast_radius.serve import App, _Handler, _hostname


@pytest.fixture()
def app(store_path):
    a = App(store_path)
    yield a
    a.close()


def test_home_lists_hotspots_and_links(app):
    page = app.home()
    assert page.startswith("<!doctype html>")
    assert "What will this change touch?" in page
    assert 'href="/radius?target=' in page
    assert "{{" not in page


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
    ready = threading.Event()
    box = {}

    def run():
        # The store connection must be opened on the thread that serves requests.
        app = App(store_path)
        httpd = HTTPServer(("127.0.0.1", 0), type("H", (_Handler,), {"app": app}))
        box["httpd"], box["port"] = httpd, httpd.server_address[1]
        ready.set()
        httpd.serve_forever()
        httpd.server_close()
        app.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    base = f"http://127.0.0.1:{box['port']}"
    try:
        with urllib.request.urlopen(base + "/api/suggest?q=mon") as res:
            assert res.headers["Content-Security-Policy"].startswith("default-src 'none'")
            assert json.load(res)[0]["id"] == "shop.reports:monthly"
        with urllib.request.urlopen(base + "/radius?target=parse") as res:
            assert res.status == 200 and b"shop.core:parse" in res.read()
        req = urllib.request.Request(base + "/", headers={"Host": "attacker.example"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        assert err.value.code == 403
    finally:
        box["httpd"].shutdown()
        thread.join(5)
