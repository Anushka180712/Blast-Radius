"""Command line entry point: ``blast``."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import webbrowser

import relate

from . import __version__, impact, render
from .diff import resolve_diff
from .store import Store, StoreError

DEFAULT_STORE = "blast-radius.rl"

log = logging.getLogger("blast_radius")


def _store_path(args: argparse.Namespace) -> str:
    return args.store or os.environ.get("BLAST_RADIUS_STORE") or DEFAULT_STORE


def _emit(args: argparse.Namespace, payload, text_fn) -> None:
    if args.json:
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


def cmd_impact(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        target = impact.resolve(db, args.target)
        report = impact.analyse(db, target, depth=args.depth, limit=args.limit)
    _emit(args, report, render.impact_text)
    return _gate(args, report)


def cmd_diff(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        target = resolve_diff(db, args.repo, args.rev)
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


def cmd_coupling(args: argparse.Namespace) -> int:
    with Store(_store_path(args)) as db:
        rows = impact.hidden_coupling(db, limit=args.limit, min_confidence=args.min_confidence)
    _emit(args, rows, render.coupling_text)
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

    sp = sub.add_parser("ingest", help="build a store from a repository")
    sp.add_argument("repo", help="path to a git repository")
    sp.add_argument("--max-commits", type=int, default=2000, help="how much history to read (default: 2000)")
    common(sp)
    sp.set_defaults(func=cmd_ingest)

    sp = sub.add_parser("impact", help="report the blast radius of a function, class or file")
    sp.add_argument("target", help="pkg.mod:Class.method, Class.method, name, path.py or path.py:LINE")
    sp.add_argument("--depth", type=int, default=3, help="how many calls away to follow (1-6, default: 3)")
    sp.add_argument("--limit", type=int, default=15, help="rows per section (default: 15)")
    sp.add_argument("--max-risk", type=_risk_limit, metavar="N", help="exit with status 3 if the risk is above N")
    common(sp)
    sp.set_defaults(func=cmd_impact)

    sp = sub.add_parser("diff", help="report the blast radius of uncommitted changes")
    sp.add_argument("rev", nargs="?", help="compare the work tree against this revision instead of the index")
    sp.add_argument("--repo", default=".", help="repository the store was built from (default: .)")
    sp.add_argument("--depth", type=int, default=3)
    sp.add_argument("--limit", type=int, default=15)
    sp.add_argument("--max-risk", type=_risk_limit, metavar="N", help="exit with status 3 if the risk is above N")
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
