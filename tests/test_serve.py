"""The MCP read tools, driven through the SDK's in-memory client over fake backends."""
from __future__ import annotations

import http.client
import io
import json
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

import anyio
import pytest
from mcp import Client

from principle_graph import serve
from principle_graph.cli import main
from principle_graph.neo4j import Neo4jLedger
from principle_graph.queries import GraphQueries

_SRC = Path(__file__).resolve().parents[1] / "src"


class _Session:
    def __init__(self, driver):
        self._driver = driver

    def run(self, query, **params):
        if self._driver.error:
            raise ConnectionError(self._driver.error)
        self._driver.params.append(params)
        for keyword, rows in self._driver.rows.items():
            if keyword == params.get("index") or keyword in query:
                return iter([dict(row) for row in rows])
        return iter([])

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None


class _Driver:
    def __init__(self, rows=None, error=None):
        self.rows = rows or {}
        self.error = error
        self.params = []

    def session(self, database=None):
        return _Session(self)


class _Embedder:
    def __init__(self, vector=(0.1, 0.2)):
        self.vector = vector

    def embed(self, _text):
        return self.vector


def _server(driver, embedder=_Embedder()):
    return serve.build_server(serve.Services(
        queries=GraphQueries(driver, "neo4j", embedder, seed_similarity=0.6),
        ledger=Neo4jLedger(driver), ingest=None))


def _call(server, name, arguments):
    async def run():
        async with Client(server) as client:
            return await client.call_tool(name, arguments)
    return anyio.run(run)


def _message(result):
    assert result.is_error
    return result.content[0].text


ENTITY_HIT = {"element_id": "4:x:1", "label": "Entity", "name": "Fed", "type": "org",
              "relation": None, "evidence": None, "source_ref": None,
              "confidence": None, "score": 0.9}
EVENT_HIT = {"element_id": "4:x:9", "label": "ExtractionEvent", "relation": "CAUSES",
             "evidence": "rates rose", "source_ref": "book:1", "confidence": 0.8,
             "score": 0.7, "subject_id": "4:x:1", "subject_name": "Fed",
             "subject_type": "org", "subject_edge": "REPORTED", "object_id": None,
             "object_name": None, "object_type": None, "object_edge": None}
LINK = {"relation": "CAUSES", "direction": "outgoing", "element_id": "4:x:2",
        "name": "Rates", "type": "topic", "confidence": 0.6, "scope_conditions": "in 2020"}
STATE = {"element_id": "4:x:3", "state_key": "rate", "value": "5", "unit": "%",
         "as_of": "2020", "confidence": 0.5, "source_ref": "book:2"}
EVENT = {"element_id": "4:x:9", "label": "ExtractionEvent", "relation": "REPORTED",
         "raw_relation": "drives", "evidence": "rates rose", "source_ref": "book:1",
         "confidence": 0.8}
EXISTS = {"RETURN elementId(e) AS element_id": [{"element_id": "4:x:1"}]}


def _ledger_record(n, source_ref="doc:1"):
    return {"subject": f"s{n:03d}", "relation": "CAUSES", "object": "o",
            "source_ref": source_ref, "confidence": 0.5, "evidence": f"ev{n}",
            "scope_conditions": None, "domain": None}


def test_lists_exactly_the_served_tools_with_only_the_reads_marked_read_only():
    async def run():
        async with Client(_server(_Driver())) as client:
            return (await client.list_tools()).tools

    tools = anyio.run(run)

    assert sorted(tool.name for tool in tools) == [
        "fact_check", "get_entity", "get_provenance", "ingest", "search_entities",
        "search_events"]
    assert sorted(tool.name for tool in tools
                  if tool.annotations and tool.annotations.read_only_hint) == [
        "get_entity", "get_provenance", "search_entities", "search_events"]
    assert all(tool.output_schema for tool in tools)


def test_search_entities_returns_structured_hits():
    result = _call(_server(_Driver({"entity_embedding": [ENTITY_HIT]})),
                   "search_entities", {"term": "fed"})

    assert result.structured_content == {"query": "fed", "results": [
        {"element_id": "4:x:1", "name": "Fed", "type": "org", "score": 0.9}]}


def test_search_events_returns_structured_hits():
    result = _call(_server(_Driver({"extraction_evidence_embedding": [EVENT_HIT]})),
                   "search_events", {"term": "rates"})

    hit = result.structured_content["results"][0]
    assert hit["subject"] == {"element_id": "4:x:1", "name": "Fed", "type": "org",
                              "edge": "REPORTED"}
    assert hit["object"] is None
    assert (hit["evidence"], hit["confidence"], hit["score"]) == ("rates rose", 0.8, 0.7)


def test_search_events_returns_state_hits_with_their_state():
    state_hit = dict(EVENT_HIT, element_id="4:x:8", label="StateEvent", relation="",
                     subject_edge="HAS_STATE_EVENT", state_key="rate", value="5",
                     unit="%", as_of="2020")

    result = _call(_server(_Driver({"state_evidence_embedding": [state_hit]})),
                   "search_events", {"term": "rates"})

    hit = result.structured_content["results"][0]
    assert hit["subject"]["edge"] == "HAS_STATE_EVENT"
    assert hit["object"] is None
    assert (hit["state_key"], hit["value"], hit["unit"], hit["as_of"]) == (
        "rate", "5", "%", "2020")


@pytest.mark.parametrize(("view", "keyword", "row"), [
    ("entities", "-[r]-(n:Entity)", LINK),
    ("states", "HAS_STATE_EVENT", STATE),
    ("events", "ev:ExtractionEvent", EVENT),
])
def test_get_entity_returns_each_view(view, keyword, row):
    result = _call(_server(_Driver({**EXISTS, keyword: [row]})),
                   "get_entity", {"element_id": "4:x:1", "view": view})

    assert result.structured_content == {
        "element_id": "4:x:1", "view": view, "results": [row]}


def test_get_provenance_pages_every_row_exactly_once():
    records = [_ledger_record(n) for n in range(120)]
    server = _server(_Driver({"FROM_SOURCE": records[::-1]}))
    offset, subjects = 0, []
    while offset is not None:
        content = _call(server, "get_provenance",
                        {"source_id": "doc", "offset": offset}).structured_content
        assert content["total"] == 120
        subjects.extend(row["subject"] for row in content["results"])
        offset = content["next_offset"]

    assert subjects == [record["subject"] for record in records]


def test_get_provenance_row_fields_and_nfc_source_id():
    driver = _Driver({"FROM_SOURCE": [_ledger_record(1)]})

    content = _call(_server(driver), "get_provenance",
                    {"source_id": "cafe\u0301"}).structured_content

    assert content["source_id"] == "caf\u00e9"
    assert driver.params == [{"source_id": "caf\u00e9"}]
    assert sorted(content["results"][0]) == [
        "confidence", "domain", "evidence", "object", "relation", "scope_conditions",
        "source_ref", "subject"]


def test_unknown_source_is_an_empty_page():
    content = _call(_server(_Driver()), "get_provenance",
                    {"source_id": "nope"}).structured_content

    assert content == {"source_id": "nope", "results": [], "total": 0, "next_offset": None}


@pytest.mark.parametrize("tool", ["search_entities", "search_events"])
def test_missing_embedder_is_a_readable_error(tool):
    message = _message(_call(_server(_Driver(), _Embedder(None)), tool, {"term": "x"}))

    assert "Embedder unavailable; cannot embed the query term." in message


def test_unknown_entity_is_a_readable_error():
    message = _message(_call(_server(_Driver()), "get_entity", {"element_id": "4:x:404"}))

    assert "Entity not found: 4:x:404" in message


@pytest.mark.parametrize(("tool", "arguments"), [
    ("search_entities", {"term": "x"}),
    ("search_events", {"term": "x"}),
    ("get_entity", {"element_id": "4:x:1"}),
    ("get_provenance", {"source_id": "doc"}),
])
def test_driver_failure_is_reported_and_the_server_recovers(tool, arguments):
    driver = _Driver(dict(EXISTS), error="connection refused")
    server = _server(driver)

    assert "Neo4j query failed: connection refused" in _message(_call(server, tool, arguments))
    driver.error = None
    assert not _call(server, tool, arguments).is_error


@pytest.mark.parametrize(("tool", "arguments"), [
    ("search_entities", {"term": "x", "top_k": 0}),
    ("search_events", {"term": "x", "top_k": 101}),
    ("get_entity", {"element_id": "4:x:1", "view": "links"}),
    ("get_provenance", {"source_id": "doc", "offset": -1}),
    ("get_provenance", {"source_id": "doc", "limit": 101}),
])
def test_out_of_range_arguments_are_refused_before_any_query(tool, arguments):
    driver = _Driver()

    assert _call(_server(driver), tool, arguments).is_error
    assert driver.params == []


# --- HTTP transport and `pg serve` -------------------------------------------


def _status(port, **headers):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("POST", "/mcp", body, {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", **headers})
    status = connection.getresponse().status
    connection.close()
    return status


@contextmanager
def _serving(host):
    listener = serve.bind(0, host)
    http_server = serve.http_server(_server(_Driver()), listener)
    thread = threading.Thread(target=http_server.run, kwargs={"sockets": [listener]})
    thread.start()
    deadline = time.monotonic() + 10
    while not http_server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    try:
        yield listener.getsockname()[1]
    finally:
        http_server.should_exit = True
        thread.join(10)
        listener.close()


@pytest.fixture
def live_port():
    with _serving("127.0.0.1") as port:
        yield port


def test_serves_the_tools_at_mcp_over_http(live_port):
    async def run():
        async with Client(f"http://127.0.0.1:{live_port}/mcp") as client:
            return await client.call_tool("get_provenance", {"source_id": "doc"})

    assert anyio.run(run).structured_content["total"] == 0


def test_foreign_host_and_origin_are_refused(live_port):
    assert _status(live_port, Host="evil.example") == 421
    assert _status(live_port, Origin="http://evil.example") == 403


def test_binds_loopback_by_default():
    with serve.bind(0) as listener:
        assert listener.getsockname()[0] == "127.0.0.1"
        assert serve.is_loopback(listener)


def _api_status(port, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("POST", "/api/get_provenance", json.dumps({"source_id": "doc"}),
                       {"Content-Type": "application/json", **headers})
    status = connection.getresponse().status
    connection.close()
    return status


@pytest.mark.parametrize("status", [_status, _api_status])
def test_off_loopback_any_host_name_works_but_foreign_origins_are_refused(status):
    with _serving("0.0.0.0") as port:
        accepted = status(port)

        assert accepted not in (403, 421)
        assert status(port, Host="graph.internal:8420") == accepted
        assert status(port, Origin="http://localhost:3000") == accepted
        # DNS rebinding: a web page whose own name was pointed at this server.
        assert status(port, Host="evil.example", Origin="http://evil.example") == 403
        for origin in ("null", "http://localhost.evil.example", "http://["):
            assert status(port, Origin=origin) == 403


def test_the_url_of_an_ipv6_listener_is_bracketed():
    with serve.bind(0, "::1") as listener:
        assert serve.url(listener) == f"http://[::1]:{listener.getsockname()[1]}/mcp"
        assert serve.is_loopback(listener)


@pytest.mark.parametrize("address", ["127.0.0.1", "0.0.0.0"])
def test_port_in_use_exits_non_zero_naming_the_port(address):
    with socket.socket() as taken:
        taken.bind((address, 0))
        taken.listen()
        port = taken.getsockname()[1]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["serve", "--port", str(port)])

    assert code == 1
    assert str(port) in err.getvalue()
    assert out.getvalue() == ""


@pytest.mark.parametrize(("arguments", "address", "warned"), [
    ([], "127.0.0.1", False), (["--host", "0.0.0.0"], "0.0.0.0", True)])
def test_serve_warns_only_when_others_can_reach_it(monkeypatch, tmp_path, arguments, address, warned):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(serve, "run", lambda _settings, listener: listener.close())
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["serve", "--port", "0", *arguments])

    assert code == 0
    assert f"http://{address}:" in out.getvalue()
    assert ("no authentication" in err.getvalue()) is warned


# An empty value is what an unset shell variable gives; it must not open every address.
@pytest.mark.parametrize("host", ["", "no-such-host.invalid", "192.0.2.1"])
def test_a_host_that_cannot_be_bound_exits_non_zero(host):
    err = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        assert main(["serve", "--port", "0", "--host", host]) == 1

    assert "Cannot serve" in err.getvalue()


def test_serve_prints_url_and_absolute_paths_until_interrupted(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PG_REJECTED_LOG_PATH", raising=False)

    def interrupted(_settings, listener):
        listener.close()
        raise KeyboardInterrupt

    monkeypatch.setattr(serve, "run", interrupted)
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["serve", "--port", "0"])

    text = out.getvalue()
    assert code == 0
    assert "http://127.0.0.1:" in text and "/mcp" in text
    assert "/api/<method>" in text
    assert str(tmp_path.resolve() / ".pg" / "rejected.jsonl") in text
    assert str(tmp_path.resolve() / ".pg" / "relation-registry.yaml") in text


def test_serve_refuses_an_impossible_port():
    with redirect_stderr(io.StringIO()), pytest.raises(SystemExit) as exit_info:
        main(["serve", "--port", "65536"])

    assert exit_info.value.code == 2


def test_importing_the_cli_does_not_import_mcp():
    script = (f"import sys; sys.path.insert(0, {str(_SRC)!r}); "
              "import principle_graph.cli; "
              "sys.exit(any(m == 'mcp' or m.startswith('mcp.') for m in sys.modules))")

    assert subprocess.run([sys.executable, "-c", script]).returncode == 0
