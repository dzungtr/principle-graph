"""The read side works without the CLI and without the graph writer."""
from __future__ import annotations

import pytest

from principle_graph import neo4j as graph_module
from principle_graph.neo4j import Neo4jGraphWriter, Neo4jLedger
from principle_graph.queries import EmbedderUnavailable, EntityNotFound, GraphQueries


class _Session:
    def __init__(self, rows):
        self._rows = rows

    def run(self, _query, **_params):
        return iter([dict(row) for row in self._rows])

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None


class _Driver:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.closed = False

    def session(self, database=None):
        return _Session(self.rows)

    def close(self):
        self.closed = True


class _Embedder:
    def embed(self, _text):
        return [0.1, 0.2]


ENTITY_HITS = [
    {"element_id": f"4:x:{n}", "label": "Entity", "name": f"e{n}", "type": "topic",
     "relation": None, "evidence": None, "source_ref": None, "confidence": None,
     "score": score}
    for n, score in ((1, 0.9), (2, 0.8), (3, 0.2))
]


def _queries(driver, embedder=_Embedder()):
    return GraphQueries(driver, "neo4j", embedder, seed_similarity=0.6)


def test_ledger_reads_need_no_registry(monkeypatch):
    def _unreadable(*_args, **_kwargs):
        raise AssertionError("a ledger read must not load a registry")

    monkeypatch.setattr(graph_module, "load_label_registry", _unreadable)
    driver = _Driver([{
        "subject": "A", "relation": "CAUSES", "object": "B", "source_ref": "x:1",
        "confidence": 0.5, "evidence": "ev", "scope_conditions": None, "domain": None,
    }])

    rows = Neo4jLedger(driver).provenance_for_source("x")

    assert [(row.subject, row.object) for row in rows] == [("A", "B")]


def test_writer_is_a_ledger():
    assert issubclass(Neo4jGraphWriter, Neo4jLedger)


def test_search_entities_returns_top_row_with_exactly_four_keys():
    driver = _Driver(ENTITY_HITS)

    hits = _queries(driver).search_entities("t", 1)

    assert hits == [{"element_id": "4:x:1", "name": "e1", "type": "topic", "score": 0.9}]
    assert not driver.closed


def test_search_keeps_only_rows_at_or_above_the_seed_similarity():
    hits = _queries(_Driver(ENTITY_HITS)).search_entities("t", 500)

    assert [hit["element_id"] for hit in hits] == ["4:x:1", "4:x:2"]


@pytest.mark.parametrize("search", ["search_entities", "search_events"])
@pytest.mark.parametrize("embedder", [None, type("Down", (), {"embed": lambda *_: None})()])
def test_search_without_an_embedding_raises(search, embedder):
    with pytest.raises(EmbedderUnavailable,
                       match="Embedder unavailable; cannot embed the query term."):
        getattr(_queries(_Driver(), embedder), search)("t")


@pytest.mark.parametrize("search", ["search_entities", "search_events"])
def test_search_rejects_top_k_below_one(search):
    with pytest.raises(ValueError):
        getattr(_queries(_Driver()), search)("t", 0)


def test_entity_view_rejects_unknown_view_and_unknown_entity():
    queries = _queries(_Driver(), embedder=None)

    with pytest.raises(ValueError):
        queries.entity_view("4:x:1", "links")
    with pytest.raises(EntityNotFound, match="Entity not found: 4:x:404") as caught:
        queries.entity_view("4:x:404")
    assert caught.value.element_id == "4:x:404"


def test_driver_errors_propagate_unchanged():
    class _Broken(_Driver):
        def session(self, database=None):
            raise ConnectionError("down")

    with pytest.raises(ConnectionError, match="down"):
        _queries(_Broken()).entity_view("4:x:1")
