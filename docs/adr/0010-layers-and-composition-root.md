# 0010 — Layers in a flat package, with one composition root

Date: 2026-12-23 · Status: accepted · Spec: #123

A second interface, the MCP server (ADR-0009), has to do everything the command line does.
While backends were built, reads were written and the fact-check sequence was defined inside
`cli.py`, it could only reuse them by importing the CLI, and a read had to construct the
graph writer.

## Decision

The package stays flat. Layers are a convention over module names:

| Layer | Modules | May import |
|---|---|---|
| Interface | `cli`, `serve` | everything below |
| Composition root | `runtime` | everything below |
| Use cases | `orchestrator`, `ingest`, `factcheck.check_scope` | adapters' protocols, domain |
| Adapters | `neo4j`, `queries`, `schema`, `embedder`, `llm_gateway` | domain |
| Domain | `ledger`, `state`, `normalization`, `label_registry`, `extraction_contract`, `extraction`, `reduction`, `paging`, `review`, `resolution`, `scan`, `novelty`, `dispatch`, `fanout`, `config` | each other |

`tests/test_architecture.py` pins seven rules:

1. No module imports `principle_graph.cli`.
2. The `neo4j` driver package is imported only in `runtime.py`.
3. `print` and `input` are called only in `cli.py` and `review.py`.
4. The environment is read only in `config.py` and `runtime.py`.
5. Every file in `data/` matches a package-data pattern.
6. The `mcp` SDK is imported only in `serve.py`.
7. Only `cli.py` imports `serve`, and only inside the `pg serve` handler.

The "May import" column is not itself tested.

## Considered Options

- **Sub-packages (`domain/`, `store/`, `app/`):** rejected. About 200 test import lines and
  every documented path would change, with no gain to the second interface.
- **Moving the maintenance jobs out of `Neo4jGraphWriter`:** rejected. They stay CLI-only,
  and many tests use them through the writer.
- **A `Runtime` class:** rejected. Plain functions taking `(settings, driver, embedder)` are
  enough, and the server holds its own long-lived objects.

## Consequences

- Builders take a `driver` argument, so one process can share a driver across calls.
  `schema.preflight` is the exception: it closes the driver it is given.
- Ledger reads go through `Neo4jLedger`, which loads no registry and joins no open ingest
  transaction.
