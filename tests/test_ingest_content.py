"""The ``ingest`` tool and its use case, over fake model, embedder and graph."""
from __future__ import annotations

import io
import threading
from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
from functools import partial

import anyio
import pytest
from mcp import Client

from principle_graph import runtime, serve
from principle_graph.config import Settings
from principle_graph.extraction import SequentialExtractor
from principle_graph.extraction_contract import chunk_markdown
from principle_graph.ingest import ingest_content, load_content
from principle_graph.llm_gateway import GatewayError
from principle_graph.neo4j import Neo4jLedger
from principle_graph.orchestrator import IngestOrchestrator, load_source
from principle_graph.queries import GraphQueries
from principle_graph.reduction import InMemoryGraph
from principle_graph.schema import PreflightError
from test_ledger_write_path import FakeLedgerGraph
from test_orchestrator import FakeMessages, FakeResponse, FakeStore, ToolUse, _triple

TEXT = "# A\nrates reduce borrowing.\n\n# B\nborrowing is reduced.\n"
STAGES = ["scan", "extract", "extract", "dispatch", "novelty", "resolve", "commit"]


def _replies(text, source_id, override=None):
    """One extraction reply per chunk, each proposing one triple."""
    return [FakeResponse([ToolUse("tool_use", "propose_triple", _triple(
        chunk.source_ref, f"s{n}", "reduces", f"o{n}") | (override or {}))])
        for n, chunk in enumerate(chunk_markdown(text, source_id))]


class _Backends:
    """A fake ``build``: a fresh orchestrator per ingest over one shared graph."""

    def __init__(self, tmp_path, *, graph=None, replies=None, client=None):
        self.graph = graph if graph is not None else InMemoryGraph()
        self.log = str(tmp_path / "rejected.jsonl")
        self.replies = replies if replies is not None else _replies(TEXT, "doc.md")
        self.client = client
        self.modes: list[str] = []
        self.results = []
        self.preflights = 0

    def build(self, repeat_mode):
        self.modes.append(repeat_mode)
        client = self.client or FakeMessages(list(self.replies))
        orchestrator = IngestOrchestrator(
            SequentialExtractor(client), FakeStore(), None, self.graph,
            rejected_log_path=self.log)
        run_chunks = orchestrator.run_chunks

        def recording(*args, **kwargs):
            self.results.append(run_chunks(*args, **kwargs))
            return self.results[-1]

        orchestrator.run_chunks = recording
        return orchestrator

    def preflight(self):
        self.preflights += 1

    def ingest(self, **overrides):
        return partial(ingest_content, **{
            "api_key": "key", "preflight": self.preflight, "build": self.build, **overrides})


def _server(ingest):
    return serve.build_server(serve.Services(
        queries=GraphQueries(None, "neo4j", None, seed_similarity=0.6),
        ledger=Neo4jLedger(None), ingest=ingest))


def _call(server, arguments=None, **kwargs):
    async def run():
        async with Client(server) as client:
            return await client.call_tool(
                "ingest", arguments or {"content": TEXT, "source_id": "doc.md"}, **kwargs)
    return anyio.run(run)


def _message(result):
    assert result.is_error
    return result.content[0].text


async def _until(predicate):
    with anyio.fail_after(5):
        while not predicate():
            await anyio.sleep(0.005)


# --- content loading ---------------------------------------------------------


def test_content_gives_the_same_chunks_as_the_markdown_file(tmp_path):
    path = tmp_path / "cafe\u0301.md"
    path.write_text(TEXT, encoding="utf-8", newline="\r\n")

    assert load_content(TEXT.replace("\n", "\r\n"), "cafe\u0301.md") == load_source(path)
    assert load_content(TEXT, "cafe\u0301.md")[1] == "caf\u00e9.md"


@pytest.mark.parametrize(("content", "source_id"), [
    (TEXT, ""), (TEXT, "   "), (TEXT, "a:b"), (TEXT, "a\nb"), ("", "doc"), (" \n\t", "doc")])
def test_unusable_input_is_refused(content, source_id):
    with pytest.raises(ValueError):
        load_content(content, source_id)


# --- the use case ------------------------------------------------------------


@pytest.mark.parametrize(("arguments", "overrides", "expected"), [
    ({"source_id": " "}, {}, "source id"),
    ({"source_id": "a:b"}, {}, "source id"),
    ({"content": ""}, {}, "content is empty"),
    ({"repeat_mode": "replace"}, {}, "repeat_mode"),
    ({}, {"api_key": ""}, "OPENROUTER_API_KEY"),
])
def test_bad_requests_fail_before_any_backend_is_touched(
        tmp_path, arguments, overrides, expected):
    backends = _Backends(tmp_path)

    message = _message(_call(_server(backends.ingest(**overrides)),
                             {"content": TEXT, "source_id": "doc.md", **arguments}))

    assert expected in message
    assert (backends.preflights, backends.modes) == (0, [])


def test_bad_repeat_mode_is_refused_by_the_use_case(tmp_path):
    backends = _Backends(tmp_path)

    with pytest.raises(ValueError, match="repeat mode"):
        backends.ingest()(TEXT, "doc.md", "replace", None)
    assert (backends.preflights, backends.modes) == (0, [])


def test_failed_preflight_stops_before_any_model_call(tmp_path):
    backends = _Backends(tmp_path)

    def down():
        raise PreflightError("Neo4j unreachable at bolt://x", remediation="pg check")

    assert "Neo4j unreachable at bolt://x" in _message(
        _call(_server(backends.ingest(preflight=down))))
    assert backends.modes == []


def test_pipeline_failure_reaches_the_agent_with_its_cause(tmp_path):
    class _Down:
        def create(self, **_kwargs):
            raise GatewayError("LLM gateway request failed: connection refused")

    backends = _Backends(tmp_path, client=_Down())

    assert "connection refused" in _message(_call(_server(backends.ingest())))
    assert backends.graph.edges == {}


def test_ingest_commits_and_reports_what_it_committed(tmp_path):
    backends = _Backends(tmp_path)
    out = io.StringIO()

    with redirect_stdout(out):
        result = _call(_server(backends.ingest()))

    assert out.getvalue() == ""
    assert result.structured_content == {
        "source_id": "doc.md", "status": "committed",
        "counts": {"chunks": 2, "extracted_candidates": 2, "committed_entities": 4,
                   "committed_edges": 2, "committed_states": 0, "contract_rejected": 0,
                   "filtered_noise": 0, "filtered_common_sense": 0},
        "new_entities": [{"name": name, "type": "concept"}
                         for name in ("s0", "o0", "s1", "o1")],
        "new_edges": [{"subject": f"s{n}", "relation": "REDUCES", "object": f"o{n}",
                       "confidence": 0.9} for n in (0, 1)],
        "confidence_changes": [], "rejections": [], "notes": []}
    assert set(backends.graph.edges) == {("s0", "REDUCES", "o0"), ("s1", "REDUCES", "o1")}
    assert backends.modes == ["keep-first"]


def test_stats_match_pg_ingest_of_the_same_file(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text(TEXT, encoding="utf-8")
    by_file, by_content = _Backends(tmp_path), _Backends(tmp_path)

    by_file.build("keep-first").run(path)
    by_content.ingest()(TEXT, "doc.md", "keep-first", None)

    first, second = (b.results[0].stats for b in (by_file, by_content))
    assert replace(first, elapsed_seconds=0) == replace(second, elapsed_seconds=0)


def test_same_content_and_id_twice_adds_no_ledger_rows(tmp_path):
    backends = _Backends(tmp_path, graph=FakeLedgerGraph())
    server = _server(backends.ingest())

    _call(server)
    rows = list(backends.graph.rows)
    second = _call(server)

    assert len(rows) == 2 and backends.graph.rows == rows
    assert not second.is_error
    assert second.structured_content["new_edges"] == []


def test_all_candidates_refused_is_an_outcome_not_an_error(tmp_path):
    backends = _Backends(tmp_path, replies=_replies(TEXT, "doc.md", {"confidence": 2}))

    result = _call(_server(backends.ingest()))

    content = result.structured_content
    assert not result.is_error
    assert content["status"] == "all_rejected"
    assert content["counts"]["contract_rejected"] == 2
    assert content["counts"]["committed_edges"] == 0
    [rejection] = content["rejections"]
    assert rejection["count"] == 2 and "confidence" in rejection["reason"]


def test_delta_lists_are_capped_and_counts_are_not(tmp_path):
    ref = chunk_markdown("# A\nx\n", "doc")[0].source_ref
    reply = FakeResponse([ToolUse("tool_use", "propose_triple",
                                  _triple(ref, f"s{n}", "reduces", f"o{n}"))
                          for n in range(150)])
    backends = _Backends(tmp_path, replies=[reply])

    content = _call(_server(backends.ingest()),
                    {"content": "# A\nx\n", "source_id": "doc"}).structured_content

    assert content["counts"]["committed_edges"] == 150
    assert content["counts"]["committed_entities"] == 300
    assert len(content["new_edges"]) == len(content["new_entities"]) == 100


# --- progress, queueing and cancellation -------------------------------------


def test_progress_names_each_stage_in_order_ending_at_commit(tmp_path):
    backends = _Backends(tmp_path)
    seen = []

    backends.ingest()(TEXT, "doc.md", "keep-first", lambda *call: seen.append(call))

    assert [stage for stage, _, _ in seen] == STAGES
    assert [call[1:] for call in seen if call[0] == "extract"] == [(0, 2), (1, 2)]


def test_progress_is_never_reported_inside_the_commit(tmp_path):
    class _Transactional(InMemoryGraph):
        open = False

        def transaction(self, *_joined):
            self.open = True
            return nullcontext()

    backends = _Backends(tmp_path, graph=_Transactional())
    inside = []

    backends.ingest()(TEXT, "doc.md", "keep-first",
                      lambda stage, *_: inside.append(backends.graph.open))

    assert backends.graph.open and not any(inside)


@pytest.mark.parametrize("stage", sorted(set(STAGES)))
def test_an_error_from_on_progress_leaves_the_graph_unchanged(tmp_path, stage):
    backends = _Backends(tmp_path)

    def stop(current, *_):
        if current == stage:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        backends.ingest()(TEXT, "doc.md", "keep-first", stop)

    assert backends.graph.edges == {} and backends.graph.entities == []


class _Gated(FakeMessages):
    """Blocks the first model call until ``gate`` opens."""

    def __init__(self):
        super().__init__(_replies(TEXT, "doc.md"))
        self.started, self.gate = threading.Event(), threading.Event()

    def create(self, **kwargs):
        self.started.set()
        assert self.gate.wait(5)
        return super().create(**kwargs)


def test_concurrent_calls_run_one_after_the_other_and_the_waiter_hears(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "run_long", partial(serve.run_long, heartbeat=0.01))
    first = _Gated()
    backends = _Backends(tmp_path, client=first)
    server = _server(backends.ingest())
    messages, results = [], []

    async def on_progress(_progress, _total, message):
        messages.append(message)

    async def run():
        async with Client(server) as client:
            async def call(callback=None):
                results.append(await client.call_tool(
                    "ingest", {"content": TEXT, "source_id": "doc.md"},
                    progress_callback=callback))

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(call)
                await _until(first.started.is_set)
                backends.client = FakeMessages(_replies(TEXT, "doc.md"))
                tasks.start_soon(call, on_progress)
                await _until(lambda: "waiting" in messages)
                assert len(backends.modes) == 1
                first.gate.set()

    anyio.run(run)

    assert len(backends.modes) == 2
    assert [result.is_error for result in results] == [False, False]


def test_cancel_during_extraction_commits_nothing_and_frees_the_queue(tmp_path):
    gated = _Gated()
    backends = _Backends(tmp_path, client=gated)
    server = _server(backends.ingest())

    async def run():
        async with Client(server) as client:
            arguments = {"content": TEXT, "source_id": "doc.md"}
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(client.call_tool, "ingest", arguments)
                await _until(gated.started.is_set)
                tasks.cancel_scope.cancel()
                # Open the gate only once the server has had the cancellation.
                with anyio.CancelScope(shield=True):
                    await anyio.sleep(0.1)
                    gated.gate.set()
            backends.client = FakeMessages([])
            with anyio.fail_after(5):
                return await client.call_tool("ingest", arguments)

    result = anyio.run(run)

    assert not result.is_error
    assert backends.graph.edges == {}
    assert len(gated.calls) == 1 and len(backends.results) == 1


# --- the server and its wiring -----------------------------------------------


def test_the_tool_is_a_write_and_warns_the_agent():
    async def run():
        async with Client(_server(None)) as client:
            return (await client.list_tools()).tools

    [tool] = [tool for tool in anyio.run(run) if tool.name == "ingest"]

    assert not (tool.annotations and tool.annotations.read_only_hint)
    assert tool.output_schema
    description = " ".join(tool.description.split())
    assert "one stable source_id per document" in description
    assert "inflates confidence" in description
    assert "commits immediately and cannot be undone" in description
    for caveat in (
            "describe the proposed delta, not a diff of the graph",
            "new_entities includes entities that already existed",
            "may be stored under another name or direction",
            "can list edges or confidence changes although the stored claims were left alone"):
        assert caveat in description
    assert tool.input_schema["required"] == ["content", "source_id"]
    assert tool.input_schema["properties"]["repeat_mode"]["enum"] == [
        "keep-first", "refresh"]


def test_one_megabyte_of_content_is_accepted_over_http():
    received = []

    def ingest(content, source_id, repeat_mode, on_progress):
        received.append(len(content))
        raise ValueError("stop here")

    listener = serve.bind(0)
    http_server = serve.http_server(_server(ingest), listener)
    thread = threading.Thread(target=http_server.run, kwargs={"sockets": [listener]})
    thread.start()

    async def run():
        await _until(lambda: http_server.started)
        async with Client(serve.url(listener)) as client:
            return await client.call_tool(
                "ingest", {"content": "x" * 1_000_000, "source_id": "big"})

    try:
        result = anyio.run(run)
    finally:
        http_server.should_exit = True
        thread.join(10)
        listener.close()

    assert received == [1_000_000], result.content


def test_wiring_takes_the_repeat_mode_from_the_call_and_builds_afresh(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    monkeypatch.setenv("PG_REPEAT_MODE", "refresh")
    throwaway, shared, built, preflighted = object(), object(), [], []
    monkeypatch.setattr(runtime, "connect", lambda _settings: throwaway)
    monkeypatch.setattr(runtime.schema, "preflight",
                        lambda connect, **_: preflighted.append(connect()))

    class _Stop(Exception):
        pass

    def build_ingest(settings, driver, embedder, **kwargs):
        built.append((driver, embedder, kwargs))
        raise _Stop

    monkeypatch.setattr(runtime, "build_ingest", build_ingest)
    ingest = runtime.build_content_ingest(Settings.from_env(), shared)

    for _ in range(2):
        with pytest.raises(_Stop):
            ingest(TEXT, "doc", "keep-first", None)

    assert preflighted == [throwaway, throwaway]
    (driver, first, kwargs), (_, second, _) = built
    assert driver is shared and first is not second
    assert kwargs["repeat_mode"] == "keep-first"
    assert kwargs["novelty_filter"] is not None and kwargs["dispatcher"] is not None
