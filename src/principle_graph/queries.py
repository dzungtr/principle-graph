"""Read-only queries over the live graph, shared by every interface.

Never prints and never writes. Each lookup returns ``elementId()`` values so
results can be chained into the next call. Driver errors propagate unchanged.
"""
from __future__ import annotations

from typing import Any


class EmbedderUnavailable(RuntimeError):
    """The query term could not be embedded."""

    def __init__(self) -> None:
        super().__init__("Embedder unavailable; cannot embed the query term.")


class EntityNotFound(LookupError):
    """No :Entity has the requested elementId."""

    def __init__(self, element_id: str) -> None:
        super().__init__(f"Entity not found: {element_id}")
        self.element_id = element_id


# Vector search fetches a wider candidate pool than the requested top-k so a
# similarity-threshold filter can be applied before the final LIMIT.
VECTOR_SEARCH_FETCH_LIMIT = 100
ENTITY_VIEWS = ("entities", "states", "events")

# The event search spans both ledgers' evidence vector indexes. One embedding
# model and one similarity function (ADR-0001) make their scores comparable.
_EVIDENCE_VECTOR_INDEXES = (
    "extraction_evidence_embedding",
    "state_evidence_embedding",
)
_STATE_FIELDS = ("state_key", "value", "unit", "as_of")

_EVENT_NEIGHBOR_CLAUSE = (
    "OPTIONAL MATCH (subject:Entity)-[subject_edge]->(node) "
    "OPTIONAL MATCH (node)-[object_edge]->(object:Entity) "
)


def _event_result(row: dict) -> dict:
    subject = ({"element_id": row["subject_id"], "name": row["subject_name"],
                "type": row["subject_type"], "edge": row.get("subject_edge") or ""}
               if row.get("subject_id") else None)
    object_node = ({"element_id": row["object_id"], "name": row["object_name"],
                    "type": row["object_type"], "edge": row.get("object_edge") or ""}
                   if row.get("object_id") else None)
    result = {
        "element_id": row["element_id"],
        "label": row["label"],
        "relation": row["relation"],
        "evidence": row["evidence"],
        "source_ref": row["source_ref"],
        "confidence": float(row["confidence"]),
        "score": float(row["score"]),
        "subject": subject,
        "object": object_node,
    }
    if row["label"] == "StateEvent":
        result.update({field: row[field] for field in _STATE_FIELDS})
    return result


def _balanced_top(results: list[dict], top_k: int) -> list[dict]:
    """The best ``top_k`` by score, with half reserved for each ledger.

    A kind with fewer than ``top_k // 2`` results leaves its spare slots to the
    other, so neither state rows nor relationship rows can crowd the other out.
    """
    ranked = sorted(results, key=lambda r: -r["score"])
    states = [r for r in ranked if r["label"] == "StateEvent"]
    others = [r for r in ranked if r["label"] != "StateEvent"]
    share = top_k // 2
    chosen = states[:share] + others[:share]
    rest = sorted(states[share:] + others[share:], key=lambda r: -r["score"])
    chosen += rest[:top_k - len(chosen)]
    return sorted(chosen, key=lambda r: -r["score"])


class GraphQueries:
    """Vector search and entity views; holds no per-call state, never closes the driver."""

    def __init__(self, driver: Any, database: str, embedder: Any | None, *,
                 seed_similarity: float) -> None:
        self._driver = driver
        self._database = database
        self._embedder = embedder
        self._seed_similarity = seed_similarity

    def search_entities(self, term: str, top_k: int = 5) -> list[dict]:
        """Entities at or above the seed similarity, best first, at most ``top_k``."""
        self._check_top_k(top_k)
        rows = self._similarity_rows("entity_embedding", self._embed(term),
                                     VECTOR_SEARCH_FETCH_LIMIT)
        results = [row for row in rows if float(row["score"]) >= self._seed_similarity][:top_k]
        for row in results:
            row.pop("label", None)
            row.pop("relation", None)
            row.pop("evidence", None)
            row.pop("source_ref", None)
            row.pop("confidence", None)
        return results

    def search_events(self, term: str, top_k: int = 5) -> list[dict]:
        """Ledger rows whose evidence matches, with their entities.

        A relationship row has a ``subject`` and an ``object``. A state row has
        its one entity as ``subject`` and also carries the state fields.
        """
        self._check_top_k(top_k)
        rows = self._event_search_rows(self._embed(term), VECTOR_SEARCH_FETCH_LIMIT)
        results = [_event_result(row) for row in rows
                   if float(row["score"]) >= self._seed_similarity]
        return _balanced_top(results, top_k)

    def entity_view(self, element_id: str, view: str = "entities") -> list[dict]:
        """One entity's linked entities, state rows, or ledger events."""
        if view not in ENTITY_VIEWS:
            raise ValueError(f"view must be one of {', '.join(ENTITY_VIEWS)}; got {view!r}")
        if not self._rows("MATCH (e:Entity) WHERE elementId(e) = $eid "
                          "RETURN elementId(e) AS element_id", eid=element_id):
            raise EntityNotFound(element_id)
        return self._entity_show_results(element_id, view)

    @staticmethod
    def _check_top_k(top_k: int) -> None:
        if top_k < 1:
            raise ValueError("top_k must be a positive integer")

    def _embed(self, term: str) -> list[float]:
        vector = self._embedder.embed(term) if self._embedder is not None else None
        if vector is None:
            raise EmbedderUnavailable()
        return list(vector)

    def _rows(self, cypher: str, **params):
        with self._driver.session(database=self._database) as session:
            return [dict(record) for record in session.run(cypher, **params)]

    def _similarity_rows(self, index: str, embedding, limit: int):
        return self._rows(
            "CALL db.index.vector.queryNodes($index, $limit, $embedding) "
            "YIELD node, score "
            "RETURN elementId(node) AS element_id, labels(node)[0] AS label, "
            "node.name AS name, node.type AS type, "
            "node.relation AS relation, node.evidence AS evidence, "
            "node.source_ref AS source_ref, node.confidence AS confidence, score "
            "ORDER BY score DESC",
            index=index, limit=limit, embedding=embedding,
        )

    def _event_search_rows(self, embedding, limit: int) -> list[dict]:
        """Search the evidence indexes; hits carry entity wiring."""
        merged: list[dict] = []
        for index in _EVIDENCE_VECTOR_INDEXES:
            merged.extend(self._rows(
                "CALL db.index.vector.queryNodes($index, $limit, $embedding) "
                "YIELD node, score "
                "WITH node, score, labels(node)[0] AS label "
                + _EVENT_NEIGHBOR_CLAUSE +
                "RETURN elementId(node) AS element_id, label, "
                "coalesce(node.relation, '') AS relation, "
                "coalesce(node.evidence, '') AS evidence, "
                "coalesce(node.source_ref, '') AS source_ref, "
                "coalesce(node.confidence, 0.0) AS confidence, score, "
                "coalesce(node.state_key, '') AS state_key, "
                "coalesce(node.value, '') AS value, "
                "coalesce(node.unit, '') AS unit, "
                "coalesce(node.as_of, '') AS as_of, "
                "elementId(subject) AS subject_id, subject.name AS subject_name, "
                "subject.type AS subject_type, type(subject_edge) AS subject_edge, "
                "elementId(object) AS object_id, object.name AS object_name, "
                "object.type AS object_type, type(object_edge) AS object_edge",
                index=index, limit=limit, embedding=embedding,
            ))
        return merged

    def _entity_show_results(self, element_id: str, mode: str) -> list[dict]:
        """Read one entity's links by mode: entities, states, or events."""
        if mode == "states":
            query = (
                "MATCH (e:Entity) WHERE elementId(e) = $eid "
                "MATCH (e)-[:HAS_STATE_EVENT]->(s:StateEvent) "
                "RETURN elementId(s) AS element_id, s.state_key AS state_key, "
                "coalesce(s.value, '') AS value, coalesce(s.unit, '') AS unit, "
                "coalesce(s.as_of, '') AS as_of, coalesce(s.confidence, 0.0) AS confidence, "
                "coalesce(s.source_ref, '') AS source_ref "
                "ORDER BY state_key"
            )
        elif mode == "events":
            query = (
                "MATCH (e:Entity) WHERE elementId(e) = $eid "
                "MATCH (e)-[r]-(ev) WHERE ev:ExtractionEvent OR ev:StateEvent "
                "RETURN DISTINCT elementId(ev) AS element_id, labels(ev)[0] AS label, "
                "type(r) AS relation, coalesce(ev.raw_relation, '') AS raw_relation, "
                "coalesce(ev.evidence, '') AS evidence, "
                "coalesce(ev.source_ref, '') AS source_ref, "
                "coalesce(ev.confidence, 0.0) AS confidence "
                "ORDER BY relation, source_ref"
            )
        else:
            query = (
                "MATCH (e:Entity) WHERE elementId(e) = $eid "
                "MATCH (e)-[r]-(n:Entity) "
                "RETURN DISTINCT type(r) AS relation, "
                "CASE WHEN startNode(r) = e THEN 'outgoing' ELSE 'incoming' END AS direction, "
                "elementId(n) AS element_id, n.name AS name, n.type AS type, "
                "coalesce(r.confidence, 0.0) AS confidence, "
                "coalesce(r.scope_conditions, '') AS scope_conditions "
                "ORDER BY relation, direction, name"
            )
        return self._rows(query, eid=element_id)
