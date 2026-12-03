"""Plain-text rendering of reports for a terminal."""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone


class Style:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, t: str) -> str:
        return self._wrap("1", t)

    def dim(self, t: str) -> str:
        return self._wrap("2", t)

    def red(self, t: str) -> str:
        return self._wrap("31", t)

    def yellow(self, t: str) -> str:
        return self._wrap("33", t)

    def green(self, t: str) -> str:
        return self._wrap("32", t)


def style_for(stream=sys.stdout) -> Style:
    return Style(stream.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb")


def _short(node_id: str) -> str:
    return node_id.split(":", 1)[-1]


def _date(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _section(s: Style, title: str, block: dict) -> list[str]:
    shown, total = len(block["items"]), block["total"]
    more = "  " + s.dim(f"showing {shown} of {total}") if block["truncated"] else ""
    return ["", f"{s.bold(title)} {s.dim(f'({total})')}{more}"]


def impact_text(r: dict, s: Style) -> str:
    risk = r["risk"]
    paint = {"high": s.red, "medium": s.yellow, "low": s.green}[risk["level"]]
    t = r["target"]
    badge = paint("risk {}/100 ({})".format(risk["score"], risk["level"]))
    out = [f"{s.bold(t['query'])}   {badge}"]
    if t["kind"] in ("function",) and t["changed"]["items"]:
        c = t["changed"]["items"][0]
        out.append(s.dim(f"{c['path']}:{c['lineno']}   {c['signature']}"))
    else:
        names = [_short(c["id"]) for c in t["changed"]["items"]]
        more = t["changed"]["total"] - len(names)
        out.append(s.dim(", ".join(names) + (f" and {more} more" if more > 0 else "")))
    out.append("")
    for i, reason in enumerate(risk["reasons"]):
        out.append(f"  {s.dim('why' if i == 0 else '   ')}  {reason}")

    taken = r.get("claims") or {"total": 0, "items": []}
    if taken["total"]:
        out += _section(s, "In progress elsewhere", taken)
        out.append(overlaps_text(taken["items"], s).rstrip("\n"))

    notes = r.get("decisions") or {"total": 0, "items": [], "truncated": False}
    if notes["total"]:
        out += _section(s, "Why it is this way", notes)
        for d in notes["items"]:
            who = d["author"] or "someone"
            where = "" if d["direct"] else s.dim(" (about " + ", ".join(_short(a) for a in d["about"]) + ")")
            out += _wrap_text(d["text"], "  ", width=88)
            out.append("  " + s.dim(f"  {who}, {_date(d['ts'])}") + where)

    dep = r["dependents"]
    out += _section(s, "Depends on it", dep)
    width = max([len(_short(d["id"])) for d in dep["items"]] + [10])
    for d in dep["items"]:
        n = d["test_count"]
        tests = s.red("untested") if n == 0 else s.dim(f"{n} test" if n == 1 else f"{n} tests")
        if d.get("broke_before"):
            tests += "  " + s.yellow("tests here broke before")
        hop = "direct" if d["depth"] == 1 else f"{d['depth']} hops"
        out.append(f"  {_short(d['id']).ljust(width)}  {s.dim(hop.ljust(7))} {tests}")
        if d["depth"] > 1:
            out.append("  " + s.dim("  via " + " > ".join(_short(v) for v in d["via"][1:-1])))

    blind = r["blind_spots"]
    if blind["total"]:
        out += _section(s, "No test reaches", blind)
        w = max(len(_short(b["id"])) for b in blind["items"])
        for b in blind["items"]:
            out.append(f"  {_short(b['id']).ljust(w)}  {s.dim(b['path'] + ':' + str(b['lineno']))}")

    tests = r["tests"]
    out += _section(s, "Tests to run", tests)
    learned = [t for t in tests["items"] if t.get("broke_before")]
    if learned:
        out.append("  " + s.yellow("broke before when this code changed:"))
        out += [f"    {_short(t['id'])}  {s.dim(str(t['broke_before']) + 'x')}" for t in learned]
    if tests["command"]:
        out.append(f"  {tests['command']}")
    else:
        out.append("  none found")

    co = r["co_change"]
    if co["total"]:
        out += _section(s, "Usually changes with it", co)
        w = max(len(c["path"]) for c in co["items"])
        for c in co["items"]:
            tag = s.yellow("  no import between them") if c["hidden"] else ""
            detail = s.dim("{} shared commits, {}%".format(c["commits"], round(c["confidence"] * 100)))
            out.append(f"  {c['path'].ljust(w)}  {detail}{tag}")

    esc = r.get("escalation") or {"total": 0, "items": []}
    if esc["total"]:
        out += _section(s, "If it breaks, call", esc)
        w = max(len(e["who"]) for e in esc["items"])
        for e in esc["items"]:
            out.append(f"  {e['step']}. {e['who'].ljust(w)}  {s.dim(e['why'])}")

    rev = r["reviewers"]
    if rev["total"]:
        out += _section(s, "Ask", rev)
        w = max(len(p["name"]) for p in rev["items"])
        for p in rev["items"]:
            n = p["commits"]
            detail = s.dim("{} {}, last {}".format(n, "commit" if n == 1 else "commits", _date(p["last_ts"])))
            out.append(f"  {p['name'].ljust(w)}  {detail}")

    hist = r["history"]
    if hist["total"]:
        out += _section(s, "Recent changes", hist)
        for h in hist["items"]:
            mark = s.yellow("fix ") if h["is_fix"] else "    "
            out.append(f"  {s.dim(h['sha'])} {_date(h['ts'])} {mark}{h['subject'][:72]}")
    return "\n".join(out) + "\n"


def _wrap_text(text: str, indent: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width=width, initial_indent=indent, subsequent_indent=indent) or [indent]


def decisions_text(rows: list[dict], s: Style) -> str:
    if not rows:
        return "no recorded decisions match\n"
    out = []
    for d in rows:
        about = ", ".join(_short(a) for a in d["about"]) or "code no longer in the store"
        score = s.dim("{:.3f}  ".format(d["score"])) if "score" in d else ""
        out.append(f"{score}{s.bold(about)}  {s.dim((d['author'] or 'someone') + ', ' + _date(d['ts']))}")
        out += _wrap_text(d["text"], "  ", width=88)
        out.append("")
    return "\n".join(out)


def find_text(rows: list[dict], s: Style) -> str:
    if not rows:
        return "no matches\n"
    w = max(len(_short(r["id"])) for r in rows)
    lines = []
    for r in rows:
        score = s.dim("{:.3f}".format(r["score"]))
        where = s.dim("{}:{}".format(r["path"], r["lineno"]))
        lines.append(f"{score}  {_short(r['id']).ljust(w)}  {where}\n")
    return "".join(lines)


def hotspots_text(rows: list[dict], s: Style) -> str:
    if not rows:
        return "no hotspots\n"
    w = max(len(_short(r["id"])) for r in rows)
    head = f"{'function'.ljust(w)}  {'callers':>7}  {'changes':>7}  {'tests':>5}\n"
    body = "".join(
        f"{_short(r['id']).ljust(w)}  {r['fan_in']:>7}  {r['churn']:>7}  "
        f"{(s.red('    0') if r['test_count'] == 0 else str(r['test_count']).rjust(5))}\n"
        for r in rows
    )
    return s.dim(head) + body


def coupling_text(rows: list[dict], s: Style) -> str:
    if not rows:
        return "no hidden coupling found\n"
    wa = max(len(r["a"]) for r in rows)
    wb = max(len(r["b"]) for r in rows)
    lines = []
    for r in rows:
        detail = s.dim("{} shared commits, {}%".format(r["commits"], round(r["confidence"] * 100)))
        lines.append(f"{r['a'].ljust(wa)}  {r['b'].ljust(wb)}  {detail}\n")
    return "".join(lines)


def fragile_text(rows: list[dict], s: Style) -> str:
    if not rows:
        return "no breakages recorded yet; see `blast learn`\n"
    w = max(len(_short(r["id"])) for r in rows)
    return "".join(
        f"{_short(r['id']).ljust(w)}  {s.red(str(r['breaks']) + ' breaks')}  "
        f"{s.dim('{} tests, last {}'.format(r['tests'], _date(r['last_ts'])))}\n"
        for r in rows
    )


def overlaps_text(overlaps: list[dict], s: Style) -> str:
    if not overlaps:
        return s.dim("no one else is working on this code") + "\n"
    out = []
    for o in overlaps:
        paint = s.red if o["kind"] == "same code" else s.yellow
        shared = ", ".join(_short(x) for x in o["shared"][:4]) + (" ..." if len(o["shared"]) > 4 else "")
        note = f" ({o['note']})" if o["note"] else ""
        out.append(f"  {paint(o['kind'])}  {o['agent']}{note}: {shared}")
    return "\n".join(out) + "\n"


def claims_text(rows: list[dict], s: Style) -> str:
    if not rows:
        return "no active claims\n"
    out = []
    for c in rows:
        left = max(0, (c["expires"] - int(time.time())) // 60)
        what = ", ".join(_short(x) for x in c["edit"])
        note = s.dim(f"  {c['note']}") if c["note"] else ""
        out.append(f"{c['id']}  {c['agent']}  {what}  {s.dim(f'{left} min left')}{note}")
    return "\n".join(out) + "\n"


def backtest_text(r: dict, s: Style) -> str:
    if not r["commits_scored"]:
        return "no commit was followed by a fix within the window; nothing to score\n"
    f, fn = r["files"], r["functions"]
    pct = lambda x: "n/a" if x is None else f"{round(x * 100)}%"  # noqa: E731
    out = [
        s.bold(f"{r['commits_scored']} commits, each scored against the fixes in the {r['window_days']} days after it"),
        "",
        "Where the later fixes landed, by file:",
        f"  inside the blast radius        {pct(f['radius_recall']).rjust(4)}"
        f"   ({f['radius_size']} files predicted on average)",
        f"  in the files the commit changed {pct(f['touched_recall']).rjust(3)}   ({f['touched_size']} files)",
        f"  by chance, same number of files {pct(f['chance_recall']).rjust(3)}   (of {f['files_in_repo']})",
        "",
        "By function:",
        f"  inside the blast radius        {pct(fn['radius_recall']).rjust(4)}",
        f"  in the functions it changed    {pct(fn['touched_recall']).rjust(4)}",
    ]
    if r["examples"]:
        out += ["", "Caught by the blast radius, missed by the diff:"]
        for e in r["examples"]:
            chain = " > ".join(_short(v) for v in e["via"])
            out.append(f"  {s.dim(e['commit'])} {e['subject'][:60]}")
            d = e["days_later"]
            when = "the same day" if d == 0 else f"{d} day{'s' if d != 1 else ''} later"
            out.append(f"    fixed {when} in {s.dim(e['fix'])} {e['fix_subject'][:60]}")
            out.append(f"    {s.dim('reached through ' + chain)}")
    out += ["", s.dim(r["note"])]
    return "\n".join(out) + "\n"


MARKDOWN_MARKER = "<!-- blast-radius report -->"
_MD_ESCAPES = str.maketrans(
    {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        "@": "&#64;",  # never ping anyone from a commit subject or a CODEOWNERS entry
        "|": "\\|",
        "*": "\\*",
        "_": "\\_",
        "`": "\\`",
        "[": "\\[",
        "]": "\\]",
        "#": "&#35;",
    }
)


def _md(text: str) -> str:
    """Make text from commits, people and notes inert in GitHub markdown."""
    return " ".join(str(text).split()).translate(_MD_ESCAPES)


def _code(text: str) -> str:
    return "`" + str(text).replace("`", "'") + "`"


def markdown_text(r: dict, s: Style | None = None, rows: int = 8) -> str:
    """The report as a pull request comment: short on top, details folded away."""
    risk, t = r["risk"], r["target"]
    head = (r.get("repo") or {}).get("head", "")
    out = [MARKDOWN_MARKER, f"### Blast radius: risk {risk['score']}/100 ({risk['level']})", ""]
    changed = t["changed"]
    names = ", ".join(_code(_short(c["id"])) for c in changed["items"][:rows])
    more = changed["total"] - min(rows, len(changed["items"]))
    where = ""
    if changed["total"] == 1 and changed["items"][0].get("path"):
        c = changed["items"][0]
        where = f" in {_code(c['path'] + ':' + str(c['lineno']))}" if c.get("lineno") else f" in {_code(c['path'])}"
    out.append(f"Changed: {names}{where}" + (f" and {more} more" if more > 0 else ""))
    out.append("")
    out += [f"- {_md(reason)}" for reason in risk["reasons"]]

    taken = (r.get("claims") or {}).get("items") or []
    if taken:
        out += ["", "**In progress elsewhere**", ""]
        for c in taken:
            shared = ", ".join(_code(_short(x)) for x in c["shared"][:rows])
            note = f" ({_md(c['note'])})" if c.get("note") else ""
            out.append(f"- {_md(c['agent'])}{note}, {_md(c['kind'])}: {shared}")

    notes = (r.get("decisions") or {}).get("items") or []
    if notes:
        out += ["", "**Why it is this way**", ""]
        for d in notes[:rows]:
            out.append(f"> {_md(d['text'])}")
            out.append(f"> <sub>{_md(d['author'] or 'someone')}, {_date(d['ts'])}</sub>")
            out.append("")
        out.pop()

    dep = r["dependents"]
    if dep["total"]:
        out += ["", f"**Depends on it** ({dep['total']})", "", "| Function | Distance | Tests |", "| --- | --- | --- |"]
        for d in dep["items"][:rows]:
            hop = "direct" if d["depth"] == 1 else f"{d['depth']} calls away"
            n = d["test_count"]
            tests = "**none**" if n == 0 else (f"{n} test" if n == 1 else f"{n} tests")
            if d.get("broke_before"):
                tests += ", broke before"
            out.append(f"| {_code(_short(d['id']))} | {hop} | {tests} |")
        if dep["total"] > rows:
            out.append(f"| and {dep['total'] - rows} more | | |")

    blind = r["blind_spots"]
    if blind["total"]:
        names = ", ".join(_code(_short(b["id"])) for b in blind["items"][:rows])
        rest = blind["total"] - min(rows, len(blind["items"]))
        out += ["", f"**No test reaches** {names}" + (f" and {rest} more" if rest > 0 else "")]

    tests = r["tests"]
    out += ["", f"**Tests to run** ({tests['total']} reach it; start with these)", ""]
    out += ["```", tests["command"], "```"] if tests["command"] else ["None found."]

    co = list({c["path"]: c for c in reversed(r["co_change"]["items"]) if c["hidden"]}.values())[::-1]
    if co:
        out += ["", "**Usually changes with it, with no import between them**", ""]
        for c in co[:rows]:
            share = round(c["confidence"] * 100)
            out.append(f"- {_code(c['path'])}: {c['commits']} shared commits, {share}%")

    esc = (r.get("escalation") or {}).get("items") or []
    if esc:
        out += ["", "**If it breaks, call**", ""]
        out += [f"{e['step']}. {_md(e['who'])}: {_md(e['why'])}" for e in esc]

    rev = r["reviewers"]["items"]
    hist = r["history"]["items"]
    if rev or hist:
        out += ["", "<details><summary>Reviewers and recent changes</summary>", ""]
        for p in rev[:5]:
            n = p["commits"]
            out.append(f"- {_md(p['name'])}: {n} {'commit' if n == 1 else 'commits'}, last {_date(p['last_ts'])}")
        if rev and hist:
            out.append("")
        for h in hist[:rows]:
            mark = " (fix)" if h["is_fix"] else ""
            out.append(f"- {_code(h['sha'])} {_date(h['ts'])} {_md(h['subject'][:80])}{mark}")
        out += ["", "</details>"]

    where = f" at {_code(head)}" if head else ""
    out += ["", f"<sub>From the call graph and git history{where}.</sub>"]
    return "\n".join(out) + "\n"


def markdown_empty(message: str) -> str:
    return f"{MARKDOWN_MARKER}\n### Blast radius\n\n{_md(message)}.\n"


def error_text(err: dict, s: Style) -> str:
    out = [f"{s.red('error')}: {err['message']}"]
    if err["candidates"]:
        out.append(s.dim("did you mean:"))
        out += [f"  {c.get('id') or c.get('path')}" for c in err["candidates"]]
    return "\n".join(out) + "\n"


def table_text(rows: list[dict], s: Style) -> str:
    if not rows:
        return s.dim("no rows") + "\n"
    cols = list(rows[0])
    cells = [[_cell(r.get(c)) for c in cols] for r in rows]
    widths = [min(60, max(len(c), *(len(row[i]) for row in cells))) for i, c in enumerate(cols)]
    head = "  ".join(c.ljust(w) for c, w in zip(cols, widths, strict=True))
    body = ["  ".join(v[:w].ljust(w) for v, w in zip(row, widths, strict=True)).rstrip() for row in cells]
    return "\n".join([s.bold(head.rstrip()), *body, s.dim(f"{len(rows)} rows")]) + "\n"


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value).replace("\n", " ")
