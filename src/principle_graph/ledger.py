"""Ledger policy core: complement aggregation and keep-first write planning.

Pure module — no database dependency (PRD #57 Implementation Decisions). The
Neo4j writer executes :class:`LedgerWritePlan` objects as reified upserts;
this module decides what the writes are. Schema context: ADR-0002.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Sequence

# Source ids are filenames (ADR-0004); the colon delimits them from the chunk.
# A filename that itself holds a colon is only accepted when the part before it
# has this shape, because such names already have that part stored as their id.
_COLON_PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Control characters, undecodable bytes and line separators.
_UNSUPPORTED_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


class InvalidArgument(ValueError):
    """A caller's argument was refused before any work started."""


def _is_source_id(value: str) -> bool:
    return bool(value.strip()) and ":" not in value and not any(
        unicodedata.category(char) in _UNSUPPORTED_CATEGORIES for char in value)


def canonical_source_id(value: str) -> str:
    """The NFC form under which a source id is stored and looked up."""
    return unicodedata.normalize("NFC", value)


def checked_source_id(value: str) -> str:
    """The stored form of a caller-supplied source id; raises ``InvalidArgument``."""
    source_id = canonical_source_id(value)
    if not _is_source_id(source_id):
        raise InvalidArgument(
            f"unusable source id {value!r}: it must not be blank or contain "
            "':' or control characters")
    return source_id


def source_id_for_filename(name: str) -> str:
    """The source id a file is ingested under; raises ``ValueError`` if unusable.

    NFC-normalized so one visible filename is one source on every filesystem.
    """
    if ":" in name:
        if not _COLON_PREFIX.fullmatch(name.partition(":")[0]):
            raise ValueError(f"unsupported filename {name!r}: rename it without ':'")
        return name
    source_id = unicodedata.normalize("NFC", name)
    if not _is_source_id(source_id):
        raise ValueError(
            f"unsupported filename {name!r}: rename it without control characters")
    return source_id


def source_id_of(source_ref: str) -> str:
    """Source-id prefix of a ``source_ref``: everything before the first colon.

    ``book-1:chapter-2/page-14`` → ``book-1`` (issue #79, ADR-0004). A ref with
    no colon prefix has no walkable source: new ingestion rejects it before any
    write; the source backfill treats it as a data error. Empty prefixes are
    malformed for the same reason.
    """
    ref = str(source_ref)
    source_id, sep, _rest = ref.partition(":")
    if not sep or not _is_source_id(source_id):
        raise ValueError(
            f"source_ref {source_ref!r} has no valid source id prefix "
            "(expected '<source-id>:...')"
        )
    return source_id


@dataclass(frozen=True)
class LedgerRow:
    """One append-only extraction event: a row, not the book (ADR-0002)."""

    subject: str
    relation: str
    object: str
    source_ref: str
    confidence: float
    evidence: str
    scope_conditions: str = ""
    domain: str = ""
    # The verb exactly as extracted, before registry normalization (ADR-0003).
    # Excluded from identity: same-source verb variants collapse to one row.
    raw_relation: str = ""

    def __post_init__(self) -> None:
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise ValueError("row confidence must be between 0.0 and 1.0")
        object.__setattr__(self, "relation", str(self.relation).upper())

    @property
    def identity(self) -> tuple[str, str, str, str]:
        """Ledger identity: (subject, relation, object, source_ref)."""
        return (self.subject, self.relation, self.object, self.source_ref)


@dataclass(frozen=True)
class ArrowUpdate:
    """Recomputed current state for one Arrow — never set independently."""

    subject: str
    relation: str
    object: str
    aggregate_confidence: float
    # Newest row's scope; "" means "keep the arrow's existing scope conditions".
    scope_conditions: str


@dataclass(frozen=True)
class LedgerWritePlan:
    """What a ledger writer should execute for one batch of candidates."""

    rows_to_create: tuple[LedgerRow, ...]
    skipped_identities: tuple[tuple[str, str, str, str], ...]
    arrow_updates: tuple[ArrowUpdate, ...]
    # Refresh mode only: matched identities replaced by the candidate row.
    rows_to_update: tuple[LedgerRow, ...] = ()


# Repeat-extraction behavior for a matched (triple, source_ref) identity.
# keep-first (default): re-ingest is a structural no-op (ADR-0002 idempotency).
# refresh (opt-in): a source deliberately refining its claim replaces its row.
REPEAT_MODES = ("keep-first", "refresh")


def resolve_repeat_mode(value: str) -> str:
    """Validate and normalize a repeat-mode value; raises ``ValueError`` on junk."""
    normalized = str(value).strip().casefold()
    if normalized not in REPEAT_MODES:
        raise ValueError(
            f"invalid repeat mode {value!r}: expected one of {', '.join(REPEAT_MODES)}"
        )
    return normalized


def complement_aggregate(confidences: Sequence[float]) -> float:
    """Independent-evidence complement aggregate ``1 − Π(1 − ci)``, clamped to [0, 1].

    One row aggregates to itself; no rows aggregate to 0.0; the result is
    monotonic in each row confidence (docs/confidence-policy.md, ADR-0002).
    """
    product = 1.0
    for value in confidences:
        value = max(0.0, min(1.0, float(value)))
        product *= 1.0 - value
    return max(0.0, min(1.0, 1.0 - product))


def plan_ledger_writes(
    existing_rows: Sequence[LedgerRow],
    candidates: Sequence[LedgerRow],
    mode: str = "keep-first",
) -> LedgerWritePlan:
    """Plan the writes for one batch of candidates under a repeat mode.

    ``keep-first`` (default, ADR-0002): identity is the duplicate-skip rule —
    a candidate whose ``(subject, relation, object, source_ref)`` identity matches
    an existing row is skipped and matched rows are never overwritten; re-ingest
    can only leave the arrow unchanged, never wobble it.

    ``refresh`` (opt-in): a matched identity is *replaced* by the candidate — the
    refreshed row lands in ``rows_to_update``, the arrow recompute uses the
    refreshed value, and the refreshed row is the newest row for scope purposes.
    Within one batch the last candidate for an identity wins.

    Under both modes new identities append, and every touched arrow recomputes
    its aggregate from all rows for the triple (with refreshed values applied).
    """
    repeat_mode = resolve_repeat_mode(mode)
    existing_by_identity = {row.identity: row for row in existing_rows}
    creates: list[LedgerRow] = []
    skipped: list[tuple[str, str, str, str]] = []
    refreshed: list[LedgerRow] = []
    refreshed_by_identity: dict[tuple[str, str, str, str], LedgerRow] = {}
    created_identities: set[tuple[str, str, str, str]] = set()
    seen: set[tuple[str, str, str, str]] = set(existing_by_identity)
    triple_order: list[tuple[str, str, str]] = []
    newest_scope: dict[tuple[str, str, str], str] = {}
    for candidate in candidates:
        triple = candidate.identity[:3]
        if candidate.identity in seen:
            if repeat_mode == "refresh":
                # Deliberate refinement: a repeat either replaces a pending
                # create (last wins, still one write) or becomes a row update.
                if candidate.identity in created_identities:
                    creates = [row for row in creates
                               if row.identity != candidate.identity]
                    created_identities.discard(candidate.identity)
                    refreshed.append(candidate)
                    refreshed_by_identity[candidate.identity] = candidate
                else:
                    refreshed = [row for row in refreshed
                                 if row.identity != candidate.identity]
                    refreshed.append(candidate)
                    refreshed_by_identity[candidate.identity] = candidate
                if triple not in newest_scope:
                    triple_order.append(triple)
                newest_scope[triple] = candidate.scope_conditions
            else:
                skipped.append(candidate.identity)
                # Skipped writes still recompute their arrow (idempotently) but
                # never move its scope: no newer row to take scope from.
                if triple not in newest_scope:
                    triple_order.append(triple)
                    newest_scope[triple] = ""
            continue
        seen.add(candidate.identity)
        creates.append(candidate)
        created_identities.add(candidate.identity)
        if triple not in newest_scope:
            triple_order.append(triple)
        newest_scope[triple] = candidate.scope_conditions
    updates: list[ArrowUpdate] = []
    for triple in triple_order:
        confidences = [refreshed_by_identity.get(
                           row.identity, row).confidence for row in existing_rows
                       if row.identity[:3] == triple]
        confidences += [row.confidence for row in creates
                        if row.identity[:3] == triple]
        # Refreshed rows that replaced a batch-created row are no longer in
        # `creates` and have no existing row to substitute for.
        confidences += [row.confidence for row in refreshed
                        if row.identity[:3] == triple
                        and row.identity not in existing_by_identity]
        updates.append(ArrowUpdate(triple[0], triple[1], triple[2],
                                   complement_aggregate(confidences),
                                   newest_scope[triple]))
    return LedgerWritePlan(tuple(creates), tuple(skipped), tuple(updates),
                           tuple(refreshed))


__all__ = [
    "REPEAT_MODES",
    "ArrowUpdate",
    "LedgerRow",
    "LedgerWritePlan",
    "canonical_source_id",
    "complement_aggregate",
    "plan_ledger_writes",
    "resolve_repeat_mode",
    "source_id_for_filename",
    "source_id_of",
]
