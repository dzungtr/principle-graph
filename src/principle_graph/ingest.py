"""Ingest content a caller holds in memory: no files, no printing, no prompts (ADR-0009)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .extraction_contract import Chunk, chunk_markdown
from .ledger import InvalidArgument, checked_source_id, resolve_repeat_mode
from .orchestrator import IngestOrchestrator, IngestResult, OnProgress

# Keeps one outcome under an MCP client's output limit.
DELTA_LIMIT = 100


@dataclass(frozen=True)
class IngestCounts:
    chunks: int
    extracted_candidates: int
    committed_entities: int
    committed_edges: int
    committed_states: int
    contract_rejected: int
    filtered_noise: int
    filtered_common_sense: int


@dataclass(frozen=True)
class NewEntity:
    name: str
    type: str


@dataclass(frozen=True)
class NewEdge:
    subject: str
    relation: str
    object: str
    confidence: float


@dataclass(frozen=True)
class ConfidenceChange:
    subject: str
    relation: str
    object: str
    before: float
    after: float


@dataclass(frozen=True)
class Rejection:
    reason: str
    count: int


@dataclass(frozen=True)
class IngestOutcome:
    """What one ingest did. The delta lists are truncated; ``counts`` is complete."""

    source_id: str
    status: Literal["committed", "all_rejected"]
    counts: IngestCounts
    new_entities: list[NewEntity]
    new_edges: list[NewEdge]
    confidence_changes: list[ConfidenceChange]
    rejections: list[Rejection]
    notes: list[str]


def load_content(content: str, source_id: str) -> tuple[list[Chunk], str]:
    """Chunk Markdown or plain text; raises ``InvalidArgument`` on unusable input."""
    source_id = checked_source_id(source_id)
    chunks = chunk_markdown(content, source_id)
    if not chunks:
        raise InvalidArgument("content is empty")
    return chunks, source_id


def ingest_content(content: str, source_id: str, repeat_mode: str,
                   on_progress: OnProgress | None, *, api_key: str,
                   preflight: Callable[[], None],
                   build: Callable[[str], IngestOrchestrator]) -> IngestOutcome:
    """Ingest ``content`` and commit without review.

    Everything that can be refused is refused before model spend. ``build(repeat_mode)``
    must return a fresh orchestrator: it, its writer and its embedder count per run.
    """
    chunks, source_id = load_content(content, source_id)
    repeat_mode = resolve_repeat_mode(repeat_mode)
    if not api_key:
        raise ValueError("OPENROUTER_API_KEY is unset in the server's environment")
    preflight()
    result = build(repeat_mode).run_chunks(
        chunks, source_id, on_progress=on_progress, emit=lambda _text: None)
    return _outcome(result)


def _outcome(result: IngestResult) -> IngestOutcome:
    stats, delta = result.stats, result.review.approved
    return IngestOutcome(
        source_id=stats.source,
        status="all_rejected" if stats.all_contract_rejected else "committed",
        counts=IngestCounts(
            chunks=len(stats.chunks_sequential),
            extracted_candidates=stats.extracted_candidates,
            committed_entities=stats.committed_entities,
            committed_edges=stats.committed_edges,
            committed_states=stats.states_committed,
            contract_rejected=stats.contract_rejected_count,
            filtered_noise=stats.filtered_noise + stats.states_filtered_noise,
            filtered_common_sense=(
                stats.filtered_common_sense + stats.states_filtered_common_sense),
        ),
        new_entities=[NewEntity(entity.name, entity.entity_type)
                      for entity in delta.new_entities[:DELTA_LIMIT]],
        new_edges=[NewEdge(edge.subject, edge.relation, edge.object, edge.confidence)
                   for edge in delta.new_edges[:DELTA_LIMIT]],
        confidence_changes=[ConfidenceChange(*change)
                            for change in delta.confidence_changes[:DELTA_LIMIT]],
        rejections=[Rejection(reason, count) for reason, count in sorted(
            stats.contract_rejections.items(), key=lambda item: (-item[1], item[0]))],
        notes=[*stats.ambiguity_notes, *stats.dispatch_flagged_notes],
    )
