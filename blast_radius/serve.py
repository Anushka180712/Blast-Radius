"""``blast serve``: browse a store in a local web page.

The server opens the store read-only, binds to loopback by default and renders every
page on the server, so the pages work with scripts off and nothing is fetched from
the network. It is meant for one person on their own machine, not for the internet.
"""

from __future__ import annotations

import html
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote, urlsplit

import relate

from . import decisions, impact, journal
from .store import Store, StoreError
from .view import asset, fill, header, render, script_tag, site_script

log = logging.getLogger(__name__)

EXAMPLES = ("term_len", "Context.invoke", "src/click/parser.py")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _link(target: str) -> str:
    return "/radius?target=" + quote(target, safe="")


def _short(node_id: str) -> str:
    return node_id.split(":", 1)[-1]


def _num(n: int) -> str:
    return f"{n:,}"


def home_page(db: Store, notice: impact.TargetError | None = None, query: str = "", site: dict | None = None) -> str:
    """The front page. With ``site`` (from ``blast site``) it links to static pages instead."""
    href_of = (lambda target: site["links"][target]) if site else _link
    s = impact.summary(db)
    e = html.escape
    present = [x for x in EXAMPLES if _resolves(db, x)] or [h["id"] for h in impact.hotspots(db, limit=3)]

    parts: list[str] = []
    if notice is not None:
        message = notice.message[:1].upper() + notice.message[1:]
        parts.append(f'<div class="notice-wrap"><div class="notice" role="alert"><b>{e(message)}.</b>')
        cands = [c.get("id") or c.get("path") for c in notice.candidates if c.get("id") or c.get("path")]
        if cands:
            parts.append(" Did you mean one of these?<ul>")
            parts += [f'<li><a href="{e(href_of(c))}">{e(_short(c))}</a></li>' for c in cands]
            parts.append("</ul>")
        parts.append("</div></div>")

    parts = [
        '<section class="hero">',
        *parts,
        '<div class="hero-in"><div class="lede">',
        "<h1>What will this change <em>touch</em>?</h1>",
        f"<p>Pick something in <b>{e(s['name'])}</b> you are about to change. You get the code that depends on it, "
        "the tests that reach it, the callers no test reaches, the files that quietly change with it, and the "
        "people who know it best. Coding agents ask the same graph over MCP.</p>",
        '<div class="tries"><span>Try</span>',
        *(f'<a href="{e(href_of(x))}">{e(_short(x))}</a>' for x in present),
        "</div>",
        (
            f'<p class="own">A static snapshot with {len(set(site["pages"].values()))} reports. '
            "Clone the repository to search every function, or run <code>blast open</code> "
            "on a project of your own.</p>"
            if site
            else '<p class="own">Exploring your own project? Run <code>blast open path/to/repo</code> '
            "or <code>blast open https://github.com/owner/project</code> with any git URL.</p>"
        ),
        f"</div>{HERO_ART}</div></section>",
        '<main class="page">',
    ]

    stats = [
        (s["functions"], "functions", False),
        (s["tests"], "tests", False),
        (s["commits"], "commits read", False),
        (s["people"], "people", False),
        (s["untested_called"], "called, never tested", s["untested_called"] > 0),
    ]
    parts.append('<div class="stats">')
    parts += [
        f'<div class="stat{" alert" if alert else ""}"><b>{_num(n)}</b><span>{label}</span></div>'
        for n, label, alert in stats
    ]
    parts.append("</div>")

    hot = impact.hotspots(db, limit=12)
    most_callers = max([h["fan_in"] for h in hot] + [1])
    parts.append(
        '<div class="cols"><section class="card c-hot"><h2>Where a change travels furthest</h2>'
        '<p class="sub">Many callers, frequent edits, few tests. Good places to look before a refactor.</p>'
    )
    if hot:
        parts.append(
            '<table><thead><tr><th scope="col">Function</th><th scope="col">Callers</th>'
            '<th scope="col">Changes</th><th scope="col">Tests</th></tr></thead><tbody>'
        )
        for h in hot:
            tests = '<span class="zero">0</span>' if h["test_count"] == 0 else str(h["test_count"])
            where = f"{h['path']}:{h['lineno']}"
            parts.append(
                f'<tr><td><a href="{e(href_of(h["id"]))}" title="{e(where)}">{e(_short(h["id"]))}</a></td>'
                f'<td><i class="bar" style="width:{round(28 * h["fan_in"] / most_callers)}px"></i>{h["fan_in"]}</td>'
                f"<td>{h['churn']}</td><td>{tests}</td></tr>"
            )
        parts.append("</tbody></table>")
    else:
        parts.append('<p class="empty">Nothing stands out.</p>')
    parts.append("</section>")

    pairs = impact.hidden_coupling(db, limit=10)
    parts.append(
        '<section class="card c-co"><h2>Changes together, nothing links them</h2>'
        '<p class="sub">Files that share commits but no import or call. Reading the code will not show this.</p>'
    )
    if pairs:
        parts.append(
            '<table><thead><tr><th scope="col">Files</th><th scope="col">Commits</th>'
            '<th scope="col">Together</th></tr></thead><tbody>'
        )
        for p in pairs:
            parts.append(
                f'<tr><td><span class="pair" title="{e(p["a"])} and {e(p["b"])}">{e(p["a"])}'
                f'<br><span class="with">{e(p["b"])}</span></span></td>'
                f"<td>{p['commits']}</td>"
                f'<td><i class="bar" style="width:{round(28 * p["confidence"])}px"></i>'
                f"{round(p['confidence'] * 100)}%</td></tr>"
            )
        parts.append("</tbody></table>")
    else:
        parts.append('<p class="empty">No hidden pairs in the history that was read.</p>')
    parts.append("</section></div>")

    parts.append(_connections(db))

    notes = decisions.recent(db, limit=4)
    parts.append('<section class="card c-why"><h2>Why the code is the way it is</h2>')
    if notes:
        parts.append(
            '<p class="sub">The latest recorded decisions. Every report shows the ones about the code it covers.</p>'
            '<div class="notes">'
        )
        for d in notes:
            about = ", ".join(_short(a) for a in d["about"]) or "code that has since moved"
            first = d["about"][0] if d["about"] else ""
            link = f'<a href="{e(href_of(first))}">{e(about)}</a>' if first else e(about)
            parts.append(
                f'<div class="note"><p>{e(d["text"])}</p><div class="by">{link} · {e(d["author"] or "Unsigned")}, '
                f"{_date(d['ts'])}</div></div>"
            )
        parts.append("</div>")
    else:
        parts.append(
            '<p class="sub">Nothing recorded yet. Note a reason once, and every later report on that code shows it, '
            "to people and to coding agents.</p>"
            '<pre class="hint">blast remember term_len -m '
            '"Strips ANSI codes before measuring so coloured help wraps correctly"</pre>'
        )
    parts.append("</section>")

    parts.append(
        f"<footer><p>{e(s['name'])} at {e(s['head'])} · {_num(s['calls'])} call edges · "
        "read-only, served from this machine</p></footer></main>"
    )
    return fill(
        asset("home.html"),
        TITLE=e(f"{s['name']} - blast radius"),
        BASE_CSS=asset("base.css"),
        HEADER=header(not site, query, site=site).replace('<div class="crumb" id="crumb"></div>', _crumb(s)),
        BODY="\n".join(parts),
        SCRIPTS=site_script(site["pages"]) if site else script_tag(asset("search.js")),
    )


NOT_FOUND_PAGE = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Not found - blast radius</title>'
    "<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#faf9f6;color:#1f2124;"
    "font:15px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif}"
    "main{text-align:center;padding:24px}h1{font:500 28px/1.2 Georgia,serif;margin:0 0 8px}"
    "p{margin:0;color:#4a4d52}a{color:#b0410f;text-underline-offset:3px}</style></head>"
    '<body><main><h1>Nothing here</h1><p>That page does not exist. <a href="/">Back to the front page</a>.</p>'
    "</main></body></html>"
)


# The relationships a report walks, in the order a reader meets them, with how to say each one.
CONNECTIONS = [
    ("Function", "CALLS", "Function", "calls", "who depends on what"),
    ("Function", "EXERCISES", "Function", "test paths", "which tests reach which code"),
    ("Commit", "MODIFIED", "Function", "edits", "which commit changed which function"),
    ("Person", "AUTHORED", "Commit", "commits", "who wrote them"),
    ("File", "CO_CHANGES_WITH", "File", "co-change pairs", "what moves together"),
    ("Decision", "ABOUT", "Function", "decisions", "why the code is the way it is"),
    ("Function", "BROKE", "Function", "breakages", "which changes broke which tests"),
    ("Claim", "CLAIMS", "Function", "claims", "what agents are working on now"),
]


def _connections(db: Store) -> str:
    """A strip that shows what the graph links, with live counts from the store."""
    counts = {
        (r["a"], r["t"], r["b"]): r["n"]
        for r in db.rows("MATCH (a)-[r]->(b) RETURN labels(a)[0] AS a, type(r) AS t, labels(b)[0] AS b, count(*) AS n")
    }
    e = html.escape
    items = []
    for a, rel, b, noun, what in CONNECTIONS:
        n = counts.get((a, rel, b), 0)
        if n == 0 and rel in ("BROKE", "CLAIMS"):
            continue  # appear once someone records them
        items.append(
            f'<li><b>{_num(n)}</b> {e(noun)}<span class="what">{e(what)}</span>'
            f"<code>({e(a)})-[:{e(rel)}]->({e(b)})</code></li>"
        )
    return (
        '<section class="card c-graph"><h2>One graph, one file</h2>'
        '<p class="sub">Every report is a walk over these relationships, stored together in a single Relate file. '
        "Calls, tests, history, people and decisions answer more together than any one of them alone.</p>"
        f'<ul class="links">{"".join(items)}</ul></section>'
    )


# The front page's illustration: a change and the rings of code around it, in the graph's own colours.
HERO_ART = (
    '<svg class="hero-art" viewBox="0 0 320 320" aria-hidden="true">'
    '<g fill="none" stroke="#fff">'
    '<circle cx="160" cy="160" r="150" stroke-opacity=".18"/>'
    '<circle cx="160" cy="160" r="104" stroke-opacity=".28"/>'
    '<circle cx="160" cy="160" r="58" stroke-opacity=".42"/>'
    '<path d="M160 160 L201 133 M160 160 L118 181 M160 160 L171 104 M201 133 L262 88 M201 133 L258 179 '
    'M118 181 L72 226 M118 181 L66 140 M171 104 L148 14 M258 179 L300 214 M72 226 L44 268" stroke-opacity=".55"/>'
    "</g>"
    '<circle cx="160" cy="160" r="22" fill="#fff" fill-opacity=".22"/>'
    '<circle cx="160" cy="160" r="10" fill="#fff"/>'
    '<g fill="#ffd38a"><circle cx="201" cy="133" r="6"/><circle cx="118" cy="181" r="6"/>'
    '<circle cx="171" cy="104" r="6"/></g>'
    '<g fill="#cfe6b8"><circle cx="262" cy="88" r="5.5"/><circle cx="258" cy="179" r="5.5"/>'
    '<circle cx="72" cy="226" r="5.5"/><circle cx="66" cy="140" r="5.5"/></g>'
    '<g fill="none" stroke="#fff" stroke-width="2"><circle cx="148" cy="14" r="5"/><circle cx="300" cy="214" r="5"/>'
    '<circle cx="44" cy="268" r="5"/></g>'
    "</svg>"
)


def _date(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y").lstrip("0")


def _crumb(s: dict) -> str:
    return f'<div class="crumb">{html.escape(s["name"])} · {html.escape(s["head"])}</div>'


def _hostname(value: str) -> str:
    """``localhost:8765`` -> ``localhost``; ``[::1]:8765`` -> ``[::1]``."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[: value.find("]") + 1]
    return value.rsplit(":", 1)[0]


def _resolves(db: Store, query: str) -> bool:
    try:
        impact.resolve(db, query)
    except impact.TargetError:
        return False
    return True


class _Handler(BaseHTTPRequestHandler):
    server_version = "blast-radius"
    sys_version = ""
    app: App

    def do_GET(self) -> None:
        if not self._host_allowed():
            self._send(HTTPStatus.FORBIDDEN, "text/plain", b"unexpected Host header\n")
            return
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == "/":
                self._html(self.app.home())
            elif url.path == "/radius":
                status, page = self.app.radius(q.get("target", ""), q.get("depth", "3"))
                self._html(page, status)
            elif url.path == "/api/suggest":
                self._json(self.app.suggest(q.get("q", "")))
            elif url.path == "/healthz":
                self._send(HTTPStatus.OK, "text/plain", b"ok\n")
            else:
                self._html(NOT_FOUND_PAGE, HTTPStatus.NOT_FOUND)
        except (StoreError, relate.Error) as exc:
            log.error("could not answer %s: %s", url.path, exc)
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "text/plain", f"store error: {exc}\n".encode())

    def _host_allowed(self) -> bool:
        # Refuse requests that reach a loopback server under a foreign name (DNS rebinding).
        if not self.app.loopback:
            return True
        host = _hostname(self.headers.get("Host") or "")
        return host in LOOPBACK

    def _html(self, page: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send(status, "text/html; charset=utf-8", page.encode("utf-8"))

    def _json(self, payload) -> None:
        self._send(HTTPStatus.OK, "application/json", json.dumps(payload).encode("utf-8"))

    def _send(self, status: HTTPStatus, ctype: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        log.info("%s %s", self.command, self.path)


class App:
    """Page logic, kept apart from HTTP so it can be tested without a socket.

    The store is opened for each request and closed again, so other processes (people
    recording decisions, agents claiming code) can write to it while the explorer runs.
    """

    def __init__(self, store_path: str, loopback: bool = True):
        self.store_path = store_path
        with Store(store_path) as db:
            self.meta = db.meta()
        self.loopback = loopback
        self.journal_seen = -1.0  # check on the first request

    def _journal_mtime(self) -> float:
        return max(journal.mtime(journal.path_for(self.store_path, k)) for k in ("decisions", "breaks"))

    def refresh(self) -> None:
        """Add journal entries that could not be written when they were recorded."""
        mtime = self._journal_mtime()
        if mtime == self.journal_seen:
            return
        self.journal_seen = mtime
        with Store(self.store_path, wait=2.0) as db:
            if not decisions.pending(db):
                return
        try:
            result = decisions.sync(self.store_path)
            log.info("added %d decisions and %d breakages from the journals", result["added"], result["breakages"])
        except StoreError as exc:
            log.warning("could not add new journal entries yet: %s", exc)

    @contextmanager
    def _read(self) -> Iterator[Store]:
        self.refresh()
        with Store(self.store_path, wait=3.0) as db:
            yield db

    def home(self) -> str:
        with self._read() as db:
            return home_page(db)

    def radius(self, target: str, depth: str) -> tuple[HTTPStatus, str]:
        try:
            d = max(1, min(int(depth), 4))
        except ValueError:
            d = 3
        target = target.strip()[:300]
        with self._read() as db:
            if not target:
                return HTTPStatus.OK, home_page(db)
            try:
                return HTTPStatus.OK, render(db, impact.resolve(db, target), depth=d, live=True)
            except impact.TargetError as exc:
                return HTTPStatus.NOT_FOUND, home_page(db, notice=exc, query=target)

    def suggest(self, prefix: str) -> list[dict]:
        with Store(self.store_path, wait=3.0) as db:
            return impact.suggest(db, prefix[:100])

    def close(self) -> None:
        """Nothing is held open between requests."""


def serve(store_path: str, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    # Requests are answered one at a time on this thread; each opens the store and closes it.
    app = App(store_path, loopback=host in LOOPBACK)
    handler = type("Handler", (_Handler,), {"app": app})
    httpd = HTTPServer((host, port), handler)
    shown = "localhost" if host in ("127.0.0.1", "::1") else host
    url = f"http://{shown}:{httpd.server_address[1]}/"
    print(f"Serving {app.meta['name']} from {store_path} at {url}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
        app.close()
