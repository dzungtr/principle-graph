"""The use cases run without the CLI: fact-check scope and the chunks entry point."""
from __future__ import annotations

import unicodedata
from dataclasses import asdict

import pytest

from principle_graph.extraction import SequentialExtractor
from principle_graph.extraction_contract import chunk_markdown
from principle_graph.factcheck import VerdictOutput, check_scope
from principle_graph.ledger import LedgerRow, canonical_source_id
from principle_graph.orchestrator import IngestOrchestrator
from principle_graph.reduction import InMemoryGraph


class _Store:
    """Implements only the LedgerStore methods and records their order."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.row = LedgerRow("A", "CAUSES", "B", "doc:1", 0.5, "ev", "", "econ")

    def provenance_for_source(self, source_id):
        self.calls.append(("provenance_for_source", source_id))
        return [self.row]

    def rows_for_domain(self, domain):
        self.calls.append(("rows_for_domain", domain))
        return [self.row]

    def save_verdicts(self, receipts):
        self.calls.append(("save_verdicts", len(receipts)))
        return {"verdicts_created": len(receipts), "rows_not_found": 0}

    def verdicts_for_source(self, source_id):
        self.calls.append(("verdicts_for_source", source_id))
        return [{"verdict": "support"}]


class _Searcher:
    def search(self, _query):
        return []


class _VerdictLLM:
    def check(self, _claim, _evidence):
        return VerdictOutput("support", 0.9, "because")


def _check(store, **scope):
    return check_scope(store, searcher=_Searcher(), llm=_VerdictLLM(), model="m",
                       now=lambda: "2026-01-01T00:00:00+00:00", **scope)


@pytest.mark.parametrize("scope", [{}, {"domain": "econ", "source_id": "doc"}])
def test_check_scope_needs_exactly_one_scope(scope):
    store = _Store()

    with pytest.raises(ValueError):
        _check(store, **scope)

    assert store.calls == []


def test_source_run_uses_the_canonical_id_and_walks_verdicts():
    decomposed = unicodedata.normalize("NFD", "café.md")
    composed = unicodedata.normalize("NFC", "café.md")
    store = _Store()

    run = _check(store, source_id=decomposed)

    assert decomposed != composed == canonical_source_id(decomposed)
    assert store.calls == [
        ("provenance_for_source", composed), ("save_verdicts", 1),
        ("verdicts_for_source", composed),
    ]
    assert (run.domain, run.source_id) == (None, composed)
    assert run.walked == [{"verdict": "support"}]
    assert run.report == {"verdicts_created": 1, "rows_not_found": 0}
    assert [receipt.search_provider for receipt in run.receipts] == ["duckduckgo"]


def test_domain_run_does_not_walk_verdicts():
    store = _Store()

    run = _check(store, domain="econ")

    assert store.calls == [("rows_for_domain", "econ"), ("save_verdicts", 1)]
    assert (run.domain, run.source_id, run.walked) == ("econ", None, None)
    assert list(run.rows) == [store.row]


class _Store4Ingest:
    def find_entities(self, _name, _entity_type):
        return []

    def search_similar(self, _embedding, _entity_type, limit=10):
        return []

    def structural_corroboration(self, _entity, _neighbors):
        return 0

    def discard(self):
        return None


class _NoClaims:
    def create(self, **_kwargs):
        return type("Response", (), {"content": []})()


def test_run_chunks_matches_run_for_the_same_markdown(tmp_path):
    text = "# A\nrates reduce borrowing.\n\n# B\nborrowing is reduced.\n"
    source = tmp_path / "notes.md"
    source.write_text(text, encoding="utf-8")

    def _fresh():
        return IngestOrchestrator(
            SequentialExtractor(_NoClaims()), _Store4Ingest(), None, InMemoryGraph(),
            rejected_log_path=str(tmp_path / "rejected.jsonl"))

    from_path = asdict(_fresh().run(source, input_fn=lambda _: "approve").stats)
    from_chunks = asdict(_fresh().run_chunks(
        chunk_markdown(text, source.name), source.name,
        input_fn=lambda _: "approve").stats)

    from_path.pop("elapsed_seconds")
    from_chunks.pop("elapsed_seconds")
    assert from_path == from_chunks
    assert len(from_path["chunks_sequential"]) == 2
