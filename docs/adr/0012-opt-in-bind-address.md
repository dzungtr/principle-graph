# 0012 — `pg serve --host`: an opt-in wider bind, still without authentication

Date: 2026-12-24 · Status: accepted · Amends: ADR-0009, ADR-0011

ADR-0009 made the loopback bind the only access control and offered no `--host` option. In
a container that also keeps out the machine running it: a published port cannot reach a
server on the container's own loopback address.

## Decision

`pg serve --host <address>` binds another address. The default stays `127.0.0.1`. There is
still no authentication, so whoever passes `--host` takes over deciding who can connect.
The server prints a warning when the address is not loopback.

Off loopback, the `Host` header is not checked, because clients use names the server cannot
know. The `Origin` check stays on at every address. Browsers send `Origin` with every POST,
so it still stops a web page that reaches the server through DNS rebinding.

## Considered Options

- **A token required off loopback:** not included. It would protect a careless bind, but
  every client would need the secret. It can be added later, and should come before any use
  where the network does not already limit who can connect.
- **A `--allowed-host` list:** rejected. `Origin` already covers browsers, and any other
  client can send whatever `Host` it likes.
- **Binding every address automatically inside a container:** rejected. It would open the
  server without anyone asking for it.

## Consequences

- On a wider address, anyone who can connect can commit an ingest, and the only undo is
  `pg reset`.
- Another container on the same Docker network can connect even when the port is published
  on `127.0.0.1`.
