# 0009 — MCP serving mode: localhost-only HTTP, and ingest commits without review

Date: 2026-12-23 · Status: accepted · Spec: #123

Agents reach the graph through an MCP server as well as the `pg` command line. The server
must decide who approves a graph delta when no person is at a terminal, and who may
connect to a server whose writes cannot be undone.

## Decision

`pg serve` runs one process that serves MCP over Streamable HTTP, bound to `127.0.0.1`
with no authentication. Its `ingest` tool takes the full content of a source plus a
required caller-supplied source id, and commits the resulting graph delta without
Mode-2 review, as `pg ingest --yes` does.

Interactive Mode-2 review stays the default for `pg ingest`. The novelty filter always
runs over MCP and has no opt-out there. `reset` and the maintenance commands are not
exposed over MCP.

## Considered Options

- **Propose a delta, then approve it in a second call:** rejected. It needs a store for
  pending deltas, a pipeline split at the commit, and a check for graph changes between
  the two calls.
- **Ask a person through an approval form during the call:** rejected. It fails for
  headless agents and for clients that cannot show a form.
- **stdio transport:** rejected. Each client starts its own server, so ingests overlap
  and can each miss the entities the other is about to create.
- **Bearer token or OAuth for wider access:** rejected. The graph is single-tenant and
  its agents run on the same machine.
- **Source id derived from a content hash:** rejected. Correcting one typo would create a
  new source, and the ids would be unreadable in provenance.

## Consequences

- Nobody sees an MCP delta before it commits, and the only undo is `pg reset`. The tool
  therefore returns what it committed and what it rejected.
- The bind address is the only access control. There is no `--host` option, and exposing
  the server more widely requires revisiting this decision, including authentication.
- One text sent under two source ids counts as independent support and raises confidence.
  Callers must reuse one stable id per document; the server cannot detect a duplicate.
- One process can run ingests one at a time. A `pg ingest` run in a terminal at the same
  moment is outside that queue.
