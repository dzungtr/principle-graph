"""Writes held back until commit stay visible to the run's own lookups."""
from __future__ import annotations

from principle_graph.resolution import Entity, StagedStore
from principle_graph.review import GraphEntity


class _Store:
    def __init__(self, entities=()):
        self.entities = list(entities)
        self.added = []

    def find_entities(self, name, entity_type):
        return [e for e in self.entities if name in (e.name,) + e.aliases]

    def search_similar(self, embedding, entity_type, limit=10):
        return []

    def add_alias(self, entity, alias):
        self.added.append((entity.name, alias))


MERZ = Entity("Friedrich Merz", "Friedrich Merz", "person")


def test_alias_is_held_until_flush_but_visible_to_lookups():
    inner = _Store([MERZ])
    store = StagedStore(inner)
    store.add_alias(MERZ, "Merz")
    assert inner.added == []
    assert [e.name for e in store.find_entities("Merz", "person")] == ["Friedrich Merz"]
    assert store.find_entities("Friedrich Merz", "person")[0].aliases == ("Merz",)
    store.flush()
    assert inner.added == [("Friedrich Merz", "Merz")]


def test_discard_drops_held_aliases():
    inner = _Store([MERZ])
    store = StagedStore(inner)
    store.add_alias(MERZ, "Merz")
    store.discard()
    store.flush()
    assert inner.added == []


def test_staged_entities_join_vector_search_on_the_index_score_scale():
    store = StagedStore(_Store())
    store.stage_entities([GraphEntity("rates", "concept", embedding=(1.0, 0.0)),
                          GraphEntity("far", "concept", embedding=(-1.0, 0.0))])
    matches = store.search_similar((1.0, 0.0), "concept")
    assert [(m.entity.name, m.score) for m in matches] == [("rates", 1.0), ("far", 0.0)]
    assert store.search_similar((1.0, 0.0), "person") == []
