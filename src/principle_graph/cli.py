"""Command-line entry point for Principle Graph."""
from __future__ import annotations

import argparse
import inspect
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import runtime, schema, skills
from .config import ConfigError, Settings
from .extraction_contract import publication_date
from .factcheck import check_scope, fact_check_notice
from .label_registry import (
    default_registry_path,
    default_working_registry_path,
    ensure_working_registry,
)
from .ledger import canonical_source_id, resolve_repeat_mode
from .neo4j import Neo4jGraphWriter, Neo4jLedger
from .novelty import NoveltyFilter
from .orchestrator import IngestOrchestrator
from .queries import EmbedderUnavailable, EntityNotFound, GraphQueries
from .schema import PreflightError


def _driver(settings: Settings):
    return runtime.connect(settings)


def check_connection(settings: Settings) -> int:
    try:
        driver = _driver(settings)
        try:
            driver.verify_connectivity()
            with driver.session(database=settings.database) as session:
                session.run("RETURN 1").consume()
        finally:
            driver.close()
    except Exception as error:  # CLI should provide a useful failure without a traceback.
        print(f"Neo4j connection failed: {error}")
        return 1
    print(f"Connected to Neo4j at {settings.uri}")
    return 0


def apply_schema(settings: Settings) -> int:
    statements = schema.schema_statements()
    try:
        driver = _driver(settings)
        try:
            schema.apply_schema(driver, settings.database, statements)
        finally:
            driver.close()
    except Exception as error:
        print(f"Neo4j schema application failed: {error}")
        return 1
    print("Neo4j schema applied")
    return 0


def _validated_top_k(top_k: int) -> int | None:
    if top_k <= 0:
        print("--top-k must be a positive integer", file=sys.stderr)
        return None
    return top_k


def _render_search_results_markdown(header: str, results: list[dict]) -> None:
    print(header)
    if not results:
        print("No matches above the similarity threshold.")
        return
    for row in results:
        if row.get("name") is not None:
            print(f"- {row['element_id']}  {row['name']} ({row.get('type') or ''}) "
                  f"score={float(row['score']):.4f}")
        else:
            relation = f"relation={row['relation']} " if row.get("relation") else ""
            print(f"- {row['element_id']}  [{row['label']}] {relation}"
                  f"score={float(row['score']):.4f}")
            print(f"    evidence: {row.get('evidence') or ''}")
            print(f"    source_ref: {row.get('source_ref') or ''} "
                  f"confidence={float(row.get('confidence') or 0.0):.2f}")
            roles = ("subject", "object")
            if row.get("state_key") is not None:
                unit = f" {row['unit']}" if row["unit"] else ""
                print(f"    state: {row['state_key']}={row['value']}{unit} "
                      f"as_of={row['as_of']}")
                roles = ("subject",)
            for role in roles:
                node = row.get(role)
                if node:
                    edge = node.get("edge") or ""
                    shown = "entity" if row.get("state_key") is not None else role
                    print(f"    {shown}: {node['element_id']}  {node['name']} "
                          f"({node.get('type') or ''}) via {edge}")


def query_entity_command(settings: Settings, term: str, top_k: int, output_format: str) -> int:
    """Vector-similarity search over :Entity.embedding (replaces fan-out seeding)."""
    if _validated_top_k(top_k) is None:
        return 2
    driver = _driver(settings)
    try:
        queries = GraphQueries(driver, settings.database, _build_embedder(settings),
                               seed_similarity=settings.query_seed_similarity)
        results = queries.search_entities(term, top_k)
        if output_format == "json":
            print(json.dumps({"query": term, "results": results}))
        else:
            _render_search_results_markdown(f"Entities matching: {term}", results)
    except EmbedderUnavailable as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Neo4j query failed: {error}", file=sys.stderr)
        return 1
    finally:
        driver.close()
    return 0


def query_event_command(settings: Settings, term: str, top_k: int, output_format: str) -> int:
    """Vector-similarity search over ledger-row evidence embeddings."""
    if _validated_top_k(top_k) is None:
        return 2
    driver = _driver(settings)
    try:
        queries = GraphQueries(driver, settings.database, _build_embedder(settings),
                               seed_similarity=settings.query_seed_similarity)
        results = queries.search_events(term, top_k)
        if output_format == "json":
            print(json.dumps({"query": term, "results": results}))
        else:
            _render_search_results_markdown(f"Events matching: {term}", results)
    except EmbedderUnavailable as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Neo4j query failed: {error}", file=sys.stderr)
        return 1
    finally:
        driver.close()
    return 0


def entity_show_command(settings: Settings, element_id: str, state: bool, event: bool,
                        output_format: str) -> int:
    """List an entity's linked entities, state rows, or ledger events by elementId."""
    mode = "states" if state else "events" if event else "entities"
    driver = _driver(settings)
    try:
        queries = GraphQueries(driver, settings.database, None,
                               seed_similarity=settings.query_seed_similarity)
        results = queries.entity_view(element_id, mode)
    except EntityNotFound as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Neo4j query failed: {error}", file=sys.stderr)
        return 1
    finally:
        driver.close()
    if output_format == "json":
        print(json.dumps({"element_id": element_id, "mode": mode, "results": results}))
    else:
        print(f"Entity {element_id} — {mode}")
        if not results:
            print("No linked rows.")
        for row in results:
            if mode == "entities":
                print(f"- {row['direction']} {row['relation']}  {row['element_id']}  "
                      f"{row['name']} ({row['type']})")
            elif mode == "states":
                print(f"- {row['element_id']}  {row['state_key']}={row['value']}"
                      f"{(' ' + row['unit']) if row['unit'] else ''} "
                      f"as_of={row['as_of']} confidence={float(row['confidence']):.2f} "
                      f"source_ref={row['source_ref']}")
            else:
                print(f"- {row['element_id']}  [{row['label']}] {row['relation']} "
                      f"(raw: {row['raw_relation'] or 'n/a'}) "
                      f"confidence={float(row['confidence']):.2f} source_ref={row['source_ref']}")
                print(f"    evidence: {row['evidence']}")
    return 0


# ---------------------------------------------------------------------------
# pg ingest: pre-flight + one-shot orchestrator wiring.
# ---------------------------------------------------------------------------


def preflight(settings: Settings) -> None:
    """Pre-flight the configured database; raises :class:`PreflightError`."""
    schema.preflight(lambda: _driver(settings), uri=settings.uri, database=settings.database)


def build_orchestrator(settings: Settings, repeat_mode: str | None = None,
                       novelty_filter: "NoveltyFilter | None" = None) -> tuple[IngestOrchestrator, object]:
    """Compose the orchestrator over the real-backend seams for `pg ingest`.

    ``repeat_mode`` overrides ``settings.repeat_mode`` when given; the effective
    value lands on the writer, which validates it before any session opens.
    """
    driver = _driver(settings)
    orchestrator = runtime.build_ingest(
        settings, driver, _build_embedder(settings),
        repeat_mode=repeat_mode, novelty_filter=novelty_filter,
        dispatcher=_dispatcher_for(settings, no_novelty_filter=False))
    return orchestrator, driver


def _build_embedder(settings: Settings):
    return runtime.build_embedder(settings)


def reset_command(settings: Settings, yes: bool, out=sys.stdout) -> int:
    """Delete every node and relationship in the graph (issue #97).

    Destructive and intentionally coarse: `pg reset` clears the whole graph so
    re-ingesting a demo corpus needs no ad-hoc Cypher. It only ever runs
    behind the explicit ``--yes`` confirmation flag.
    """
    if not yes:
        print(
            "Refusing to reset: this deletes every node and relationship. "
            "Re-run with --yes to confirm.",
            file=sys.stderr,
        )
        return 1
    try:
        driver = _driver(settings)
        try:
            with driver.session(database=settings.database) as session:
                summary = session.run("MATCH (n) DETACH DELETE n").consume()
                counters = summary.counters
        finally:
            driver.close()
    except Exception as error:  # CLI should provide a useful failure without a traceback.
        print(f"Graph reset failed: {error}", file=sys.stderr)
        return 1
    print(
        "Graph reset complete: "
        f"nodes_deleted={counters.nodes_deleted}, "
        f"relationships_deleted={counters.relationships_deleted}",
        file=out,
    )
    return 0


def _interactive_input(prompt: str) -> str:
    """Terminal input for the default interactive Mode-2 review.

    EOF (e.g. piped stdin without ``--yes``) must not silently approve the
    delta; fail with the opt-in hint instead.
    """
    try:
        return input(prompt)
    except EOFError as error:
        raise RuntimeError(
            "interactive Mode-2 review got no terminal input (stdin closed); "
            "re-run with --yes for scripted approval"
        ) from error


def _scripted_approve(_prompt: str) -> str:
    """Scripted approval wired by ``--yes`` for smoke runs and agents."""
    return "approve"


def _novelty_filter_for(settings: Settings, no_novelty_filter: bool):
    """The default always-on gate; ``None`` when opted out."""
    return None if no_novelty_filter else runtime.build_novelty_filter(settings)


def _dispatcher_for(settings: Settings, no_novelty_filter: bool):
    """Mis-shape dispatch; ``None`` when opted out, on the novelty gate's flag."""
    return None if no_novelty_filter else runtime.build_dispatcher(settings)


def ingest_command(
    settings: Settings,
    source_path: str,
    *,
    yes: bool = False,
    input_fn: Callable[[str], str] | None = None,
    out=sys.stdout,
    repeat_mode: str | None = None,
    no_novelty_filter: bool = False,
    published: str | None = None,
) -> int:
    """Pre-flight, run the orchestrator, and emit the end-of-run stats block.

    Mode-2 review interaction: the default runs the interactive approve /
    reject / edit-confidence loop on the terminal. ``yes=True`` opts into
    scripted approval for smoke runs and agents. An explicit ``input_fn``
    (programmatic/test callers) takes precedence over both.

    Repeat-extraction behavior (issue #59): ``repeat_mode`` (the
    ``--repeat-mode`` flag) takes precedence over the ``PG_REPEAT_MODE`` env var
    (already resolved into ``settings``); the default is ``keep-first``. Invalid
    values fail fast with exit code 2 before any pre-flight, model spend, or
    graph write.

    Folder ingest: when ``source_path`` is a directory, every ``*.md`` /
    ``*.markdown`` file inside it (non-recursive, sorted by filename for
    determinism) is ingested through the same orchestrator flow per file, so
    pre-flight, the novelty-gate key check, and the review loop behave exactly
    as a single-file ingest. Source_id stays the filename, so keep-first repeat
    mode still keys per file across re-ingests of the same folder. An empty
    directory fails fast with exit code 2 before any pre-flight; an unsupported
    file inside the folder is skipped with a stderr notice and the rest
    continue. A per-file stats block is emitted, followed by an aggregate
    summary line for folder ingests.
    """
    try:
        effective_mode = resolve_repeat_mode(
            repeat_mode if repeat_mode is not None else settings.repeat_mode
        )
    except ValueError as error:
        print(f"Invalid repeat mode: {error}", file=sys.stderr)
        return 2
    if published is not None and not publication_date(published):
        print(f"Invalid --published: {published!r} is not an ISO 8601 date (YYYY-MM-DD)",
              file=sys.stderr)
        return 2
    path = Path(source_path)
    if not path.exists():
        print(f"Source not found: {source_path}", file=sys.stderr)
        return 2
    # Folder ingest: markdown only (non-recursive), sorted for determinism.
    skipped_files: list[Path] = []
    if path.is_dir():
        entries = sorted(path.iterdir(), key=lambda p: p.name)
        source_files = [p for p in entries
                        if p.is_file() and p.suffix.lower() in (".md", ".markdown")]
        skipped_files = [p for p in entries
                         if p.is_file() and p not in source_files]
        if not source_files:
            print(f"No .md/.markdown files found in directory: {source_path}",
                  file=sys.stderr)
            return 2
    else:
        source_files = [path]
    # ADR-0006 decision 4/6: the gate is always-on, so the Decisions API key is
    # required unless explicitly opted out. Fail before any pre-flight spend.
    if not no_novelty_filter and not runtime.decisions_api_key():
        print(
            "Novelty filter is enabled but OPENROUTER_API_KEY is unset; "
            "set it or pass --no-novelty-filter to opt out.",
            file=sys.stderr,
        )
        return 2
    try:
        preflight(settings)
    except PreflightError as error:
        print(f"Ingest pre-flight failed: {error}", file=sys.stderr)
        print(f"Hint: {error.remediation}", file=sys.stderr)
        return 1
    orchestrator, driver = build_orchestrator(
        settings, repeat_mode=effective_mode,
        novelty_filter=_novelty_filter_for(settings, no_novelty_filter))
    # Issue #101 mis-shape dispatch shares the novelty gate's key and opt-out;
    # set on the composed orchestrator so patched build_orchestrator fakes in
    # tests keep their signature.
    orchestrator.dispatcher = _dispatcher_for(settings, no_novelty_filter)
    orchestrator.published = publication_date(published)
    if input_fn is not None:
        review_input: Callable[[str], str] = input_fn
    elif yes:
        review_input = _scripted_approve
    else:
        review_input = _interactive_input
    for unsupported in skipped_files:
        print(f"Skipping unsupported file: {unsupported.name}", file=sys.stderr)
    ingest_ok = 0
    ingest_failed = 0
    first_failure_code = 0
    try:
        for source_file in source_files:
            code = _ingest_single_file(orchestrator, source_file,
                                       review_input=review_input, out=out)
            if code == 0:
                ingest_ok += 1
            else:
                ingest_failed += 1
                if not first_failure_code:
                    first_failure_code = code
    finally:
        driver.close()
    if path.is_dir():
        summary = (f"Ingested {len(source_files)} files: OK {ingest_ok}, "
                   f"skipped {len(skipped_files)}")
        if ingest_failed:
            summary += f", failed {ingest_failed}"
        print(summary, file=out)
    return first_failure_code


def _ingest_single_file(orchestrator, source_path: Path, *,
                        review_input: Callable[[str], str], out) -> int:
    """Run the orchestrator over one source file and emit its stats block.

    Returns the single-file exit code: 0 approved, 4 rejected, 3 orchestrator
    error, 5 every extracted candidate refused by the extraction contract.
    Used by both the single-file and folder ingest paths so the review loop and
    stats emission behave identically per file.
    """
    try:
        result = orchestrator.run(source_path, input_fn=review_input)
    except Exception as error:
        print(f"Ingest failed: {error}", file=sys.stderr)
        return 3
    print(result.stats.render(), file=out)
    if result.stats.all_contract_rejected:
        print(
            f"Ingest failed: {source_path.name}: all "
            f"{result.stats.extracted_candidates} extracted candidates were rejected "
            "by the extraction contract; nothing committed. "
            f"See {result.stats.rejected_log_path}.",
            file=sys.stderr,
        )
        return 5
    # Decide-mode trigger surfacing (issue #80, ADR-0005): domains that the
    # Decide-mode trigger surfacing (issue #80, ADR-0005): domains among the
    # REVIEW-APPROVED rows are announced for fact-check. Deriving from
    # result.review.approved (not result.delta) keeps a rejected ingest from
    # advertising fact-check candidates that were never committed.
    approved = [*result.review.approved.new_edges, *result.review.approved.updated_edges]
    domains = sorted({edge.domain for edge in approved if edge.domain})
    for line in fact_check_notice(
            domains, getattr(result.graph, "rows_for_domain", None)):
        print(line, file=out)
    return 0 if result.stats.verdict == "approved" else 4


def migrate_ledger_command(settings: Settings, out=sys.stdout) -> int:
    """Run the idempotent ledger backfill and print its report."""
    try:
        driver = _driver(settings)
        try:
            report = Neo4jGraphWriter(driver, database=settings.database).migrate_ledger()
        finally:
            driver.close()
    except Exception as error:  # CLI should provide a useful failure without a traceback.
        print(f"Ledger migration failed: {error}", file=sys.stderr)
        return 1
    print(
        "Ledger migration complete: "
        + ", ".join(f"{key}={value}" for key, value in report.items()),
        file=out,
    )
    return 0


def backfill_sources_command(settings: Settings, out=sys.stdout) -> int:
    """Create :Source nodes and FROM_SOURCE edges for existing ledger rows."""
    try:
        driver = _driver(settings)
        try:
            report = Neo4jGraphWriter(driver, database=settings.database).backfill_sources()
        finally:
            driver.close()
    except Exception as error:  # CLI should provide a useful failure without a traceback.
        print(f"Source backfill failed: {error}", file=sys.stderr)
        return 1
    print(
        "Source backfill complete: "
        + ", ".join(f"{key}={value}" for key, value in report.items()),
        file=out,
    )
    return 0


def backfill_evidence_command(settings: Settings, out=sys.stdout) -> int:
    """Embed un-embedded ledger evidence snippets in place."""
    try:
        driver = _driver(settings)
        try:
            embedder = _build_embedder(settings)
            report = Neo4jGraphWriter(
                driver, database=settings.database, evidence_embedder=embedder
            ).backfill_evidence_embeddings()
        finally:
            driver.close()
    except Exception as error:  # CLI should provide a useful failure without a traceback.
        print(f"Evidence backfill failed: {error}", file=sys.stderr)
        return 1
    print(
        "Evidence backfill complete: "
        + ", ".join(f"{key}={value}" for key, value in report.items()),
        file=out,
    )
    return 0


def backfill_entity_embeddings_command(settings: Settings, out=sys.stdout) -> int:
    """Embed entities that have no embedding."""
    try:
        driver = _driver(settings)
        try:
            report = Neo4jGraphWriter(
                driver, database=settings.database,
                evidence_embedder=_build_embedder(settings),
            ).backfill_entity_embeddings()
        finally:
            driver.close()
    except Exception as error:  # CLI should provide a useful failure without a traceback.
        print(f"Entity backfill failed: {error}", file=sys.stderr)
        return 1
    print(
        "Entity backfill complete: "
        + ", ".join(f"{key}={value}" for key, value in report.items()),
        file=out,
    )
    return 0


def promote_verbs_command(settings: Settings, apply: bool, out=sys.stdout) -> int:
    """Fold staged verbs from the working registry into the packaged registry.

    Dry-run by default: prints the promotion without touching the packaged
    file. ``--apply`` merges the ``proposed:`` labels into the packaged
    ``labels:`` section and clears the staging block — the deliberate human
    review gate that replaces per-ingest diffs (issue #96).
    """
    import yaml

    packaged_path = default_registry_path()
    working_path = ensure_working_registry()
    packaged_text = packaged_path.read_text(encoding="utf-8")
    packaged_doc = yaml.safe_load(packaged_text)
    working_doc = yaml.safe_load(working_path.read_text(encoding="utf-8"))
    staged = (working_doc.get("proposed") or {}).get("labels") or {}
    canonical = set(packaged_doc.get("labels", {}))
    fresh = {name: spec for name, spec in staged.items() if name not in canonical}
    if not fresh:
        print("No staged verbs to promote.", file=out)
        return 0
    if not apply:
        print(f"Would promote {len(fresh)} staged verb(s) to {packaged_path}:", file=out)
        for name in sorted(fresh):
            print(f"  {name}", file=out)
        print("Re-run with --apply to write.", file=out)
        return 0
    # Promote each staged label as a canonical label; drop the staging block.
    block = ""
    for name, spec in sorted(fresh.items()):
        description = str(
            (spec or {}).get("description", "promoted from working registry")
        ).replace("\n", " ")
        block += f"  {name}:\n    description: {description}\n"
    # Append to the end of the file: labels: entries are top-level keys, and
    # the packaged registry's trailing sections tolerate appended labels.
    text = packaged_text.rstrip("\n") + "\n" + block
    packaged_path.write_text(text, encoding="utf-8")
    working_doc["proposed"] = {"labels": {}}
    working_path.write_text(yaml.safe_dump(working_doc, sort_keys=False), encoding="utf-8")
    print(f"Promoted {len(fresh)} verb(s) to {packaged_path}; staging cleared.", file=out)
    return 0


def normalize_relations_command(settings: Settings, out=sys.stdout) -> int:
    """Run the one-off relation normalization pass and print its report."""
    try:
        driver = _driver(settings)
        try:
            report = Neo4jGraphWriter(
                driver, database=settings.database
            ).normalize_relations()
        finally:
            driver.close()
    except Exception as error:  # CLI should provide a useful failure without a traceback.
        print(f"Relation normalization failed: {error}", file=sys.stderr)
        return 1
    print(
        "Relation normalization complete: "
        + ", ".join(f"{key}={value}" for key, value in report.items()),
        file=out,
    )
    return 0


def provenance_command(settings: Settings, source_id: str, out=sys.stdout) -> int:
    """Walk everything one source claimed, including later-contradicted rows."""
    source_id = canonical_source_id(source_id)
    try:
        driver = _driver(settings)
        try:
            rows = Neo4jLedger(driver, database=settings.database).provenance_for_source(source_id)
        finally:
            driver.close()
    except Exception as error:
        print(f"Provenance walk failed: {error}", file=sys.stderr)
        return 1
    print(f"Claims by source '{source_id}': {len(rows)} row(s)", file=out)
    for row in rows:
        print(
            f"- {row.subject} -[{row.relation}]-> {row.object} "
            f"confidence={row.confidence} source_ref={row.source_ref} "
            f"evidence={row.evidence}",
            file=out,
        )
    return 0


def _build_fact_check_seams(settings: Settings):
    """Real fact-check seams: driver, ledger, DuckDuckGo searcher, local verdict LLM."""
    driver = _driver(settings)
    return (driver, *runtime.build_fact_check(settings, driver))


def fact_check_command(
    settings: Settings,
    *,
    domain: str | None = None,
    source: str | None = None,
    out=sys.stdout,
) -> int:
    """Run decide-mode fact-checking over a domain's or a source's rows (ADR-0005)."""
    if (domain is None) == (source is None):
        print("Provide exactly one of --domain or --source.", file=sys.stderr)
        return 2
    try:
        driver, store, searcher, llm = _build_fact_check_seams(settings)
        try:
            run = check_scope(
                store, searcher=searcher, llm=llm, model=settings.llm_model,
                now=lambda: datetime.now(timezone.utc).isoformat(),
                domain=domain, source_id=source,
            )
        finally:
            if driver is not None:
                driver.close()
    except Exception as error:
        print(f"Fact-check failed: {error}", file=sys.stderr)
        return 1
    label = f"domain '{run.domain}'" if run.domain is not None else f"source '{run.source_id}'"
    print(
        f"Fact-check over {label}: {len(run.rows)} row(s) checked, "
        f"{run.report['verdicts_created']} verdict(s) appended "
        f"({run.report['rows_not_found']} row(s) not found).",
        file=out,
    )
    for receipt in run.receipts:
        print(
            f"- {receipt.subject} -[{receipt.relation}]-> {receipt.object} "
            f"= {receipt.verdict} (confidence {receipt.confidence:.2f}, "
            f"model={receipt.model}, search={receipt.search_provider})",
            file=out,
        )
    if run.walked:
        print(f"Verdicts recorded for source '{run.source_id}': {len(run.walked)}", file=out)
    return 0


def install_skills_command(yes: bool) -> int:
    """Copy the packaged agent skills to ``~/.agents/skills`` after confirmation."""
    try:
        plan = skills.plan_install()
        pending = [skill for skill in plan if skill.status != "unchanged"]
        print(f"Skills for {skills.install_dir()}:")
        notes = {
            "new": "create",
            "unchanged": "up to date",
            "differs": "OVERWRITE: differs from this version (local edits or an older release)",
        }
        for skill in plan:
            link = ""
            if skill.target.resolve() != skill.target.parent.parent.resolve() / skill.name / "SKILL.md":
                link = f" (symlink to {skill.target.resolve()})"
            print(f"  {skill.target}{link} - {notes[skill.status]}")
        if not pending:
            print("Nothing to write.")
            return 0
        if not yes and not _confirmed(f"Write {len(pending)} file(s)? [y/N] "):
            return 1
        for skill in pending:
            skills.write_skill(skill)
            print(f"Wrote {skill.target}")
    except OSError as error:
        print(f"Skill install failed: {error}", file=sys.stderr)
        return 1
    return 0


def _confirmed(prompt: str) -> bool:
    """Ask on a terminal; anything but yes, including no terminal at all, is a no."""
    if not sys.stdin.isatty():
        print("Nothing written: stdin is not a terminal; re-run with --yes to write.",
              file=sys.stderr)
        return False
    try:
        answer = input(prompt)
    except (EOFError, KeyboardInterrupt):
        answer = ""
        print()
    if answer.strip().lower() in ("y", "yes"):
        return True
    print("Nothing written.", file=sys.stderr)
    return False


def _port(value: str) -> int:
    port = int(value)
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return port


def serve_command(settings: Settings, port: int, host: str) -> int:
    """Run the MCP and HTTP API server on ``host`` until interrupted."""
    from . import serve  # loads the MCP SDK, which no other command needs

    try:
        listener = serve.bind(port, host)
    except OSError as error:
        print(f"Cannot serve on {host} port {port}: {error}", file=sys.stderr)
        return 1
    print(f"Serving MCP at {serve.url(listener)}")
    print(f"HTTP API: POST {serve.url(listener, '/api/<method>')}")
    print(f"Rejected log: {Path(settings.rejected_log_path).resolve()}")
    print(f"Working registry: {default_working_registry_path().resolve()}", flush=True)
    if not serve.is_loopback(listener):
        print("Warning: this address is reachable from outside this machine or container, and "
              "there is no authentication. Anyone who can reach it can read the graph and "
              "write to it, and an ingest cannot be undone.", file=sys.stderr, flush=True)
    try:
        serve.run(settings, listener)
    except KeyboardInterrupt:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The ``pg`` CLI parser with all subcommands registered."""
    parser = argparse.ArgumentParser(description="Principle Graph local knowledge-graph tools")
    subparsers = parser.add_subparsers(dest="command")
    check = subparsers.add_parser("check", help="verify Neo4j connectivity")
    check.set_defaults(handler=lambda: check_connection(Settings.from_env()))
    init = subparsers.add_parser("init", help="verify connectivity and apply the graph schema")
    init.set_defaults(handler=lambda: apply_schema(Settings.from_env()))
    query = subparsers.add_parser(
        "query",
        help="vector search over entities and evidence",
        description=(
            "Vector-similarity search over the graph's embeddings: entities "
            "(`pg query entity`) and evidence text on ledger rows (`pg query "
            "event`). Read-only; every match carries its elementId so the next "
            "command can be bound to it. Requires a reachable Ollama embedder."
        ),
    )
    query_sub = query.add_subparsers(dest="query_command")
    qentity = query_sub.add_parser(
        "entity",
        help="vector-similarity search over :Entity embeddings",
        description=(
            "Embed the search term and rank :Entity nodes by embedding "
            "similarity (entity_embedding index) above the "
            "PG_QUERY_SEED_SIMILARITY threshold. Duplicates are expected "
            "when same-named entities differ by type; elementId binds the "
            "next command."
        ),
    )
    qentity.add_argument("term", help="search text embedded and matched against entity embeddings")
    qentity.add_argument("--top-k", type=int, default=5)
    qentity.add_argument("--format", choices=("markdown", "json"), default="markdown")
    qentity.set_defaults(
        handler=lambda a: query_entity_command(Settings.from_env(), a.term, a.top_k, a.format))
    qevent = query_sub.add_parser(
        "event",
        help="vector-similarity search over evidence embeddings",
        description=(
            "Embed the search term and rank :ExtractionEvent and :StateEvent "
            "ledger rows by evidence-text similarity above the "
            "PG_QUERY_SEED_SIMILARITY threshold. Each kind is guaranteed half "
            "of --top-k when it has enough matches. Relationship hits carry "
            "the entity pair; state hits carry one entity, state key, value "
            "and as_of."
        ),
    )
    qevent.add_argument("term", help="search text embedded and matched against evidence embeddings")
    qevent.add_argument("--top-k", type=int, default=5)
    qevent.add_argument("--format", choices=("markdown", "json"), default="markdown")
    qevent.set_defaults(
        handler=lambda a: query_event_command(Settings.from_env(), a.term, a.top_k, a.format))
    entity = subparsers.add_parser(
        "entity",
        help="inspect one entity by elementId",
        description=(
            "Read-only inspection of a single :Entity node, addressed by its "
            "Neo4j elementId (from `pg query entity` output)."
        ),
    )
    entity_sub = entity.add_subparsers(dest="entity_command")
    show = entity_sub.add_parser(
        "show",
        help="list an entity's linked entities, states, or events",
        description=(
            "List what one entity links to. Default lists distinct neighbor "
            "entities over typed edges with direction; --state lists "
            "StateEvent rows via HAS_STATE_EVENT; --event lists linked "
            "ExtractionEvent/StateEvent ledger rows. --state and --event are "
            "mutually exclusive."
        ),
    )
    show.add_argument("element_id", help=":Entity elementId (from `pg query entity` output)")
    show_flags = show.add_mutually_exclusive_group()
    show_flags.add_argument("--state", action="store_true",
                            help="list StateEvent rows linked via HAS_STATE_EVENT")
    show_flags.add_argument("--event", action="store_true",
                            help="list linked ExtractionEvent/StateEvent ledger rows")
    show.add_argument("--format", choices=("markdown", "json"), default="markdown")
    show.set_defaults(
        handler=lambda a: entity_show_command(Settings.from_env(), a.element_id,
                                              a.state, a.event, a.format))
    ingest = subparsers.add_parser("ingest", help="ingest a Markdown or PDF source")
    ingest.add_argument(
        "path",
        help="path to a .md/.markdown or .pdf source, or a directory whose "
             "*.md/*.markdown files are ingested (non-recursive)",
    )
    ingest.add_argument("--yes", action="store_true",
                        help="approve the Mode-2 delta without prompting (smoke runs and agents)")
    ingest.add_argument("--repeat-mode", default=None,
                        help="repeat-extraction behavior for a claim re-ingested from the "
                             "same source: keep-first (default; re-ingest is a no-op) or "
                             "refresh (replace the matched ledger row, then recompute the "
                             "arrow). Overrides PG_REPEAT_MODE.")
    ingest.add_argument("--no-novelty-filter", action="store_true",
                        help="skip the Jev novelty gate (ADR-0006) for bulk "
                             "re-ingests and backfills; default gate requires "
                             "OPENROUTER_API_KEY")
    ingest.add_argument("--published", default=None, metavar="YYYY-MM-DD",
                        help="publication date that relative as_of expressions are "
                             "resolved against; by default it is read from the "
                             "document. Applies to every file of a folder ingest.")
    ingest.set_defaults(handler=lambda a: ingest_command(Settings.from_env(), a.path, yes=a.yes,
                                                       published=a.published,
                                                       repeat_mode=a.repeat_mode,
                                                       no_novelty_filter=a.no_novelty_filter))
    migrate = subparsers.add_parser(
        "migrate-ledger",
        help="backfill one :ExtractionEvent ledger row per existing typed edge (ADR-0002)",
        description=(
            "Backfill the extraction ledger in place (ADR-0002, PRD #57): every "
            "existing typed edge becomes exactly one :ExtractionEvent row seeded "
            "from that edge's confidence, evidence (first item — the row shape "
            "carries a single evidence string), and source ref; single-row "
            "aggregates equal the prior confidence, so arrow values do not move. "
            "Idempotent: re-running matches previously created rows by "
            "(subject, relation, object, source_ref) identity and changes no "
            "state — timestamps included — so the command is safe to repeat. "
            "Legacy evidence/source_ref properties are removed from migrated "
            "arrows; apply 'pg init' first so the ledger index exists."
        ),
    )
    migrate.set_defaults(handler=lambda: migrate_ledger_command(Settings.from_env()))
    backfill = subparsers.add_parser(
        "backfill-sources",
        help="create :Source nodes and FROM_SOURCE edges for existing ledger rows (ADR-0004)",
        description=(
            "Backfill per-source provenance in place (ADR-0004, issue #79): one "
            ":Source node per source id — the source_ref prefix before the first "
            "colon — carrying the id and first-seen metadata, plus a FROM_SOURCE "
            "edge from every ledger row to its source. The denormalized "
            "source_ref string on rows is untouched; ledger identity depends on "
            "it. Idempotent: re-running matches already-linked rows and existing "
            ":Source nodes and changes no state — timestamps included — so the "
            "command is safe to repeat. New ingestion writes the link "
            "automatically; only pre-existing rows need this pass."
        ),
    )
    backfill.set_defaults(handler=lambda: backfill_sources_command(Settings.from_env()))
    provenance = subparsers.add_parser(
        "provenance",
        help="walk everything one source claimed, including rows later contradicted (ADR-0004)",
        description=(
            "Provenance walk (ADR-0004, issue #79): follow FROM_SOURCE edges from "
            "the :Source node back to every ledger row that source produced — "
            "rows a later verdict or re-aggregation contradicted included — with "
            "their refs and evidence. Read-only over the ledger: what a source "
            "claimed stays visible whatever happened to it afterwards."
        ),
    )
    provenance.add_argument(
        "source_id",
        help=":Source node id — the source_ref prefix before the first colon, e.g. book-1",
    )
    provenance.set_defaults(
        handler=lambda a: provenance_command(Settings.from_env(), a.source_id))
    backfill_ev = subparsers.add_parser(
        "backfill-evidence-embeddings",
        help="embed un-embedded ledger evidence snippets (evidence-search slice)",
        description=(
            "Idempotent backfill: every ExtractionEvent / StateEvent without an "
            "evidence_embedding gets one via the local Ollama bge-m3 embedder "
            "(ADR-0001). Rows whose embedder is unavailable are skipped and "
            "picked up on the next run. Requires Ollama to be reachable."
        ),
    )
    backfill_ev.set_defaults(
        handler=lambda: backfill_evidence_command(Settings.from_env()))
    backfill_entity = subparsers.add_parser(
        "backfill-entity-embeddings",
        help="embed entities that have no name embedding",
        description=(
            "Idempotent backfill: every Entity without an embedding gets one from "
            "its name via the local Ollama bge-m3 embedder (ADR-0001), so "
            "`pg query entity` and semantic resolution can see it. Entities whose "
            "embedding request fails are counted as skipped and picked up on the "
            "next run."
        ),
    )
    backfill_entity.set_defaults(
        handler=lambda: backfill_entity_embeddings_command(Settings.from_env()))
    normalize = subparsers.add_parser(
        "normalize-relations",
        help="re-canonicalize ledger relations through the relation registry (ADR-0003)",
        description=(
            "One-off relation normalization pass (ADR-0003, PRD #76 slice 1): "
            "every ledger row is re-canonicalized through the versioned "
            "relation registry — alias spellings collapse onto their canonical "
            "verb, inverse-pair spellings flip to the canonical direction, and "
            "same-source verb variants collapse onto one row whose identity "
            "uses the canonical verb. The extracted verb is preserved as the "
            "row's raw_relation; unknown verbs pass through uncanonicalized "
            "and are counted in the report. Idempotent: a second run computes "
            "an empty plan and changes no state — timestamps included — so the "
            "command is safe to repeat after registry edits."
        ),
    )
    normalize.set_defaults(
        handler=lambda: normalize_relations_command(Settings.from_env())
    )
    promote = subparsers.add_parser(
        "promote-verbs",
        help="fold staged verbs from the working registry into the packaged registry",
        description=(
            "Deliberate promotion gate (issue #96): the working registry at "
            ".pg/relation-registry.yaml accumulates scan-staged verbs during "
            "ingestion; this command reviews and merges them into the "
            "git-tracked packaged registry. Dry-run by default; pass --apply "
            "to write."
        ),
    )
    promote.add_argument(
        "--apply", action="store_true",
        help="write the promotion into the packaged registry (default: dry-run)",
    )
    promote.set_defaults(
        handler=lambda a: promote_verbs_command(Settings.from_env(), apply=a.apply)
    )
    factcheck = subparsers.add_parser(
        "fact-check",
        help="decide-mode fact-checking over ledger rows (ADR-0005)",
        description=(
            "Fact-check ledger rows (PRD #76 slice 4, ADR-0005): for every row "
            "in a domain (--domain) or claimed by a source (--source), a "
            "web-search-grounded verdict LLM produces support / refute / "
            "unclear verdicts with confidence, evidence URLs, and model + "
            "search provenance, stored as append-only :Verdict nodes CHECKS-"
            "wired to the rows. Rows and arrows are never mutated — verdicts "
            "inform, a human decides. Re-runs append fresh verdicts; per-source "
            "walking rides the :Source layer."
        ),
    )
    group = factcheck.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--domain",
        help="check every ledger row carrying this domain tag",
    )
    group.add_argument(
        "--source",
        help="check every ledger row claimed by this source id",
    )
    factcheck.set_defaults(
        handler=lambda args: fact_check_command(
            Settings.from_env(), domain=args.domain, source=args.source)
    )
    reset = subparsers.add_parser(
        "reset",
        help="delete all nodes and relationships (destructive; issue #97)",
        description=(
            "Delete every node and relationship in the graph (PRD #95 story "
            "25): resetting a demo corpus becomes one command instead of "
            "ad-hoc Cypher. Destructive: the whole graph is cleared, nothing "
            "is archived. Only runs behind the --yes confirmation flag; "
            "without it the command refuses and changes no state."
        ),
    )
    reset.add_argument(
        "--yes",
        action="store_true",
        help="confirm the destructive delete of all nodes and relationships",
    )
    reset.set_defaults(
        handler=lambda args: reset_command(Settings.from_env(), yes=args.yes)
    )
    install = subparsers.add_parser(
        "install-skills",
        help="write the pg-query and pg-research agent skills to ~/.agents/skills",
        description=(
            "Write the packaged pg-query and pg-research agent skills to "
            "~/.agents/skills/<name>/SKILL.md. Lists the files first and asks "
            "before writing, including before replacing a copy that differs."
        ),
    )
    install.add_argument("--yes", action="store_true",
                         help="write without prompting, replacing copies that differ")
    install.set_defaults(handler=lambda args: install_skills_command(args.yes))
    server = subparsers.add_parser(
        "serve",
        help="run the MCP and HTTP API server",
        description=(
            "Serve the graph's tools, including ingest and fact_check, over MCP "
            "(Streamable HTTP) at http://<host>:<port>/mcp and as plain JSON at "
            "POST http://<host>:<port>/api/<tool>. There is no authentication."
        ),
    )
    server.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default: %(default)s, this machine only); "
                             "any other address lets whoever can reach it write to the graph")
    server.add_argument("--port", type=_port, default=8420,
                        help="port to listen on (default: %(default)s)")
    server.set_defaults(handler=lambda args: serve_command(
        Settings.from_env(), args.port, args.host))
    for sub in (check, init, query, ingest, migrate, backfill, provenance,
                backfill_entity, normalize, factcheck, reset, entity):
        handler = sub._defaults.get("handler")
        if handler is not None:
            params = len(inspect.signature(handler).parameters)
            if params == 0:
                sub.set_defaults(handler=lambda a, h=handler: h())
            else:
                sub.set_defaults(handler=handler)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    handler = getattr(args, "handler", None)
    if handler is None:
        # Bare `pg query` / `pg entity` with no subcommand: usage error, not a crash.
        print("Missing subcommand; see `pg --help`.", file=sys.stderr)
        return 2
    try:
        return handler(args)
    except ConfigError as error:
        print(f"Invalid configuration: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
