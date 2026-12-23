"""The publication date that anchors relative ``as_of`` expressions."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from principle_graph.dispatch import JevDispatchClient
from principle_graph.extraction import (
    ExtractionRun,
    SequentialExtractor,
    read_publication_date,
)
from principle_graph.extraction_contract import chunk_markdown
from principle_graph.orchestrator import IngestOrchestrator
from principle_graph.reduction import InMemoryGraph


@dataclass
class ToolUse:
    type: str
    name: str
    input: dict


@dataclass
class Response:
    content: list


class FakeMessages:
    def __init__(self, content=()):
        self.content = list(content)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return Response(self.content)


def _reported(value):
    return FakeMessages([ToolUse("tool_use", "report_publication_date", {"published": value})])


CHUNKS = chunk_markdown("# Issue 9, spring 2031\nThe line was sold last year.", "report.md")


def _read(client):
    return read_publication_date(CHUNKS, client, model="m", source_id="report.md")


def test_date_is_read_from_the_file_name_and_opening():
    client = _reported("2031-03-01")
    assert _read(client) == "2031-03-01"
    prompt = client.calls[0]["messages"][0]["content"]
    assert "report.md" in prompt and "Issue 9, spring 2031" in prompt


@pytest.mark.parametrize("client", [
    _reported(""), _reported("spring 2031"), _reported(None), FakeMessages(),
])
def test_unstated_or_unusable_date_is_unknown_not_today(client):
    assert _read(client) == ""


def test_every_chunk_prompt_carries_the_publication_date():
    chunks = chunk_markdown("# One\na\n# Two\nb", "report.md")
    client = FakeMessages()
    SequentialExtractor(client).run(chunks, published="2031-03-01")
    assert all("publication_date: 2031-03-01" in call["messages"][0]["content"]
               for call in client.calls)


@pytest.mark.parametrize("published, sent", [("2031-03-01", "2031-03-01"), ("", "unknown")])
def test_dispatch_state_carries_the_publication_date(published, sent):
    bodies = []

    def transport(url, headers, body, timeout):
        bodies.append(body)
        return b'{"answers": {"repair": {"type": "choice", "choice": "drop_noise"}}}'

    candidate = {"subject": "A", "relation": "borrows", "object": "$1", "evidence": "e"}
    JevDispatchClient(api_key="k", transport=transport).decide(
        candidate, "numeric_endpoint", CHUNKS[0], published=published)
    assert f'"publication_date": "{sent}"'.encode() in bodies[0]


class _Extractor:
    def __init__(self):
        self.published = []

    def run(self, chunks, *, published=""):
        self.published.append(published)
        return ExtractionRun()


class _Store:
    def find_entities(self, name, entity_type):
        return []

    def search_similar(self, embedding, entity_type, limit=10):
        return []

    def structural_corroboration(self, entity, neighbors):
        return None


@pytest.mark.parametrize("override, read, expected, reads, line", [
    ("", "2031-03-01", "2031-03-01", 1, "publication date: 2031-03-01 (from document)"),
    ("2030-01-05", "2031-03-01", "2030-01-05", 0, "publication date: 2030-01-05 (--published)"),
    ("", "", "", 1, "publication date: unknown"),
])
def test_ingest_reads_the_date_once_unless_overridden(
        tmp_path, override, read, expected, reads, line):
    source = tmp_path / "report.md"
    source.write_text("# One\na\n# Two\nb", encoding="utf-8")
    calls = []

    def date_reader(chunks, source_id):
        calls.append(source_id)
        return read

    extractor = _Extractor()
    result = IngestOrchestrator(
        extractor, _Store(), None, InMemoryGraph(),
        date_reader=date_reader, published=override).run(source)
    assert extractor.published == [expected]
    assert len(calls) == reads
    assert line in result.stats.render()
