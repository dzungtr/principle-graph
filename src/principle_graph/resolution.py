"""Entity resolution against a permanent graph and a disposable session registry."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
import logging
import re
from typing import Any, Iterable, Protocol, Sequence

from .label_registry import LabelRegistry

logger = logging.getLogger(__name__)

NAME_SIMILARITY = 0.90
EMBEDDING_SIMILARITY = 0.85
EMBEDDING_MARGIN = 0.05
# Stricter than EMBEDDING_SIMILARITY: reordered names score high on shared words alone.
REORDER_SIMILARITY = 0.95
# Connectors and prepositions make word order carry direction ("A-B", "food for oil").
_DIRECTIONAL = re.compile(
    r"\w\s*[-\u2010-\u2015/>\u2192:]\s*\w|"
    r"\b(?:of|to|from|for|by|in|on|over|under|with|without|versus|vs|than|against|per)\b",
    re.IGNORECASE,
)


def normalize_name(value: str) -> str:
    """Normalize names for exact alias matching without changing the claim."""
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


@dataclass(frozen=True)
class Entity:
    id: str
    name: str
    type: str
    aliases: tuple[str, ...] = ()
    embedding: tuple[float, ...] | None = None


@dataclass(frozen=True)
class SimilarEntity:
    entity: Entity
    score: float


class EmbeddingProvider(Protocol):
    def embed(self, text: str) -> Sequence[float]: ...


class EntityStore(Protocol):
    def find_entities(self, name: str, entity_type: str) -> Sequence[Entity]: ...
    def search_similar(self, embedding: Sequence[float], entity_type: str, limit: int = 10) -> Sequence[SimilarEntity]: ...
    def structural_corroboration(self, entity: Entity, neighbors: Sequence[tuple[str, str]]) -> Any: ...
    # Issue #99: containment prefilter + alias accumulation on canonical nodes.
    def containment_candidates(self, name: str, entity_type: str) -> Sequence[Entity]: ...
    def reorder_candidates(self, name: str, entity_type: str) -> Sequence[Entity]: ...
    def add_alias(self, entity: Entity, alias: str) -> None: ...


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = sum(a * a for a in left) ** 0.5
    norm_right = sum(a * a for a in right) ** 0.5
    return dot / (norm_left * norm_right) if norm_left and norm_right else 0.0


def containment_matches(name: str, entities: Iterable[Entity]) -> list[Entity]:
    """Entities whose name/alias tokens strictly contain the candidate's tokens,
    or are strictly contained by them (``Merz`` ⊂ ``Friedrich Merz``), issue #99."""
    candidate_tokens = set(normalize_name(name).split())
    if not candidate_tokens:
        return []
    out = []
    for entity in entities:
        entity_tokens = set(normalize_name(entity.name).split())
        for alias in entity.aliases:
            entity_tokens.update(normalize_name(alias).split())
        if entity_tokens and entity_tokens != candidate_tokens and (
            candidate_tokens <= entity_tokens or entity_tokens <= candidate_tokens
        ):
            out.append(entity)
    return out


def reordered_form(name: str, entity: Entity) -> str | None:
    """The entity name or alias made of *name*'s words in a different order."""
    normalized = normalize_name(name)
    words = sorted(normalized.split())
    for form in (entity.name,) + entity.aliases:
        other = normalize_name(form)
        if other != normalized and sorted(other.split()) == words:
            return form
    return None


def is_directional(*names: str) -> bool:
    return any(_DIRECTIONAL.search(name) for name in names)


@dataclass(frozen=True)
class ResolutionMatch:
    entity: Entity
    score: float
    method: str
    structural_evidence: Any = None


@dataclass(frozen=True)
class AmbiguityItem:
    candidate: str
    entity_type: str
    source_ref: str
    matches: tuple[ResolutionMatch, ...]
    structural_evidence: tuple[Any, ...] = ()


@dataclass(frozen=True)
class Resolution:
    outcome: str
    candidate: str
    entity_type: str
    canonical: Entity | None = None
    matches: tuple[ResolutionMatch, ...] = ()
    ambiguity: AmbiguityItem | None = None
    # Surface forms merged into the canonical identity during this resolution
    # (issue #99 P1): folded into the assembled GraphEntity so the same-run
    # upsert persists them even when the canonical Entity snapshot is stale.
    new_aliases: tuple[str, ...] = ()


@dataclass
class SessionRegistry:
    """Scratch identities introduced during one sequential ingestion session."""

    entities: dict[tuple[str, str], Entity] = field(default_factory=dict)
    aliases: dict[tuple[str, str], Entity] = field(default_factory=dict)

    def add(self, entity: Entity) -> None:
        self.entities[(normalize_name(entity.name), entity.type)] = entity
        for alias in entity.aliases:
            self.aliases[(normalize_name(alias), entity.type)] = entity

    def lookup(self, name: str, entity_type: str) -> Entity | None:
        key = (normalize_name(name), entity_type)
        return self.entities.get(key) or self.aliases.get(key)

    def fuzzy_matches(self, name: str, entity_type: str) -> list[ResolutionMatch]:
        normalized = normalize_name(name)
        matches = []
        for entity in self.entities.values():
            if entity.type != entity_type or reordered_form(name, entity):
                continue
            score = max(SequenceMatcher(None, normalized, normalize_name(n)).ratio()
                        for n in (entity.name,) + entity.aliases)
            if score >= NAME_SIMILARITY:
                matches.append(ResolutionMatch(entity, score, "session-fuzzy"))
        return sorted(matches, key=lambda m: m.score, reverse=True)

    def containment_entities(self, name: str, entity_type: str) -> list[Entity]:
        return containment_matches(name, (
            entity for (key, entity) in self.entities.items() if key[1] == entity_type
        ))

    def reordered_entities(self, name: str, entity_type: str) -> list[Entity]:
        return [entity for (_, kind), entity in self.entities.items()
                if kind == entity_type and reordered_form(name, entity)]

    def add_alias(self, entity: Entity, alias: str) -> None:
        self.aliases[(normalize_name(alias), entity.type)] = entity

    def semantic_matches(self, embedding: Sequence[float], entity_type: str) -> list[ResolutionMatch]:
        matches = []
        for entity in self.entities.values():
            if entity.type == entity_type and entity.embedding is not None:
                score = cosine(embedding, entity.embedding)
                if score >= EMBEDDING_SIMILARITY:
                    matches.append(ResolutionMatch(entity, score, "session-embedding"))
        return sorted(matches, key=lambda m: m.score, reverse=True)


class StagedStore:
    """An :class:`EntityStore` whose alias writes wait for the commit.

    Resolution runs before review, so writing aliases there would outlive a
    rejected or failed ingest. Held aliases still show up in lookups.
    """

    def __init__(self, store: EntityStore) -> None:
        self.store = store
        self._aliases: dict[tuple[str, str], tuple[Entity, list[str]]] = {}
        self._staged: list[Entity] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.store, name)

    def discard(self) -> None:
        self._aliases.clear()
        self._staged.clear()

    def add_alias(self, entity: Entity, alias: str) -> None:
        _entity, aliases = self._aliases.setdefault((entity.name, entity.type), (entity, []))
        if alias not in aliases:
            aliases.append(alias)

    def flush(self) -> None:
        add = getattr(self.store, "add_alias", None)
        if add is not None:
            for entity, aliases in self._aliases.values():
                for alias in aliases:
                    add(entity, alias)
        self._aliases.clear()

    def stage_entities(self, entities: Iterable[Any]) -> None:
        """Entities written but not committed, which the vector index cannot see."""
        self._staged.extend(
            Entity(e.name, e.name, e.entity_type, tuple(e.aliases), e.embedding)
            for e in entities if e.embedding is not None)

    def _overlay(self, entity: Entity) -> Entity:
        held = self._aliases.get((entity.name, entity.type))
        if held is None:
            return entity
        return replace(entity, aliases=tuple(dict.fromkeys(entity.aliases + tuple(held[1]))))

    def _lookup(self, method: str, name: str, entity_type: str,
                pending: Iterable[Entity]) -> list[Entity]:
        found = {(e.name, e.type): e for e in getattr(
            self.store, method, lambda _n, _t: [])(name, entity_type)}
        for entity in pending:
            if entity.type == entity_type:
                found.setdefault((entity.name, entity.type), entity)
        return [self._overlay(e) for e in found.values()]

    def find_entities(self, name: str, entity_type: str) -> list[Entity]:
        return self._lookup("find_entities", name, entity_type, [
            entity for entity, aliases in self._aliases.values() if name in aliases])

    def containment_candidates(self, name: str, entity_type: str) -> list[Entity]:
        return self._lookup("containment_candidates", name, entity_type,
                            [entity for entity, _ in self._aliases.values()])

    def reorder_candidates(self, name: str, entity_type: str) -> list[Entity]:
        return self._lookup("reorder_candidates", name, entity_type,
                            [entity for entity, _ in self._aliases.values()])

    def search_similar(self, embedding: Sequence[float], entity_type: str,
                       limit: int = 10) -> list[SimilarEntity]:
        matches = [SimilarEntity(self._overlay(m.entity), m.score)
                   for m in self.store.search_similar(embedding, entity_type, limit)]
        seen = {(m.entity.name, m.entity.type) for m in matches}
        # Neo4j's cosine index scores (1 + cosine) / 2; staged entities match it.
        matches += [SimilarEntity(e, (1.0 + cosine(embedding, e.embedding)) / 2.0)
                    for e in self._staged
                    if e.type == entity_type and (e.name, e.type) not in seen]
        return sorted(matches, key=lambda m: m.score, reverse=True)[:limit]


class EntityResolver:
    """Resolve extracted names; graph access is injected to keep this stage testable."""

    def __init__(self, store: EntityStore, embedder: EmbeddingProvider | None = None,
                 registry: SessionRegistry | None = None,
                 entity_registry: LabelRegistry | None = None) -> None:
        self.store = store
        self.embedder = embedder
        self.registry = registry or SessionRegistry()
        # Issue #99: type canonicalization happens BEFORE any matching, so type
        # drift (politician vs person) never blocks resolution merges. Unknown
        # types pass through unchanged and are flagged, never rejected.
        self.entity_registry = entity_registry
        self.unknown_type_counts: dict[str, int] = {}
        self._warned_unknown_type: set[str] = set()
        self._created = 0

    def _canonical_type(self, entity_type: str) -> str:
        if self.entity_registry is None:
            return entity_type
        canonical = self.entity_registry.canonical_for(entity_type)
        if not self.entity_registry.is_known(entity_type):
            self.unknown_type_counts[canonical] = (
                self.unknown_type_counts.get(canonical, 0) + 1)
            if canonical not in self._warned_unknown_type:
                self._warned_unknown_type.add(canonical)
                logger.warning(
                    "unregistered entity type %r passed through uncanonicalized; "
                    "add it (or an alias) to the entity registry to consolidate it",
                    canonical,
                )
        return canonical

    def _store_add_alias(self, entity: Entity, alias: str) -> str | None:
        """Persist a merged surface form on the canonical entity (issue #99).

        Returns the alias when newly recorded, else ``None``.
        """
        if normalize_name(alias) == normalize_name(entity.name) or any(
            normalize_name(alias) == normalize_name(a) for a in entity.aliases
        ):
            return None
        add = getattr(self.store, "add_alias", None)
        if add is not None:
            add(entity, alias)
        # Register the alias in the session too, so later lookups reuse it
        # without another store round-trip.
        self.registry.add_alias(entity, alias)
        return alias

    def resolve(self, candidate: str, raw_entity_type: str, *, embedding: Sequence[float] | None = None,
                neighbors: Sequence[tuple[str, str]] = (), source_ref: str = "") -> Resolution:
        entity_type = self._canonical_type(raw_entity_type)
        session_entity = self.registry.lookup(candidate, entity_type)
        if session_entity:
            match = ResolutionMatch(session_entity, 1.0, "session")
            return Resolution("auto-resolve", candidate, entity_type, session_entity, (match,))

        # Apply the same thresholds to identities created earlier in this session.
        session_fuzzy = self.registry.fuzzy_matches(candidate, entity_type)
        if len(session_fuzzy) == 1:
            alias = self._store_add_alias(session_fuzzy[0].entity, candidate)
            return Resolution("auto-resolve", candidate, entity_type, session_fuzzy[0].entity, tuple(session_fuzzy),
                              new_aliases=(alias,) if alias else ())
        if len(session_fuzzy) > 1:
            return self._queue(candidate, entity_type, source_ref, session_fuzzy)
        if embedding is None and self.embedder is not None:
            embedding = self.embedder.embed(candidate)

        normalized = normalize_name(candidate)
        exact = list(self.store.find_entities(candidate, entity_type))
        exact_matches = [e for e in exact if normalize_name(e.name) == normalized or
                         any(normalize_name(a) == normalized for a in e.aliases)]
        # Runs before the semantic layers, whose lower threshold would merge
        # "A-B" into "B-A". An exact store match takes precedence over both.
        reordered = self._reordered(candidate, entity_type)
        if reordered and not exact_matches:
            return self._resolve_reordered(candidate, entity_type, source_ref, embedding, reordered)

        session_semantic = (self.registry.semantic_matches(embedding, entity_type)
                            if embedding is not None and not reordered else [])
        if session_semantic:
            if len(session_semantic) == 1 or session_semantic[0].score - session_semantic[1].score >= EMBEDDING_MARGIN:
                alias = self._store_add_alias(session_semantic[0].entity, candidate)
                return Resolution("auto-resolve", candidate, entity_type, session_semantic[0].entity, tuple(session_semantic),
                                  new_aliases=(alias,) if alias else ())
            return self._queue(candidate, entity_type, source_ref, session_semantic)

        if len(exact_matches) == 1:
            match = ResolutionMatch(exact_matches[0], 1.0, "exact")
            return Resolution("auto-resolve", candidate, entity_type, exact_matches[0], (match,))
        # exact-alias hits already carry the surface form; nothing to accumulate.
        if len(exact_matches) > 1:
            return self._queue(candidate, entity_type, source_ref,
                               [ResolutionMatch(e, 1.0, "exact") for e in exact_matches])

        fuzzy = []
        for entity in exact:
            if reordered_form(candidate, entity):
                continue
            names = (entity.name,) + entity.aliases
            score = max(SequenceMatcher(None, normalized, normalize_name(n)).ratio() for n in names)
            if score >= NAME_SIMILARITY:
                fuzzy.append(ResolutionMatch(entity, score, "fuzzy"))
        if len(fuzzy) == 1:
            alias = self._store_add_alias(fuzzy[0].entity, candidate)
            return Resolution("auto-resolve", candidate, entity_type, fuzzy[0].entity, tuple(fuzzy),
                              new_aliases=(alias,) if alias else ())
        if len(fuzzy) > 1:
            return self._queue(candidate, entity_type, source_ref, sorted(fuzzy, key=lambda m: m.score, reverse=True))

        # Issue #99: name-containment matching (Merz ⊂ Friedrich Merz). A
        # containment merge requires embedding corroboration; without it the
        # candidate queues via the existing ambiguity machinery (create-new
        # default preserved downstream).
        if embedding is None and self.embedder is not None:
            embedding = self.embedder.embed(candidate)
        store_containment = containment_matches(
            candidate, getattr(self.store, "containment_candidates", lambda _n, _t: [])(
                candidate, entity_type))
        contained = [ResolutionMatch(
            e, cosine(embedding, e.embedding) if embedding is not None and e.embedding else 0.0,
            "containment") for e in store_containment]
        corroborated = [m for m in contained
                        if m.score >= EMBEDDING_SIMILARITY]
        if len(corroborated) == 1:
            alias = self._store_add_alias(corroborated[0].entity, candidate)
            return Resolution("auto-resolve", candidate, entity_type,
                              corroborated[0].entity, tuple(corroborated +
                              [m for m in contained if m not in corroborated]),
                              new_aliases=(alias,) if alias else ())
        if contained:
            return self._queue(candidate, entity_type, source_ref, contained)

        # Session-registry containment, same corroboration rule.
        session_contained = [ResolutionMatch(
            e, cosine(embedding, e.embedding) if embedding is not None and e.embedding else 0.0,
            "session-containment")
            for e in self.registry.containment_entities(candidate, entity_type)]
        session_ok = [m for m in session_contained if m.score >= EMBEDDING_SIMILARITY]
        if len(session_ok) == 1:
            # P1 fix (issue #99): record the merged surface form on the session
            # identity so the assembled node carries it (AC-1/AC-3 same-run path).
            alias = self._store_add_alias(session_ok[0].entity, candidate)
            return Resolution("auto-resolve", candidate, entity_type, session_ok[0].entity,
                              tuple(session_ok), new_aliases=(alias,) if alias else ())
        if session_contained:
            return self._queue(candidate, entity_type, source_ref, session_contained)
        semantic: list[ResolutionMatch] = []
        if embedding is not None:
            semantic = [ResolutionMatch(item.entity, item.score, "embedding")
                        for item in self.store.search_similar(embedding, entity_type)
                        if item.score >= EMBEDDING_SIMILARITY]
        semantic.sort(key=lambda m: m.score, reverse=True)
        if semantic:
            evidence = [self.store.structural_corroboration(m.entity, neighbors) for m in semantic]
            semantic = [ResolutionMatch(m.entity, m.score, m.method, e)
                        for m, e in zip(semantic, evidence)]
            if len(semantic) == 1 or semantic[0].score - semantic[1].score >= EMBEDDING_MARGIN:
                return Resolution("auto-resolve", candidate, entity_type, semantic[0].entity, tuple(semantic))
            corroborated = [m for m in semantic if self._evidence_count(m.structural_evidence) >= 2]
            if len(corroborated) == 1:
                return Resolution("auto-resolve", candidate, entity_type, corroborated[0].entity, tuple(semantic))
            return self._queue(candidate, entity_type, source_ref, semantic)

        self._created += 1
        created = Entity(f"session:{self._created}", candidate, entity_type,
                         embedding=tuple(embedding) if embedding is not None else None)
        self.registry.add(created)
        return Resolution("create", candidate, entity_type, created)

    def _reordered(self, candidate: str, entity_type: str) -> list[Entity]:
        """Session and store entities whose words are the candidate's, reordered."""
        found = {normalize_name(e.name): e for e in getattr(
            self.store, "reorder_candidates", lambda _n, _t: [])(candidate, entity_type)
            if reordered_form(candidate, e)}
        found.update((normalize_name(e.name), e)
                     for e in self.registry.reordered_entities(candidate, entity_type))
        return list(found.values())

    def _resolve_reordered(self, candidate: str, entity_type: str, source_ref: str,
                           embedding: Sequence[float] | None,
                           entities: Sequence[Entity]) -> Resolution:
        """Merge only on a single strong, non-directional match; otherwise queue."""
        matches, mergeable = [], []
        for entity in entities:
            other = entity.embedding
            if other is None and embedding is not None and self.embedder is not None:
                other = self.embedder.embed(entity.name)
            score = cosine(embedding, other) if embedding is not None and other else 0.0
            match = ResolutionMatch(entity, score, "reorder")
            matches.append(match)
            if score >= REORDER_SIMILARITY and not is_directional(
                    candidate, reordered_form(candidate, entity)):
                mergeable.append(match)
        if len(mergeable) == 1:
            alias = self._store_add_alias(mergeable[0].entity, candidate)
            return Resolution("auto-resolve", candidate, entity_type, mergeable[0].entity,
                              tuple(matches), new_aliases=(alias,) if alias else ())
        return self._queue(candidate, entity_type, source_ref, matches)

    @staticmethod
    def _evidence_count(evidence: Any) -> int:
        if isinstance(evidence, int):
            return evidence
        if evidence is None:
            return 0
        try:
            return len(evidence)
        except TypeError:
            return 0

    @staticmethod
    def _queue(candidate: str, entity_type: str, source_ref: str,
               matches: Iterable[ResolutionMatch]) -> Resolution:
        ordered = tuple(sorted(matches, key=lambda m: m.score, reverse=True))
        item = AmbiguityItem(candidate, entity_type, source_ref, ordered,
                             tuple(m.structural_evidence for m in ordered if m.structural_evidence is not None))
        return Resolution("ambiguity queue", candidate, entity_type, matches=ordered, ambiguity=item)
