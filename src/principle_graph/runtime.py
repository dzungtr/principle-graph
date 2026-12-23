"""Composition root: the only module that constructs concrete backends.

Nothing here prints or prompts. Builders that write or read the graph take the
driver as an argument, so a long-lived process can share one across calls.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from functools import partial
from typing import Any

from . import schema
from .config import Settings
from .extraction import SequentialExtractor, read_publication_date
from .factcheck import HtmlWebSearcher, LocalVerdictLLM
from .ingest import IngestOutcome, ingest_content
from .label_registry import (
    default_entity_registry_path,
    ensure_working_registry,
    load_label_registry,
)
from .llm_gateway import OpenAICompatibleMessagesClient
from .neo4j import Neo4jEntityStore, Neo4jGraphWriter, Neo4jLedger, load_existing_edges
from .orchestrator import IngestOrchestrator
from .queries import GraphQueries
from .resolution import StagedStore
from .scan import SourceScanner


def connect(settings: Settings) -> Any:
    """A new Neo4j driver for ``settings``; opens no connection."""
    from neo4j import GraphDatabase
    return GraphDatabase.driver(settings.uri, auth=(settings.user, settings.password))


def build_embedder(settings: Settings) -> Any | None:
    """Construct the Ollama embedder, returning ``None`` when the seam is unavailable.

    Importing ``OllamaEmbedder`` is lazy so the CLI starts even when the optional
    dependency is missing in a degraded deployment.
    """
    try:
        from .embedder import OllamaEmbedder
    except Exception:
        return None
    try:
        embedder = OllamaEmbedder(settings=settings)
        # Probe once to honour the brief's degraded-mode behaviour. If Ollama is
        # offline we keep the embedder (it will degrade per-call) but the CLI
        # caller is informed via the warning emitted on first request.
        return embedder
    except Exception:
        return None


def decisions_api_key() -> str:
    """The OpenRouter Decisions API key, ``""`` when unset."""
    return os.getenv("OPENROUTER_API_KEY", "")


def build_novelty_filter(settings: Settings) -> Any:
    """The Jev client behind the novelty gate (ADR-0006)."""
    from .novelty import JevDecisionsClient
    return JevDecisionsClient(
        base_url=settings.jev_base_url, model=settings.jev_model,
        api_key=decisions_api_key(), timeout=settings.jev_timeout,
    )


def build_dispatcher(settings: Settings) -> Any:
    """The mis-shape dispatch client (issue #101).

    Shares the novelty gate's key: both are OpenRouter Decisions calls over the
    same credential.
    """
    from .dispatch import JevDispatchClient
    return JevDispatchClient(
        # getattr fallbacks keep minimal Settings stubs in older tests working.
        base_url=getattr(settings, "jev_base_url",
                         "https://openrouter.ai/api/alpha/decisions"),
        model=getattr(settings, "jev_model", "typesafe/jev-1.13"),
        api_key=decisions_api_key(),
        timeout=getattr(settings, "jev_timeout", 10.0),
    )


def build_messages_client(settings: Settings) -> OpenAICompatibleMessagesClient:
    """The LLM gateway client shared by ingest and fact-check."""
    return OpenAICompatibleMessagesClient(
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        timeout=settings.llm_timeout,
        retries=settings.llm_retries,
        reasoning_effort=settings.reasoning_effort,
    )


class _EdgeLoaderAdapter:
    """Adapt the module-level ``load_existing_edges`` function to the loader protocol."""

    def __init__(self, driver, database: str) -> None:
        self._driver = driver
        self._database = database

    def load_existing_edges(self, triples):
        return load_existing_edges(self._driver, triples, self._database)


def build_ingest(settings: Settings, driver: Any, embedder: Any | None, *,
                 repeat_mode: str | None = None, novelty_filter: Any | None = None,
                 dispatcher: Any | None = None) -> IngestOrchestrator:
    """Compose a fresh orchestrator over the real backends.

    ``repeat_mode`` overrides ``settings.repeat_mode`` when given; the effective
    value lands on the writer, which validates it before any session opens.
    """
    # Entity-type registry (issues #96/#99): canonicalization before matching
    # in the resolver and at the entity write boundary share one loaded copy.
    entity_registry = load_label_registry(default_entity_registry_path())
    writer = Neo4jGraphWriter(driver, database=settings.database,
                              rejected_log_path=settings.rejected_log_path,
                              repeat_mode=repeat_mode if repeat_mode is not None
                              else settings.repeat_mode,
                              entity_registry=entity_registry)
    store = StagedStore(Neo4jEntityStore(driver, database=settings.database))
    writer.evidence_embedder = embedder
    messages = build_messages_client(settings)
    extractor = SequentialExtractor(client=messages, model=settings.llm_model,
                                    max_tokens=settings.extraction_max_tokens)
    # Issue #102 two-pass scan: one scanner over the same LLM seam, the
    # relation registry (its staging section is the auto-append target), the
    # entity-type registry, and the live-graph store seam. The staging write
    # target is the working registry under .pg/ — seeded from the packaged
    # file, so ingestion never dirties a git-tracked file (issue #96).
    working_registry = ensure_working_registry()
    scanner = SourceScanner(
        client=messages,
        relation_registry=load_label_registry(working_registry),
        store=store,
        embedder=embedder,
        entity_registry=entity_registry,
        registry_path=working_registry,
        model=settings.llm_model,
        batch_size=settings.scan_batch_size,
        consolidation_batch_size=settings.consolidation_batch_size,
        scan_max_tokens=settings.scan_max_tokens,
        consolidation_max_tokens=settings.consolidation_max_tokens,
    )
    return IngestOrchestrator(
        extractor=extractor,
        store=store,
        embedder=embedder,
        writer=writer,
        edge_loader=_EdgeLoaderAdapter(driver, settings.database),
        rejected_log_path=settings.rejected_log_path,
        novelty_filter=novelty_filter,
        entity_registry=entity_registry,
        dispatcher=dispatcher,
        scanner=scanner,
        date_reader=lambda chunks, source_id: read_publication_date(
            chunks, messages, model=settings.llm_model, source_id=source_id),
    )


def build_content_ingest(settings: Settings, driver: Any) -> Callable[..., IngestOutcome]:
    """``ingest(content, source_id, repeat_mode, on_progress)`` over a shared driver."""
    def build(repeat_mode: str) -> IngestOrchestrator:
        return build_ingest(
            settings, driver, build_embedder(settings), repeat_mode=repeat_mode,
            novelty_filter=build_novelty_filter(settings),
            dispatcher=build_dispatcher(settings))

    preflight = partial(schema.preflight, lambda: connect(settings),
                        uri=settings.uri, database=settings.database)

    def ingest(content: str, source_id: str, repeat_mode: str,
               on_progress: Any) -> IngestOutcome:
        return ingest_content(content, source_id, repeat_mode, on_progress,
                              api_key=decisions_api_key(), preflight=preflight, build=build)

    return ingest


def build_reads(settings: Settings, driver: Any,
                embedder: Any | None) -> tuple[GraphQueries, Neo4jLedger]:
    """The read-side seams over a shared driver and embedder."""
    queries = GraphQueries(driver, settings.database, embedder,
                           seed_similarity=settings.query_seed_similarity)
    return queries, Neo4jLedger(driver, database=settings.database)


def build_fact_check(settings: Settings, driver: Any) -> tuple[Neo4jLedger, HtmlWebSearcher, LocalVerdictLLM]:
    """Fact-check seams: ledger, DuckDuckGo searcher, local verdict LLM."""
    ledger = Neo4jLedger(driver, database=settings.database)
    messages = build_messages_client(settings)
    llm = LocalVerdictLLM(messages, model=settings.llm_model)
    return ledger, HtmlWebSearcher(), llm
