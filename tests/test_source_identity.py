"""Source ids come from filenames: ordinary names ingest, others fail early."""
from __future__ import annotations

import io
import unicodedata

import pytest

from principle_graph import cli
from principle_graph.neo4j import Neo4jGraphWriter
from principle_graph.orchestrator import IngestOrchestrator, load_source
from principle_graph.reduction import GraphEdge

from test_source_provenance import _FakeDriver

SPACED = "009TooLong - Autumn 2026 - p11-p15.md"


def _source(tmp_path, name):
    path = tmp_path / name
    path.write_text("# A\nrates reduce borrowing.\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("name", [SPACED, "Économie – résumé (v2).md", "経済.md", "book-1.md"])
def test_ordinary_filename_is_the_source_id(tmp_path, name):
    chunks, source_id = load_source(_source(tmp_path, name))
    assert source_id == name
    assert chunks[0].source_ref == f"{name}:chunk-1"


def test_decomposed_filename_gets_the_composed_source_id(tmp_path):
    composed = "résumé.md"
    _chunks, source_id = load_source(
        _source(tmp_path, unicodedata.normalize("NFD", composed)))
    assert source_id == composed


def test_colon_filename_with_identifier_prefix_keeps_its_identity(tmp_path):
    chunks, source_id = load_source(_source(tmp_path, "report: part 1.md"))
    assert source_id == "report: part 1.md"
    assert chunks[0].source_ref == "report: part 1.md:chunk-1"


@pytest.mark.parametrize("name", ["Book one: notes.md", "a\tb.md", "a\nb.md"])
def test_unsupported_filename_fails_before_any_model_call(tmp_path, name):
    class _Exploding:
        def scan(self, chunks):
            raise AssertionError("model called")

        def run(self, chunks, **_kw):
            raise AssertionError("model called")

    orchestrator = IngestOrchestrator(_Exploding(), None, None, None, scanner=_Exploding())
    with pytest.raises(ValueError, match="filename"):
        orchestrator.run(_source(tmp_path, name))


def test_spaced_source_id_walks_and_backfills():
    driver = _FakeDriver()
    writer = Neo4jGraphWriter(driver)
    writer.upsert_extraction(
        GraphEdge("a", "supports", "b", 0.5, f"{SPACED}:chunk-1", ("w",), ""))
    driver.add_row("b", "CITES", "c", "my book.md:chunk-2")
    assert writer.backfill_sources()["sources_created"] == 1
    assert sorted(driver.sources) == [SPACED, "my book.md"]
    assert [row.object for row in writer.provenance_for_source("my book.md")] == ["c"]


def test_cli_provenance_matches_a_decomposed_argument(monkeypatch):
    driver = _FakeDriver()
    Neo4jGraphWriter(driver).upsert_extraction(
        GraphEdge("a", "supports", "b", 0.5, "résumé.md:chunk-1", ("w",), ""))
    monkeypatch.setattr(cli, "_driver", lambda _s: driver)
    out = io.StringIO()
    decomposed = unicodedata.normalize("NFD", "résumé.md")
    assert cli.provenance_command(cli.Settings.from_env(), decomposed, out=out) == 0
    assert "1 row(s)" in out.getvalue()
