"""The explorer in a real browser: what a person sees and clicks.

These need Playwright and a Chromium it can drive. They are skipped when either
is missing, so the rest of the suite runs anywhere. CI installs both and sets
BLAST_BROWSER_REQUIRED, so there a missing browser fails instead of skipping.
Locally, BLAST_CHROMIUM can point at a Chromium binary you already have.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

import pytest

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(executable_path=os.environ.get("BLAST_CHROMIUM") or None)
        except sync_api.Error as exc:
            if os.environ.get("BLAST_BROWSER_REQUIRED"):
                raise
            pytest.skip(f"no browser to drive: {str(exc).splitlines()[0]}")
        yield b
        b.close()


def _start(store_path, env=None):
    proc = subprocess.Popen(
        [sys.executable, "-m", "blast_radius", "--store", store_path, "serve", "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    line = proc.stdout.readline()
    match = re.search(r"http://localhost:(\d+)/", line)
    if not match:
        proc.kill()
        raise AssertionError(line + proc.stderr.read())
    return proc, f"http://localhost:{match.group(1)}"


def _stop(proc):
    proc.terminate()
    proc.wait(10)
    proc.stdout.close()
    proc.stderr.close()


@pytest.fixture(scope="module")
def site(store_path):
    proc, base = _start(store_path)
    yield base
    _stop(proc)


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1280, "height": 860})
    p = ctx.new_page()
    errors = []
    p.on("pageerror", lambda exc: errors.append(str(exc)))
    p.on("console", lambda msg: msg.type == "error" and errors.append(msg.text))
    yield p
    ctx.close()
    assert not errors, errors


def _labels(page):
    return page.locator("#svg g.node text").all_text_contents()


def test_graph_draws_with_labels(page, site):
    page.goto(site + "/radius?target=normalize")
    page.wait_for_selector("#svg g.node.target")
    labels = _labels(page)
    assert any("normalize" in t for t in labels)
    # parse calls normalize, so it sits on the first ring around it.
    assert "parse" in labels
    assert page.locator("#report").inner_text().strip()
    box = page.locator("#svg").bounding_box()
    assert box["width"] > 400 and box["height"] > 300


def test_clicking_a_function_opens_its_report(page, site):
    page.goto(site + "/radius?target=normalize")
    node = page.locator("#svg g.node.dependent", has_text="parse").first
    node.click()
    link = page.locator("#card a.open")
    link.wait_for()
    link.click()
    page.wait_for_url(re.compile(r"/radius\?target=shop\.core%3Aparse"))
    assert page.locator('input[name="target"]').input_value() == "shop.core:parse"
    page.wait_for_selector("#svg g.node.target")

    # A double click on a node goes straight there, and so does Enter.
    page.locator("#svg g.node.dependent").first.dblclick()
    page.wait_for_url(lambda url: "shop.core%3Aparse" not in url)


def test_report_names_link_to_reports(page, site):
    page.goto(site + "/radius?target=normalize")
    first = page.locator("#report a.name.link").first
    target = first.get_attribute("href")
    first.click()
    page.wait_for_url("**" + target)


def test_search_box_suggests_and_goes(page, site):
    page.goto(site + "/")
    box = page.locator('input[name="target"]').first
    box.fill("monthly")
    box.press("Enter")
    page.wait_for_url(re.compile(r"/radius"))
    assert "shop.reports:monthly" in page.locator('input[name="target"]').first.input_value()


def test_open_another_project_reports_a_bad_path(page, site):
    page.goto(site + "/")
    page.fill("#open-target", "/no/such/folder/anywhere")
    page.click("form.open button[type=submit]")
    page.wait_for_selector("text=That did not work", timeout=30_000)
    assert "There is no folder at /no/such/folder/anywhere" in page.locator(".err").inner_text()
    page.click("text=Back to the front page")
    page.wait_for_url(site + "/")


def test_open_another_project_reads_it_and_shows_it(browser, repo, store_path, tmp_path):
    copy = tmp_path / "orders"
    shutil.copytree(repo, copy)
    env = dict(os.environ, XDG_CACHE_HOME=str(tmp_path / "cache"))
    proc, base = _start(store_path, env)
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        page.goto(base + "/")
        # Typed key by key, as a person would: the slashes must stay in this box.
        page.locator("#open-target").press_sequentially(str(copy))
        page.click("form.open button[type=submit]")
        page.wait_for_url(re.compile(r"/opening\?job="))
        # The progress page reloads itself and lands on the new project when it is ready.
        page.wait_for_url(base + "/", timeout=60_000)
        assert "orders" in page.title() or "orders" in page.locator("header").inner_text()
        assert (copy / "blast-radius.rl").exists()
        page.goto(base + "/radius?target=monthly")
        page.wait_for_selector("#svg g.node.target")
    finally:
        ctx.close()
        _stop(proc)


def test_phone_layout_fits_the_screen(browser, site):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    try:
        page = ctx.new_page()
        for path in ("/", "/radius?target=normalize"):
            page.goto(site + path)
            page.wait_for_load_state("networkidle")
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 1, f"{path} scrolls sideways by {overflow}px"
        page.wait_for_selector("#svg g.node.target")
        svg = page.locator("#svg").bounding_box()
        assert svg["width"] <= 390 and svg["width"] > 300
        assert page.locator("#report").is_visible()
    finally:
        ctx.close()
