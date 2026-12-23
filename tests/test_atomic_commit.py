"""A failed commit leaves the graph as it was: one transaction for all writes."""
from __future__ import annotations

import pytest

from principle_graph.extraction import ExtractionRun
from principle_graph.neo4j import Neo4jGraphWriter
from principle_graph.orchestrator import IngestOrchestrator
from principle_graph.resolution import Entity


class _Result(list):
    def single(self):
        return None

    def consume(self):
        return None


class _Tx:
    def __init__(self, driver):
        self.driver = driver
        self.pending = []

    def run(self, query, **params):
        self.driver.check(query)
        self.pending.append(query)
        return _Result()

    def commit(self):
        self.driver.committed.extend(self.pending)

    def close(self):
        self.pending = []


class _Driver:
    """Autocommit ``run`` persists at once; transaction writes only on commit."""

    def __init__(self, fail_on=None):
        self.fail_on = fail_on
        self.committed: list[str] = []
        self.transactions = 0

    def check(self, query):
        if self.fail_on and self.fail_on in query:
            raise RuntimeError("write failed")

    def session(self, database=None):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def run(self, query, **params):
        self.check(query)
        if "MERGE" in query or "SET " in query:
            self.committed.append(query)
        return _Result()

    def begin_transaction(self):
        self.transactions += 1
        return _Tx(self)


class _Store:
    """Holds one entity so a near-duplicate mention records an alias."""

    def __init__(self, driver):
        self.driver = driver
        self.aliases = []

    def find_entities(self, name, entity_type):
        return [Entity("Friedrich Merz", "Friedrich Merz", "person")]

    def search_similar(self, embedding, entity_type, limit=10):
        return []

    def add_alias(self, entity, alias):
        with self.driver.session() as session:
            session.run("MATCH (e:Entity) SET e.aliases = $alias", alias=alias)
        self.aliases.append(alias)


class _Extractor:
    def run(self, chunks):
        run = ExtractionRun()
        ref = chunks[0].source_ref
        run.candidates.append({
            "subject": "Friedrich Merzz", "subject_type": "person", "relation": "leads",
            "object": "CDU", "object_type": "organization", "confidence": 0.9,
            "evidence": "e", "scope_conditions": "", "source_ref": ref})
        run.state_candidates.append({
            "entity": "CDU", "entity_type": "organization", "state_key": "poll",
            "value": "30", "unit": "percent", "as_of": "2026-09-01",
            "confidence": 0.9, "evidence": "e", "source_ref": ref})
        run.completed_chunks.append("chunk-1")
        return run


def _ingest(tmp_path, driver, decision="approve"):
    source = tmp_path / "my notes.md"
    source.write_text("# A\ntext\n", encoding="utf-8")
    store = _Store(driver)
    writer = Neo4jGraphWriter(driver, rejected_log_path=tmp_path / "rejected.jsonl")
    orchestrator = IngestOrchestrator(_Extractor(), store, None, writer)
    result = orchestrator.run(source, input_fn=lambda _: decision)
    return result, writer, store


@pytest.mark.parametrize("failing", [
    "MERGE (e:Entity {name: $name",   # entity upsert
    "MERGE (s)-[:REPORTED]->",        # ledger row
    "MERGE (s)-[r:",                  # arrow
    "MERGE (e)-[:HAS_STATE_EVENT]",   # state row, after the triples
    "SET e.state = $state",           # state map, the last write
])
def test_failed_commit_persists_nothing(tmp_path, failing):
    driver = _Driver(fail_on=failing)
    with pytest.raises(RuntimeError, match="write failed"):
        _ingest(tmp_path, driver)
    assert driver.committed == []


def test_successful_commit_is_one_transaction_and_restores_drivers(tmp_path):
    driver = _Driver()
    result, writer, store = _ingest(tmp_path, driver)
    assert result.stats.states_committed == 1
    assert driver.transactions == 1
    written = "\n".join(driver.committed)
    assert "ExtractionEvent" in written and "StateEvent" in written
    assert "e.aliases = $alias" in written
    assert writer.driver is driver and store.driver is driver


def test_rejected_review_records_no_alias_and_opens_no_transaction(tmp_path):
    driver = _Driver()
    _result, _writer, store = _ingest(tmp_path, driver, decision="reject")
    assert store.aliases == [] and driver.committed == [] and driver.transactions == 0
