"""Names whose words are reordered: corroborated merge or queue, never blind."""
import pytest

from principle_graph.resolution import Entity, EntityResolver, SimilarEntity


class Store:
    def __init__(self, entities=(), similar=()):
        self.entities, self.similar = list(entities), list(similar)
        self.aliases = []

    def find_entities(self, name, entity_type):
        return [e for e in self.entities if e.type == entity_type
                and (e.name == name or name in e.aliases)]

    def reorder_candidates(self, name, entity_type):
        return [e for e in self.entities if e.type == entity_type]

    def containment_candidates(self, name, entity_type):
        return self.reorder_candidates(name, entity_type)

    def search_similar(self, embedding, entity_type, limit=10):
        return list(self.similar)

    def structural_corroboration(self, entity, neighbors):
        return 0

    def add_alias(self, entity, alias):
        self.aliases.append((entity.name, alias))


class Embedder:
    """Every name embeds identically unless overridden: the worst case."""

    def __init__(self, vectors=None):
        self.vectors = vectors or {}

    def embed(self, text):
        return self.vectors.get(text, [1.0, 0.0])


def _entity(name, *aliases, embedding=(1.0, 0.0)):
    return Entity(name, name, "concept", tuple(aliases), embedding)


@pytest.mark.parametrize("embedding", [(1.0, 0.0), None])
def test_reordered_name_merges_into_existing_entity(embedding):
    existing = _entity("joint EU debt", embedding=embedding)
    store = Store([existing])
    result = EntityResolver(store, Embedder()).resolve("EU joint debt", "concept")
    assert result.outcome == "auto-resolve"
    assert result.canonical == existing
    assert store.aliases == [("joint EU debt", "EU joint debt")]


def test_reordered_alias_merges():
    existing = _entity("eurobonds", "joint EU debt")
    result = EntityResolver(Store([existing]), Embedder()).resolve("EU joint debt", "concept")
    assert result.canonical == existing


def test_reordered_name_queues_without_embedder():
    store = Store([_entity("joint EU debt")])
    result = EntityResolver(store).resolve("EU joint debt", "concept")
    assert result.outcome == "ambiguity queue"
    assert store.aliases == []


def test_reordered_name_queues_below_threshold():
    vectors = {"EU joint debt": [1.0, 0.4]}  # cosine 0.93
    store = Store([_entity("joint EU debt")])
    result = EntityResolver(store, Embedder(vectors)).resolve("EU joint debt", "concept")
    assert result.outcome == "ambiguity queue"


@pytest.mark.parametrize("existing,candidate", [
    ("A-B trade", "B-A trade"),
    ("US–China tariffs", "China–US tariffs"),
    ("EUR/USD rate", "USD/EUR rate"),
    ("oil for food", "food for oil"),
    ("bank of England", "England of bank"),
])
def test_order_sensitive_names_queue_despite_identical_embeddings(existing, candidate):
    entity = _entity(existing)
    store = Store([entity], similar=[SimilarEntity(entity, 0.99)])
    result = EntityResolver(store, Embedder()).resolve(candidate, "concept")
    assert result.outcome == "ambiguity queue"
    assert [m.entity for m in result.matches] == [entity]
    assert store.aliases == []


def test_order_sensitive_long_name_skips_fuzzy_merge():
    first = "US-China bilateral merchandise trade deficit statistics"
    second = "China-US bilateral merchandise trade deficit statistics"
    resolver = EntityResolver(Store(), Embedder())
    resolver.resolve(first, "concept")
    assert resolver.resolve(second, "concept").outcome == "ambiguity queue"


def test_exact_store_match_wins_over_reordered_neighbour():
    exact = _entity("B-A trade")
    store = Store([_entity("A-B trade"), exact])
    result = EntityResolver(store, Embedder()).resolve("B-A trade", "concept")
    assert result.outcome == "auto-resolve"
    assert result.canonical == exact


def test_two_reordered_matches_queue():
    store = Store([_entity("joint EU debt"), _entity("debt EU joint")])
    result = EntityResolver(store, Embedder()).resolve("EU joint debt", "concept")
    assert result.outcome == "ambiguity queue"
    assert len(result.matches) == 2


def test_session_reordered_name_merges():
    resolver = EntityResolver(Store(), Embedder())
    first = resolver.resolve("joint EU debt", "concept")
    second = resolver.resolve("EU joint debt", "concept")
    assert second.outcome == "auto-resolve"
    assert second.canonical == first.canonical


def test_session_order_sensitive_name_queues():
    resolver = EntityResolver(Store(), Embedder())
    resolver.resolve("A-B trade", "concept")
    assert resolver.resolve("B-A trade", "concept").outcome == "ambiguity queue"
