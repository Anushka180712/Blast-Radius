"""Command line entry point: ``blast``."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import webbrowser

import relate

from . import __version__, decisions, impact, render
from .diff import resolve_diff
from .store import Store, StoreError

DEFAULT_STORE = "blast-radius.rl"

log = logging.getLogger("blast_radius")


def _store_path(args: argparse.Namespace) -> str:
    return args.store or os.environ.get("BLAST_RADIUS_STORE") or DEFAULT_STORE


def _emit(args: argparse.Namespace, payload, text_fn) -> None:
    if getattr(args, "markdown", False) and text_fn is render.impact_text:
        sys.stdout.write(render.markdown_text(payload))
    elif args.json:
        _dump(payload)
    else:
        sys.stdout.write(text_fn(payload, render.style_for(sys.stdout)))


def cmd_ingest(args: argparse.Namespace) -> int:
    from .ingest import ingest

    path = _store_path(args)
    stats = ingest(args.repo, path, max_commits=args.max_commits)
    if args.json:
        _dump({"store": path, **stats})
    else:
        print(
            f"{path}: {stats['Function']} functions, {stats['CALLS']} calls, {stats['Commit']} commits, "
            f"{stats['Person']} authors ({stats['seconds']}s)"
        )
    return 0


def _warn_pending(db: Store) -> None:
    n = decisions.pending(db)
    if n:
        noun = "decision is" if n == 1 else "decisions are"
        log.warning("%d recorded %s not in the graph yet; run `blast sync`", n, noun)


def cmd_impact(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        _warn_pending(db)
        target = impact.resolve(db, args.target)
        report = impact.analyse(db, target, depth=args.depth, limit=args.limit)
    _emit(args, report, render.impact_text)
    return _gate(args, report)


def cmd_diff(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        _warn_pending(db)
        try:
            target = resolve_diff(db, args.repo, args.rev)
        except impact.TargetError as exc:
            if not args.markdown or exc.code not in ("empty_diff", "diff_not_in_store"):
                raise
            # A pull request that touches no known Python function still gets an answer.
            sys.stdout.write(render.markdown_empty("This change touches no Python function in the graph"))
            return 0
        report = impact.analyse(db, target, depth=args.depth, limit=args.limit)
    _emit(args, report, render.impact_text)
    return _gate(args, report)


RISK_EXCEEDED = 3


def _gate(args: argparse.Namespace, report: dict) -> int:
    """With ``--max-risk N``, exit 3 when the score is above N, so CI can hold a change for review."""
    limit = getattr(args, "max_risk", None)
    if limit is None or report["risk"]["score"] <= limit:
        return 0
    sys.stderr.write(f"risk {report['risk']['score']} is above the limit of {limit}\n")
    return RISK_EXCEEDED


def cmd_find(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        db.meta()
        rows = impact.find(db, " ".join(args.text), limit=args.limit, include_tests=args.tests)
    _emit(args, rows, render.find_text)
    return 0


def cmd_hotspots(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        rows = impact.hotspots(db, limit=args.limit)
    _emit(args, rows, render.hotspots_text)
    return 0


def cmd_remember(args: argparse.Namespace) -> int:
    path = _store_path(args)
    with Store(path) as db:
        ids: list[str] = []
        for t in args.target:
            ids.extend(i for i in impact.resolve(db, t).ids if i not in ids)
    note = decisions.Decision(text=" ".join(args.text), targets=ids, author=args.author or "", commit=args.commit or "")
    result = decisions.record(path, note)
    if args.json:
        _dump(result)
    else:
        where = "saved"
        if not result["in_graph"]:
            where = "saved to the journal; the store is open elsewhere, so `blast sync` or a running explorer adds it"
        print(f"decision {result['id']} about {', '.join(i.split(':', 1)[-1] for i in ids)} {where}")
        print(f"journal: {result['journal']}")
    return 0


def cmd_why(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        db.meta()
        _warn_pending(db)
        if args.target:
            target = impact.resolve(db, args.target)
            rows = decisions.about(db, target.ids)
        elif args.search:
            rows = decisions.search(db, " ".join(args.search), limit=args.limit)
        else:
            rows = decisions.recent(db, limit=args.limit)
    _emit(args, rows, render.decisions_text)
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    result = decisions.sync(_store_path(args))
    if args.json:
        _dump(result)
    else:
        print(f"added {result['added']} decisions and {result['breakages']} breakages from the journals")
    return 0


def cmd_learn(args: argparse.Namespace) -> int:
    from . import breaks

    path = _store_path(args)
    names = list(args.failed or [])
    if args.junit:
        names += breaks.failures_from_junit(args.junit)
    if not names:
        print("no failing tests given; nothing to learn")
        return 0
    with Store(path) as db:
        changed = resolve_diff(db, args.repo, args.rev).ids
        failed, unknown = breaks.resolve_tests(db, names)
    for name in unknown:
        log.warning("%s is not a test the store knows; skipped", name)
    result = breaks.record(path, changed, failed, rev=args.rev or "")
    if args.json:
        _dump({**result, "unknown": unknown})
    else:
        tail = "" if result["in_graph"] else " (saved to the journal; the store is open elsewhere)"
        fns = "function" if result["changed"] == 1 else "functions"
        tests = "test" if result["failed"] == 1 else "tests"
        print(f"learned: changes to {result['changed']} {fns} broke {result['failed']} {tests}{tail}")
    return 0


def cmd_fragile(args: argparse.Namespace) -> int:
    from . import breaks

    with Store(_store_path(args)) as db:
        db.meta()
        rows = breaks.fragile(db, limit=args.limit)
    _emit(args, rows, render.fragile_text)
    return 0


def cmd_guard(args: argparse.Namespace) -> int:
    from . import guard

    if args.stdin:
        target = guard.read_stdin()
    elif args.file:
        target = guard.Edit(args.file, args.line)
    else:
        raise ValueError("give a file, or --stdin to read the edit as JSON")
    try:
        return guard.run(
            _store_path(args),
            target,
            repo=args.repo,
            block_above=args.block_above,
            block_on_claims=args.block_on_claims,
            agent=args.agent or "",
        )
    except StoreError as exc:
        # A guard must never get in the way because of its own trouble.
        log.warning("blast guard skipped: %s", exc)
        return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    from . import backtest

    with Store(_store_path(args)) as db:
        result = backtest.run(db, last=args.last, window_days=args.window, depth=args.depth)
    _emit(args, result, render.backtest_text)
    return 0


CLAIM_CONFLICT = 4


def cmd_claim(args: argparse.Namespace) -> int:
    from . import claims

    try:
        result = claims.claim(
            _store_path(args), args.agent, args.target, ttl_minutes=args.ttl, note=args.note or "", strict=args.strict
        )
    except claims.ClaimConflict as exc:
        if args.json:
            _dump({"error": "claim_conflict", "message": str(exc), "overlaps": exc.overlaps})
        else:
            sys.stderr.write(f"not claimed: {exc}\n" + render.overlaps_text(exc.overlaps, render.style_for(sys.stderr)))
        return CLAIM_CONFLICT
    if args.json:
        _dump(result)
    else:
        s = render.style_for(sys.stdout)
        names = ", ".join(i.split(":", 1)[-1] for i in result["edit"])
        print(f"claimed {names} and {result['affected']} dependents for {args.ttl} minutes (claim {result['id']})")
        sys.stdout.write(render.overlaps_text(result["overlaps"], s))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    from . import claims

    n = claims.release(_store_path(args), claim_id=args.claim, agent=args.agent)
    print(f"released {n} {'claim' if n == 1 else 'claims'}")
    return 0


def cmd_claims(args: argparse.Namespace) -> int:
    from . import claims

    with Store(_store_path(args)) as db:
        db.meta()
        rows = claims.active(db)
    _emit(args, rows, render.claims_text)
    return 0


def cmd_coupling(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        rows = impact.hidden_coupling(db, limit=args.limit, min_confidence=args.min_confidence)
    _emit(args, rows, render.coupling_text)
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    from . import sources
    from .serve import serve

    store = args.store or os.environ.get("BLAST_RADIUS_STORE")
    src, stats = sources.prepare(args.target, store, rebuild=args.rebuild, max_commits=args.max_commits)
    if stats:
        print(
            f"built {src.store}: {stats['Function']} functions, {stats['CALLS']} calls, "
            f"{stats['Commit']} commits ({stats['seconds']}s)",
            flush=True,
        )
    else:
        print(f"{src.store} is up to date with {src.repo}", flush=True)
    if args.no_serve:
        return 0
    serve(src.store, host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_site(args: argparse.Namespace) -> int:
    from . import site

    with Store(_store_path(args)) as db:
        result = site.build(db, args.out, limit=args.pages, depth=args.depth)
    print(f"wrote {result['pages']} reports and a front page to {result['out']}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .serve import serve

    serve(_store_path(args), host=args.host, port=args.port, open_browser=args.open)
    return 0


def cmd_view(args: argparse.Namespace) -> int:
    from .view import render as render_view

    with Store(_store_path(args)) as db:
        target = resolve_diff(db, args.repo, None) if args.target == "-" else impact.resolve(db, args.target)
        page = render_view(db, target, depth=args.depth)
    out = args.output
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    print(f"wrote {out}")
    if args.open:
        webbrowser.open("file://" + os.path.abspath(out))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    """Run Cypher against the store. The store is opened read-only, so writes are refused."""
    params = json.loads(args.params) if args.params else {}
    if not isinstance(params, dict):
        raise ValueError("--params must be a JSON object")
    with Store(_store_path(args)) as db:
        rows = db.rows(args.cypher, params)
    _emit(args, rows, render.table_text)
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import Server

    Server(_store_path(args), repo=args.repo).serve()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="blast",
        description="Ask what a code change will touch: callers, tests, history and the people who know it.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="log progress to stderr")
    store_help = f"Relate store file (default: $BLAST_RADIUS_STORE or ./{DEFAULT_STORE})"
    p.add_argument("--store", help=store_help)
    sub = p.add_subparsers(dest="command", required=True, metavar="command")

    def common(sp: argparse.ArgumentParser, json_flag: bool = True) -> None:
        sp.add_argument("--store", default=argparse.SUPPRESS, help=store_help)
        if json_flag:
            sp.add_argument("--json", action="store_true", help="print machine-readable JSON")

    sp = sub.add_parser("open", help="analyse any repository (a path or a git URL) and open the explorer on it")
    sp.add_argument("target", help="a local repository, or a URL such as https://github.com/owner/project")
    sp.add_argument("--rebuild", action="store_true", help="rebuild the store even if it is up to date")
    sp.add_argument("--max-commits", type=int, default=2000, help="how much history to read (default: 2000)")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    sp.add_argument("--no-serve", action="store_true", help="only build the store, then exit")
    common(sp, json_flag=False)
    sp.set_defaults(func=cmd_open)

    sp = sub.add_parser("site", help="write a static snapshot of the explorer, for any web host")
    sp.add_argument("out", help="folder to write it to")
    sp.add_argument("--pages", type=int, default=60, help="how many functions get a report (default: 60)")
    sp.add_argument("--depth", type=int, default=3)
    common(sp, json_flag=False)
    sp.set_defaults(func=cmd_site)

    sp = sub.add_parser("ingest", help="build a store from a repository")
    sp.add_argument("repo", help="path to a git repository")
    sp.add_argument("--max-commits", type=int, default=2000, help="how much history to read (default: 2000)")
    common(sp)
    sp.set_defaults(func=cmd_ingest)

    sp = sub.add_parser("impact", help="report the blast radius of a function, class or file")
    sp.add_argument("target", help="pkg.mod:Class.method, Class.method, name, a file path or FILE:LINE")
    sp.add_argument("--depth", type=int, default=3, help="how many calls away to follow (1-6, default: 3)")
    sp.add_argument("--limit", type=int, default=15, help="rows per section (default: 15)")
    sp.add_argument("--max-risk", type=_risk_limit, metavar="N", help="exit with status 3 if the risk is above N")
    sp.add_argument("--markdown", action="store_true", help="print the report as a pull request comment")
    common(sp)
    sp.set_defaults(func=cmd_impact)

    sp = sub.add_parser("diff", help="report the blast radius of uncommitted changes")
    sp.add_argument("rev", nargs="?", help="compare the work tree against this revision instead of the index")
    sp.add_argument("--repo", default=".", help="repository the store was built from (default: .)")
    sp.add_argument("--depth", type=int, default=3)
    sp.add_argument("--limit", type=int, default=15)
    sp.add_argument("--max-risk", type=_risk_limit, metavar="N", help="exit with status 3 if the risk is above N")
    sp.add_argument("--markdown", action="store_true", help="print the report as a pull request comment")
    common(sp)
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser("find", help="find functions by a short description")
    sp.add_argument("text", nargs="+")
    sp.add_argument("--limit", type=int, default=10)
    sp.add_argument("--tests", action="store_true", help="include test functions")
    common(sp)
    sp.set_defaults(func=cmd_find)

    sp = sub.add_parser("hotspots", help="list code where changes travel far and few tests notice")
    sp.add_argument("--limit", type=int, default=15)
    common(sp)
    sp.set_defaults(func=cmd_hotspots)

    sp = sub.add_parser("remember", help="record why code is the way it is, so later changes see it")
    sp.add_argument("target", nargs="+", help="what the decision is about (as for impact); repeat for several")
    sp.add_argument(
        "-m", "--message", dest="text", action="append", required=True, help="the decision, in a sentence or two"
    )
    sp.add_argument("--author", help="who made the decision (default: left blank)")
    sp.add_argument("--commit", help="the commit that carried it out, if any")
    common(sp)
    sp.set_defaults(func=cmd_remember)

    sp = sub.add_parser("why", help="read recorded decisions: about a target, matching some words, or the latest")
    sp.add_argument("target", nargs="?", help="show decisions about this code")
    sp.add_argument("-s", "--search", nargs="+", metavar="WORDS", help="find decisions by meaning instead")
    sp.add_argument("--limit", type=int, default=10)
    common(sp)
    sp.set_defaults(func=cmd_why)

    sp = sub.add_parser("learn", help="record which tests failed after the current changes")
    sp.add_argument("rev", nargs="?", help="the changes are the work tree against this revision (default: uncommitted)")
    sp.add_argument("--junit", metavar="FILE", help="a JUnit XML report, e.g. from pytest --junitxml")
    sp.add_argument("--failed", nargs="+", metavar="TEST", help="failing tests as pytest node ids")
    sp.add_argument("--repo", default=".", help="repository the store was built from (default: .)")
    common(sp)
    sp.set_defaults(func=cmd_learn)

    sp = sub.add_parser("fragile", help="list code whose changes have broken the most tests")
    sp.add_argument("--limit", type=int, default=15)
    common(sp)
    sp.set_defaults(func=cmd_fragile)

    sp = sub.add_parser("sync", help="bring decisions and breakages from the journals into the store")
    common(sp)
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("backtest", help="score past blast radii against the fixes that followed them")
    sp.add_argument("--last", type=int, default=200, help="how many recent commits to score (default: 200)")
    sp.add_argument("--window", type=int, default=30, help="days after a commit to look for fixes (default: 30)")
    sp.add_argument("--depth", type=int, default=3)
    common(sp)
    sp.set_defaults(func=cmd_backtest)

    sp = sub.add_parser("guard", help="brief an agent before it edits a file; can stop risky edits")
    sp.add_argument("file", nargs="?", help="the file about to be edited")
    sp.add_argument("--line", type=int, help="the line being edited")
    sp.add_argument("--stdin", action="store_true", help="read the edit as JSON (file_path, old_string) from stdin")
    sp.add_argument("--repo", default=".", help="repository root the store was built from (default: .)")
    sp.add_argument("--block-above", type=_risk_limit, metavar="N", help="exit 2 (stop the edit) above this risk")
    sp.add_argument("--block-on-claims", action="store_true", help="exit 2 if another agent is editing this code")
    sp.add_argument("--agent", help="your own claim name, so your claims do not count against you")
    common(sp, json_flag=False)
    sp.set_defaults(func=cmd_guard)

    sp = sub.add_parser("claim", help="claim code you are about to change, and hear about overlapping work")
    sp.add_argument("target", nargs="+", help="what you will edit (as for impact)")
    sp.add_argument("--agent", required=True, help="who is claiming, e.g. a branch or agent name")
    sp.add_argument("--ttl", type=int, default=60, help="minutes until the claim lapses (default: 60)")
    sp.add_argument("-m", "--note", help="what the work is, for whoever overlaps with it")
    sp.add_argument("--strict", action="store_true", help="refuse (exit 4) if someone else edits the same code")
    common(sp)
    sp.set_defaults(func=cmd_claim)

    sp = sub.add_parser("release", help="release a claim when the work is done")
    sp.add_argument("claim", nargs="?", help="the claim id")
    sp.add_argument("--agent", help="release every claim held by this agent instead")
    common(sp, json_flag=False)
    sp.set_defaults(func=cmd_release)

    sp = sub.add_parser("claims", help="list the claims that are still active")
    common(sp)
    sp.set_defaults(func=cmd_claims)

    sp = sub.add_parser("coupling", help="list files that change together with no import or call between them")
    sp.add_argument("--limit", type=int, default=15)
    sp.add_argument("--min-confidence", type=float, default=0.3, help="share of commits, 0-1 (default: 0.3)")
    common(sp)
    sp.set_defaults(func=cmd_coupling)

    sp = sub.add_parser("serve", help="browse the store in a local web page")
    sp.add_argument("--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)")
    sp.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765, 0 picks a free one)")
    sp.add_argument("--open", action="store_true", help="open the page in a browser")
    common(sp, json_flag=False)
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("view", help="write an interactive HTML page for one blast radius")
    sp.add_argument("target", help="as for impact, or '-' for the uncommitted diff")
    sp.add_argument("-o", "--output", default="blast-radius.html")
    sp.add_argument("--depth", type=int, default=3)
    sp.add_argument("--repo", default=".", help="repository for '-' (default: .)")
    sp.add_argument("--open", action="store_true", help="open the page in a browser")
    common(sp, json_flag=False)
    sp.set_defaults(func=cmd_view)

    sp = sub.add_parser("query", help="run a read-only Cypher query against the store")
    sp.add_argument("cypher")
    sp.add_argument("--params", help="query parameters as a JSON object")
    common(sp)
    sp.set_defaults(func=cmd_query)

    sp = sub.add_parser("mcp", help="serve the store to coding agents over MCP (stdio)")
    sp.add_argument("--repo", default=".", help="repository used by the diff tool (default: .)")
    common(sp, json_flag=False)
    sp.set_defaults(func=cmd_mcp)
    return p


def _risk_limit(value: str) -> int:
    n = int(value)
    if not 0 <= n <= 100:
        raise argparse.ArgumentTypeError("must be between 0 and 100")
    return n


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        stream=sys.stderr,
        format="%(asctime)s %(message)s" if args.verbose else "%(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    try:
        return _run(args)
    except BrokenPipeError:
        # Output was piped into something that stopped reading (``| head``); that is fine.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except KeyboardInterrupt:
        return 130


def _run(args: argparse.Namespace) -> int:
    as_json = getattr(args, "json", False)
    try:
        return args.func(args)
    except impact.TargetError as exc:
        if as_json:
            _dump(exc.to_dict())
        else:
            sys.stderr.write(render.error_text(exc.to_dict(), render.style_for(sys.stderr)))
        return 2
    except (StoreError, relate.Error, FileNotFoundError, ValueError, RuntimeError) as exc:
        if as_json:
            _dump({"error": type(exc).__name__, "message": str(exc)})
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 1


def _dump(payload) -> None:
    json.dump(payload, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")


if __name__ == "__main__":
    sys.exit(main())
