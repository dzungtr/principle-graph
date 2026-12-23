"""Entities get embeddings from state writes, queued creates and the backfill."""
import io

from principle_graph import cli
from principle_graph.config import Settings
from principle_graph.extraction import ExtractionRun
from principle_graph.neo4j import Neo4jGraphWriter
from principle_graph.orchestrator import IngestOrchestrator
from principle_graph.resolution import Entity, Resolution
from principle_graph.state import StateEvent


class Embedder:
    def __init__(self, vector=(0.1, 0.2)):
        self.vector = None if vector is None else list(vector)
        self.calls = 0

    def embed(self, text):
        self.calls += 1
        return self.vector


class Store:
    def find_entities(self, name, entity_type):
        return []

    def search_similar(self, *a, **k):
        return []

    def structural_corroboration(self, *a, **k):
        return None


class Writer:
    def __init__(self):
        self.state_events = []

    def upsert_state_event(self, event):
        self.state_events.append(event)


def _state(**overrides):
    values = dict(
        entity="Friedrich Merz", entity_type="person", state_key="approval_rating",
        value="42", unit="percent", as_of="2026-09-01", confidence=0.9,
        evidence="e", scope_conditions="", source_ref="note-1:chunk-1")
    values.update(overrides)
    return StateEvent(**values)


def _commit(embedder):
    writer = Writer()
    orchestrator = IngestOrchestrator(None, Store(), embedder, writer)
    assert orchestrator._commit_states([_state()], "note-1") == 1
    return writer.state_events[0]


def test_commit_states_passes_entity_embedding_to_writer():
    assert _commit(Embedder()).entity_embedding == (0.1, 0.2)


def test_commit_states_without_embedder_still_writes():
    assert _commit(None).entity_embedding is None
    assert _commit(Embedder(None)).entity_embedding is None


def test_queued_create_new_entity_is_embedded():
    orchestrator = IngestOrchestrator(None, Store(), Embedder(), Writer())
    queued = Resolution("ambiguity queue", "B-A trade", "concept")
    assert orchestrator._create_new(queued).canonical.embedding == (0.1, 0.2)
    kept = Resolution("auto-resolve", "x", "concept", Entity("x", "x", "concept"))
    assert orchestrator._create_new(kept) is kept


class Result(list):
    def consume(self):
        return None

    def single(self):
        return None


class Driver:
    """Serves entity rows by cursor; records every query."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.queries = []

    def session(self, database=None):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, query, **params):
        self.queries.append((query, params))
        if "RETURN elementId(e)" not in query:
            return Result()
        return Result([row for row in self.rows
                       if row["element_id"] > params["after"]][:params["batch"]])

    def close(self):
        pass


def test_state_write_sets_entity_embedding_without_overwriting():
    driver = Driver()
    Neo4jGraphWriter(driver).upsert_state_event(_state(entity_embedding=(0.1, 0.2)))
    [(query, params)] = [(q, p) for q, p in driver.queries if "MERGE (e:Entity" in q]
    assert "SET e.embedding = coalesce(e.embedding, $entity_embedding)" in query
    assert params["entity_embedding"] == [0.1, 0.2]


ROWS = [{"element_id": f"4:{n}", "name": f"n{n}"} for n in range(3)]


def test_backfill_embeds_every_entity_across_batches():
    driver = Driver(ROWS)
    writer = Neo4jGraphWriter(driver, evidence_embedder=Embedder())
    report = writer.backfill_entity_embeddings(batch=2)
    assert report == {"entities_seen": 3, "entities_embedded": 3, "entities_skipped": 0}
    sets = [p["element_id"] for q, p in driver.queries if "SET e.embedding" in q]
    assert sets == ["4:0", "4:1", "4:2"]


def test_backfill_terminates_when_embedder_is_down():
    writer = Neo4jGraphWriter(Driver(ROWS), evidence_embedder=Embedder(None))
    report = writer.backfill_entity_embeddings(batch=2)
    assert report == {"entities_seen": 3, "entities_embedded": 0, "entities_skipped": 3}


def test_backfill_command_reports_counts(monkeypatch):
    monkeypatch.setattr(cli, "_driver", lambda settings: Driver(ROWS))
    monkeypatch.setattr(cli, "_build_embedder", lambda settings: Embedder())
    out = io.StringIO()
    assert cli.backfill_entity_embeddings_command(Settings.from_env(), out=out) == 0
    assert "entities_embedded=3" in out.getvalue()
    assert cli.main(["backfill-entity-embeddings"]) == 0
