# 0011 — A plain HTTP API beside MCP: blocking calls, no authentication

Date: 2026-12-24 · Status: accepted · Extends: ADR-0009

Other applications on the same machine want to use the graph without an MCP client.
They need the same operations the agents have, not a second set.

## Decision

`pg serve` also answers `POST /api/<tool>` on the port that serves `/mcp`. The body is a
JSON object of the tool's parameters and the response is the tool's structured result.
The routes come from the MCP tool registry and run the same tool functions, so both
interfaces share validation, results, error messages and the ingest queue.

Each call blocks until it is done. If the client disconnects, the call is cancelled as an
MCP call is: an ingest that has not reached its commit stage writes nothing.

Callers are server-side processes on this machine, so ADR-0009 still holds: the server
binds `127.0.0.1` and has no authentication. The MCP SDK checks `Host`, `Origin` and body
size on its own route only, so `/api` applies the same checks itself.

## Considered Options

- **Separate handlers for `/api`:** rejected. Limits and errors would drift from the tools.
- **Background jobs with a status route:** rejected. They need a job store, expiry and
  rules for a restart.
- **Streaming progress (SSE):** rejected for now. It can be added without breaking callers.
- **CORS for browser pages, or a wider bind with authentication:** rejected. No caller needs
  them, and any allowed web page could commit an ingest that cannot be undone.

## Consequences

- A new MCP tool is also an HTTP route, with no opt-out.
- Callers need long timeouts, and get no progress.
- A caller that times out cannot tell whether an ingest committed. It must check provenance,
  or resend under the same source id.
- Status codes come from exception types, so a use case that refuses an argument must raise
  `InvalidArgument`; any other `ValueError` is reported as a server failure.
