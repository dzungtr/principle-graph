"""The plain HTTP API beside the MCP endpoint, over real sockets and fake backends."""
from __future__ import annotations

import http.client
import json
import threading
import time
from contextlib import contextmanager

import anyio
import pytest
from mcp import Client

from principle_graph import serve
from principle_graph.neo4j import Neo4jLedger
from principle_graph.queries import GraphQueries
from test_ingest_content import TEXT, _Backends, _Gated, _replies
from test_orchestrator import FakeMessages
from test_serve import (
    ENTITY_HIT, EVENT_HIT, EXISTS, LINK, _Driver, _Embedder, _ledger_record)
from test_serve_fact_check import _LLM, _Ledger, _Searcher, _row

JSON = {"Content-Type": "application/json"}
INGEST = {"content": TEXT, "source_id": "doc.md"}


def _server(*, driver=None, embedder=_Embedder(), ledger=None, ingest=None,
            searcher=None, llm=None):
    driver = driver or _Driver()
    return serve.build_server(serve.Services(
        queries=GraphQueries(driver, "neo4j", embedder, seed_similarity=0.6),
        ledger=ledger or Neo4jLedger(driver), ingest=ingest,
        fact_checker=serve.FactChecker(searcher or _Searcher(), llm or _LLM(), "m")))


@contextmanager
def _live(server):
    listener = serve.bind(0)
    http_server = serve.http_server(server, listener)
    thread = threading.Thread(target=http_server.run, kwargs={"sockets": [listener]})
    thread.start()
    try:
        _wait(lambda: http_server.started)
        yield http_server, listener.getsockname()[1]
    finally:
        http_server.should_exit = True
        thread.join(10)
        listener.close()


def _wait(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


def _send(port, path, body, headers=JSON):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("POST", path, body, headers)
    return connection


def _post(port, method, body=b"{}", headers=JSON):
    connection = _send(port, f"/api/{method}",
                       json.dumps(body) if isinstance(body, dict) else body, headers)
    response = connection.getresponse()
    status, content = response.status, json.loads(response.read())
    connection.close()
    return status, content


def _over_mcp(port, method, arguments):
    async def run():
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            return await client.call_tool(method, arguments)
    return anyio.run(run)


def _reads(_tmp_path):
    return _server(driver=_Driver({
        "entity_embedding": [ENTITY_HIT], "extraction_evidence_embedding": [EVENT_HIT],
        **EXISTS, "-[r]-(n:Entity)": [LINK],
        "FROM_SOURCE": [_ledger_record(n) for n in range(60)]}))


CALLS = {
    "search_entities": (_reads, {"term": "fed"}),
    "search_events": (_reads, {"term": "rates", "top_k": 3}),
    "get_entity": (_reads, {"element_id": "4:x:1"}),
    "get_provenance": (_reads, {"source_id": "doc"}),
    "ingest": (lambda tmp_path: _server(ingest=_Backends(tmp_path).ingest()), INGEST),
    "fact_check": (lambda _: _server(ledger=_Ledger([_row(1)])), {"source_id": "doc"}),
}


@pytest.mark.parametrize("method", CALLS)
def test_each_method_returns_what_its_mcp_tool_returns(tmp_path, method):
    build, arguments = CALLS[method]
    with _live(build(tmp_path)) as (_, port):
        over_mcp = _over_mcp(port, method, arguments)
    with _live(build(tmp_path)) as (_, port):
        over_api = _post(port, method, arguments)

    assert not over_mcp.is_error
    assert over_api == (200, over_mcp.structured_content)


def test_every_registered_tool_is_a_method():
    server = _server()

    @server.tool()
    def added_later(word: str = "default") -> dict[str, str]:
        return {"word": word}

    names = {tool.name for tool in anyio.run(server.list_tools)}
    assert names == {*CALLS, "added_later"}
    with _live(server) as (_, port):
        assert _post(port, "added_later") == (200, {"word": "default"})
        assert _post(port, "added_later", b"") == (200, {"word": "default"})


# --- errors ------------------------------------------------------------------


@pytest.mark.parametrize("body", [b"{", b"\xff", b"[" * 100_000, b"[]", b"null", b'"x"'])
def test_a_body_that_is_not_a_json_object_is_400(body):
    with _live(_server()) as (_, port):
        status, content = _post(port, "search_entities", body)

    assert status == 400
    assert list(content) == ["error"] and content["error"]


def _failing(error):
    def ingest(*_args):
        raise error
    return ingest


@pytest.mark.parametrize(("method", "arguments", "status", "services"), [
    ("search_entities", {}, 400, {}),
    ("search_entities", {"term": "x", "top_k": 101}, 400, {}),
    ("get_entity", {"element_id": "4:x:1", "view": "links"}, 400, {}),
    ("fact_check", {}, 400, {}),
    ("fact_check", {"source_id": "a", "domain": "b"}, 400, {}),
    ("get_entity", {"element_id": "4:x:404"}, 404, {}),
    ("search_entities", {"term": "x"}, 500, {"embedder": _Embedder(None)}),
    ("get_provenance", {"source_id": "doc"}, 500, {"driver": _Driver(error="refused")}),
    ("ingest", INGEST, 500, {"ingest": _failing(ConnectionError("down"))}),
    ("ingest", INGEST, 500, {"ingest": _failing(ValueError("bad model reply"))}),
    ("fact_check", {"source_id": "doc"}, 500,
     {"ledger": _Ledger([_row(1)]), "llm": _LLM(ValueError("bad verdict"))}),
])
def test_a_failed_call_has_the_mcp_message_and_a_status(method, arguments, status, services):
    with _live(_server(**services)) as (_, port):
        over_mcp = _over_mcp(port, method, arguments)
        over_api = _post(port, method, arguments)

    assert over_mcp.is_error
    assert over_api == (status, {"error": over_mcp.content[0].text})


@pytest.mark.parametrize(("arguments", "overrides", "status"), [
    ({"source_id": "a:b"}, {}, 400),
    ({"content": " "}, {}, 400),
    ({}, {"api_key": ""}, 500),
])
def test_ingest_tells_a_bad_argument_from_a_bad_server(tmp_path, arguments, overrides, status):
    with _live(_server(ingest=_Backends(tmp_path).ingest(**overrides))) as (_, port):
        assert _post(port, "ingest", {**INGEST, **arguments})[0] == status


def test_an_unknown_method_is_404():
    with _live(_server()) as (_, port):
        assert _post(port, "reset") == (404, {"error": "Unknown tool: reset"})


def test_a_malformed_row_is_500_not_a_bad_argument():
    row = {**ENTITY_HIT, "score": "not a number"}
    with _live(_server(driver=_Driver({"entity_embedding": [row]}))) as (_, port):
        assert _post(port, "search_entities", {"term": "x"})[0] == 500


def test_a_crash_is_500_without_its_details():
    server = _server()

    @server.tool()
    def crash() -> dict[str, str]:
        raise RuntimeError("secret detail")

    with _live(server) as (_, port):
        assert _post(port, "crash") == (500, {"error": "Error executing tool crash"})


def test_a_result_that_breaks_the_output_schema_is_500_not_a_bad_argument():
    server = _server()

    @server.tool()
    def broken() -> dict[str, int]:
        return {"count": "many"}

    with _live(server) as (_, port):
        assert _post(port, "broken")[0] == 500


# --- request checks ----------------------------------------------------------


@pytest.mark.parametrize(("headers", "status"), [
    ({**JSON, "Host": "evil.example"}, 421),
    ({**JSON, "Host": "evil.example:80"}, 421),
    ({**JSON, "Origin": "http://evil.example"}, 403),
    ({**JSON, "Origin": "null"}, 403),
    ({"Content-Type": "text/plain"}, 400),
    ({}, 400),
])
def test_a_refused_request_gets_the_mcp_status_and_runs_nothing(headers, status):
    ran = []
    with _live(_server(ingest=lambda *args: ran.append(args))) as (_, port):
        connection = _send(port, "/mcp", b"{}", {"Accept": "application/json", **headers})
        assert connection.getresponse().status == status
        connection.close()
        refused, content = _post(port, "ingest", INGEST, headers)

    assert (refused, list(content), ran) == (status, ["error"], [])


def test_local_host_names_and_origins_are_accepted():
    with _live(_server()) as (_, port):
        headers = {**JSON, "Host": f"localhost:{port}", "Origin": f"http://localhost:{port}"}
        assert _post(port, "get_provenance", {"source_id": "x"}, headers)[0] == 200


@pytest.mark.parametrize("chunked", [False, True])
def test_a_body_over_4_mib_is_413(chunked):
    body = json.dumps({"content": "x" * (4 * 1024 * 1024), "source_id": "big"}).encode()
    ran = []
    with _live(_server(ingest=lambda *args: ran.append(args))) as (_, port):
        status, content = _post(port, "ingest", iter([body]) if chunked else body)

    assert (status, list(content), ran) == (413, ["error"], [])


def test_a_body_just_under_4_mib_reaches_the_tool():
    received = []

    def ingest(content, *_args):
        received.append(len(content))
        raise ValueError("stop here")

    size = 4 * 1024 * 1024 - 100
    with _live(_server(ingest=ingest)) as (_, port):
        _post(port, "ingest", {"content": "x" * size, "source_id": "big"})

    assert received == [size]


# --- long calls --------------------------------------------------------------


def test_a_disconnect_during_extraction_commits_nothing_and_frees_the_queue(tmp_path):
    gated = _Gated()
    backends = _Backends(tmp_path, client=gated)
    with _live(_server(ingest=backends.ingest())) as (_, port):
        connection = _send(port, "/api/ingest", json.dumps(INGEST))
        _wait(gated.started.is_set)
        connection.close()
        time.sleep(0.2)  # the server must see the disconnect before the model replies
        gated.gate.set()
        backends.client = FakeMessages([])
        status, _ = _post(port, "ingest", INGEST)

    assert status == 200
    assert backends.graph.edges == {}
    assert len(gated.calls) == 1 and len(backends.results) == 1


def test_a_disconnect_during_a_fact_check_appends_nothing():
    ledger, searching, gate = _Ledger([_row(1), _row(2)]), threading.Event(), threading.Event()

    def block(_count):
        searching.set()
        gate.wait(5)

    searcher = _Searcher(on_search=block)
    with _live(_server(ledger=ledger, searcher=searcher)) as (_, port):
        connection = _send(port, "/api/fact_check", json.dumps({"source_id": "doc"}))
        _wait(searching.is_set)
        connection.close()
        time.sleep(0.2)
        gate.set()

    assert len(searcher.queries) == 1
    assert ledger.saved == []


def test_a_server_stopped_mid_ingest_commits_nothing(tmp_path):
    gated = _Gated()
    backends = _Backends(tmp_path, client=gated)
    with _live(_server(ingest=backends.ingest())) as (http_server, port):
        http_server.config.timeout_graceful_shutdown = 0.1
        connection = _send(port, "/api/ingest", json.dumps(INGEST))
        _wait(gated.started.is_set)
        http_server.should_exit = True
        time.sleep(0.5)
        gated.gate.set()
    connection.close()

    assert len(gated.calls) == 1
    assert backends.graph.edges == {}


@pytest.mark.parametrize("first", ["mcp", "api"])
def test_ingests_from_mcp_and_the_api_never_overlap(tmp_path, first):
    gated = _Gated()
    backends = _Backends(tmp_path, client=gated)
    done = []

    def over_mcp():
        done.append(not _over_mcp(port, "ingest", INGEST).is_error)

    def over_api():
        done.append(_post(port, "ingest", INGEST)[0] == 200)

    calls = [over_mcp, over_api] if first == "mcp" else [over_api, over_mcp]
    with _live(_server(ingest=backends.ingest())) as (_, port):
        threads = [threading.Thread(target=call) for call in calls]
        threads[0].start()
        _wait(gated.started.is_set)
        backends.client = FakeMessages(_replies(TEXT, "doc.md"))
        threads[1].start()
        time.sleep(0.3)
        assert len(backends.modes) == 1
        gated.gate.set()
        for thread in threads:
            thread.join(10)

    assert done == [True, True]
    assert len(backends.modes) == 2
