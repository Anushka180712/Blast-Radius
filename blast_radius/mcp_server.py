"""A minimal Model Context Protocol server over stdio.

Implements the subset of MCP that tool-only servers need (``initialize``,
``tools/list``, ``tools/call``, ``ping``) with no third-party dependency, so a
coding agent can ask for a blast radius before it edits code.

The store is opened read-only once, at start-up.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from typing import Any, TextIO

import relate

from . import __version__, decisions, impact
from .diff import resolve_diff
from .store import Store, StoreError

log = logging.getLogger(__name__)

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "blast_radius",
        "description": (
            "Before changing a function, class or file, report what depends on it, which tests to run, "
            "which dependents no test reaches, which files historically change with it, and who knows "
            "the code. Target forms: 'pkg.mod:Class.method', 'Class.method', 'name', 'path.py', 'path.py:LINE'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "What you intend to change."},
                "depth": {"type": "integer", "minimum": 1, "maximum": impact.MAX_DEPTH, "default": 3},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10},
            },
            "required": ["target"],
        },
    },
    {
        "name": "blast_radius_of_diff",
        "description": (
            "Report the combined blast radius of the uncommitted changes in the repository, "
            "or of the changes since a given revision. Use it after editing and before committing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "rev": {"type": "string", "description": "Compare the work tree against this revision, e.g. 'HEAD~1'."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10},
            },
        },
    },
    {
        "name": "find_code",
        "description": (
            "Find functions whose names and docstrings match a short description. Returns ids usable as targets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 8},
            },
            "required": ["query"],
        },
    },
    {
        "name": "hotspots",
        "description": "List functions where a change travels far and few tests would notice.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}},
        },
    },
    {
        "name": "record_decision",
        "description": (
            "Record why code is the way it is, after making or confirming a deliberate choice, so that later "
            "blast_radius reports show it to whoever changes that code next. Write one or two plain sentences "
            "with the reason, not a summary of the diff. Targets use the same forms as blast_radius."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "targets": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20},
                "text": {"type": "string", "description": "The decision and the reason for it."},
                "author": {"type": "string", "description": "Who decided, e.g. the person you are working for."},
                "commit": {"type": "string", "description": "The commit that carried it out, if there is one."},
            },
            "required": ["targets", "text"],
        },
    },
    {
        "name": "search_decisions",
        "description": (
            "Find recorded decisions by meaning, e.g. 'why do we retry uploads'. Returns the code each is about."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 8},
            },
            "required": ["query"],
        },
    },
    {
        "name": "record_test_failures",
        "description": (
            "After running the tests on uncommitted changes (or changes since 'rev'), report which tests failed. "
            "Future blast_radius reports for the changed code will run those tests first and rank the code "
            "they cover higher. Use pytest node ids such as 'tests/test_x.py::test_y'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "failed": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 500},
                "rev": {"type": "string"},
            },
            "required": ["failed"],
        },
    },
    {
        "name": "hidden_coupling",
        "description": (
            "List pairs of files that keep changing in the same commits although no import or call links them. "
            "When you edit one, check whether the other needs the same change."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}},
        },
    },
]


class Server:
    def __init__(self, store_path: str, repo: str = "."):
        self.store_path = store_path
        self.db = Store(store_path, read_only=True)
        self.db.meta()
        self.repo = repo
        self.handlers: dict[str, Callable[[dict], Any]] = {
            "blast_radius": self._blast_radius,
            "blast_radius_of_diff": self._diff,
            "find_code": lambda a: impact.find(self.db, _str(a, "query"), limit=_int(a, "limit", 8, 50)),
            "hotspots": lambda a: impact.hotspots(self.db, limit=_int(a, "limit", 10, 50)),
            "hidden_coupling": lambda a: impact.hidden_coupling(self.db, limit=_int(a, "limit", 10, 50)),
            "record_decision": self._record,
            "record_test_failures": self._learn,
            "search_decisions": lambda a: decisions.search(self.db, _str(a, "query"), limit=_int(a, "limit", 8, 50)),
        }

    def _blast_radius(self, args: dict) -> dict:
        target = impact.resolve(self.db, _str(args, "target"))
        return impact.analyse(
            self.db, target, depth=_int(args, "depth", 3, impact.MAX_DEPTH), limit=_int(args, "limit", 10, 100)
        )

    def _record(self, args: dict) -> dict:
        targets = args.get("targets")
        if not isinstance(targets, list) or not targets or len(targets) > 20:
            raise ValueError("targets must be a list of 1 to 20 strings")
        ids: list[str] = []
        for t in targets:
            if not isinstance(t, str):
                raise ValueError("targets must be strings")
            ids.extend(i for i in impact.resolve(self.db, t).ids if i not in ids)
        note = decisions.Decision(
            text=_str(args, "text", 2000),
            targets=ids,
            author=args.get("author") if isinstance(args.get("author"), str) else "",
            commit=args.get("commit") if isinstance(args.get("commit"), str) else "",
        )
        # The store is open read-only here; step aside so the note can be written, then reopen.
        self.db.close()
        try:
            return decisions.record(self.store_path, note)
        finally:
            self.db = Store(self.store_path, read_only=True)

    def _learn(self, args: dict) -> dict:
        from . import breaks

        failed = args.get("failed")
        if not isinstance(failed, list) or not failed or not all(isinstance(f, str) for f in failed):
            raise ValueError("failed must be a non-empty list of test ids")
        rev = args.get("rev")
        if rev is not None and not isinstance(rev, str):
            raise ValueError("rev must be a string")
        changed = resolve_diff(self.db, self.repo, rev or None).ids
        tests, unknown = breaks.resolve_tests(self.db, failed[:500])
        self.db.close()
        try:
            return {**breaks.record(self.store_path, changed, tests, rev=rev or ""), "unknown": unknown}
        finally:
            self.db = Store(self.store_path, read_only=True)

    def _diff(self, args: dict) -> dict:
        rev = args.get("rev")
        if rev is not None and not isinstance(rev, str):
            raise ValueError("rev must be a string")
        target = resolve_diff(self.db, self.repo, rev or None)
        return impact.analyse(self.db, target, limit=_int(args, "limit", 10, 100))

    # -- protocol -----------------------------------------------------------
    def handle(self, msg: dict) -> dict | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # notification
            return None
        try:
            if method == "initialize":
                asked = (msg.get("params") or {}).get("protocolVersion")
                return _ok(
                    mid,
                    {
                        "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "blast-radius", "version": __version__},
                    },
                )
            if method == "ping":
                return _ok(mid, {})
            if method == "tools/list":
                return _ok(mid, {"tools": TOOLS})
            if method == "tools/call":
                return _ok(mid, self._call(msg.get("params") or {}))
            return _err(mid, -32601, f"unknown method {method}")
        except Exception as exc:  # never let one request take the server down
            log.exception("request %s failed", method)
            return _err(mid, -32603, str(exc))

    def _call(self, params: dict) -> dict:
        name = params.get("name")
        args = params.get("arguments") or {}
        handler = self.handlers.get(name)
        if handler is None:
            return _tool_result({"error": "unknown_tool", "message": f"no tool named {name}"}, is_error=True)
        try:
            return _tool_result(handler(args))
        except impact.TargetError as exc:
            return _tool_result(exc.to_dict(), is_error=True)
        except (ValueError, RuntimeError, StoreError, relate.Error) as exc:
            return _tool_result({"error": "bad_request", "message": str(exc)}, is_error=True)

    def serve(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                stdout.write(json.dumps(_err(None, -32700, "parse error")) + "\n")
                stdout.flush()
                continue
            reply = self.handle(msg) if isinstance(msg, dict) else _err(None, -32600, "invalid request")
            if reply is not None:
                stdout.write(json.dumps(reply, default=str) + "\n")
                stdout.flush()
        self.db.close()


def _ok(mid: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _tool_result(payload: Any, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload, default=str)}], "isError": is_error}


def _str(args: dict, key: str, max_len: int = 500) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    if len(value) > max_len:
        raise ValueError(f"{key} is too long")
    return value


def _int(args: dict, key: str, default: int, maximum: int) -> int:
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return max(1, min(value, maximum))
