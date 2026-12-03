import io
import json

import pytest

from blast_radius.mcp_server import TOOLS, Server


@pytest.fixture()
def server(store_path, repo):
    s = Server(store_path, repo=str(repo))
    yield s
    s.db.close()


def call(server, name, **arguments):
    reply = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    result = reply["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


def test_initialize_and_list(server):
    init = server.handle(
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
    )
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert [t["name"] for t in listed["result"]["tools"]] == [t["name"] for t in TOOLS]
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_tools(server):
    is_error, data = call(server, "blast_radius", target="normalize", limit=2)
    assert not is_error and data["target"]["query"] == "shop.core:normalize"
    assert len(data["dependents"]["items"]) == 2
    is_error, data = call(server, "find_code", query="monthly summary")
    assert not is_error and data[0]["id"] == "shop.reports:monthly"
    is_error, data = call(server, "hotspots", limit=3)
    assert not is_error and len(data) <= 3
    is_error, data = call(server, "hidden_coupling", limit=5)
    assert not is_error and isinstance(data, list)


def test_tool_errors_are_results_not_crashes(server):
    is_error, data = call(server, "blast_radius", target="_write")
    assert is_error and data["error"] == "ambiguous_target"
    is_error, data = call(server, "blast_radius", target=5)
    assert is_error and data["error"] == "bad_request"
    is_error, data = call(server, "blast_radius", target="parse", limit="lots")
    assert is_error
    is_error, data = call(server, "blast_radius_of_diff", rev="--output=/tmp/pwned")
    assert is_error and "refusing" in data["message"]
    is_error, data = call(server, "nope")
    assert is_error and data["error"] == "unknown_tool"


def test_serve_loop(server):
    lines = (
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                "not json",
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "nope"}),
            ]
        )
        + "\n"
    )
    out = io.StringIO()
    server.serve(io.StringIO(lines), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert replies[0] == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert replies[1]["error"]["code"] == -32700
    assert replies[2]["error"]["code"] == -32601


def test_record_decision_round_trip(scratch_store, repo):
    server = Server(scratch_store, repo=str(repo))
    try:
        is_error, data = call(server, "record_decision", targets=["normalize"], text="Lower-case keys for the API.")
        assert not is_error and data["in_graph"]
        is_error, data = call(server, "blast_radius", target="normalize")
        assert data["decisions"]["items"][0]["text"] == "Lower-case keys for the API."
        is_error, data = call(server, "search_decisions", query="lower case keys")
        assert not is_error and data[0]["about"] == ["shop.core:normalize"]
        is_error, data = call(server, "record_decision", targets="normalize", text="x")
        assert is_error and data["error"] == "bad_request"
    finally:
        server.db.close()


def test_record_test_failures(scratch_store, repo, tmp_path):
    import shutil

    work = tmp_path / "work"
    shutil.copytree(repo, work)
    core = work / "src/shop/core.py"
    core.write_text(core.read_text().replace("k.lower()", "k.upper()"))
    server = Server(scratch_store, repo=str(work))
    try:
        is_error, data = call(server, "record_test_failures", failed=["tests/test_api.py::test_handle", "nope"])
        assert not is_error and data["failed"] == 1 and data["unknown"] == ["nope"]
        is_error, data = call(server, "blast_radius", target="normalize")
        assert data["tests"]["items"][0]["broke_before"] == 1
    finally:
        server.db.close()
