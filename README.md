# Principle Graph

A local Python prototype for storing and querying evidence-backed reasoning in Neo4j.

## Requirements

- Python 3.12 or newer
- Docker Compose (or a compatible Compose implementation)
- Neo4j Community 5.x (provided by `docker-compose.yml`)

## Install

From the repository root:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

The package installs the `pg` command and its Neo4j and pypdfium2 dependencies.

### Container image

Releases after 0.2.0 also publish `ghcr.io/dzungtr/principle-graph` for `linux/amd64` and
`linux/arm64`. Its entrypoint is `pg`, and it runs as user 1000 in `/data`:

```sh
docker run --rm --network host --env-file .env \
  -v pg_data:/data ghcr.io/dzungtr/principle-graph:latest query entity "interest rates"
```

`localhost` in `.env` means the container itself unless you pass `--network host`. Without
it, point `NEO4J_URI`, `MODEL_GATEWAY_URL` and `OLLAMA_BASE_URL` at addresses the container
can reach.

To run `pg serve` in a container, make it listen on every address inside the container and
publish the port on this machine only (`--host` needs a release after 0.2.0):

```sh
docker run --rm --env-file .env -v pg_data:/data -p 127.0.0.1:8420:8420 \
  ghcr.io/dzungtr/principle-graph:latest serve --host 0.0.0.0
```

Keep the `127.0.0.1:` in `-p`: without it, Docker publishes the port to your whole network,
and the server has [no authentication](#access).

## Start Neo4j

Create the local environment file used by Compose and the CLI:

```sh
cp .env.example .env
set -a; . ./.env; set +a
```

Start Neo4j Community:

```sh
docker compose up -d
```

Neo4j is exposed at `bolt://localhost:7687` and its browser at
`http://localhost:7474`. The defaults in `.env.example` are `neo4j` / `principlegraph`.
Override `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`, or `NEO4J_DATABASE` in `.env`
as needed.

If using rootless Podman through its Docker-compatible socket, set
`DOCKER_HOST=unix://${XDG_RUNTIME_DIR}/podman/podman.sock` before running Compose.

Verify connectivity and apply the graph schema:

```sh
pg check
pg init
```

## Agent skills

The package ships two agent skills: `pg-query` (answer from the graph) and
`pg-research` (research a topic starting from it). Install them with:

```sh
pg install-skills        # lists the files, then asks before writing
pg install-skills --yes  # no prompt, for scripts
```

They are written to `~/.agents/skills/<name>/SKILL.md`. A copy that differs from
the packaged one is marked before you confirm; `--yes` replaces it. Run the
command again after upgrading. Without a terminal, nothing is written unless
`--yes` is given.

Claude Code reads `~/.claude/skills`, so link the skills there if you use it:

```sh
mkdir -p ~/.claude/skills
ln -s ~/.agents/skills/pg-query ~/.agents/skills/pg-research ~/.claude/skills/
```

The skills run `pg` from any directory. `pg` does not load `.env`, so if your
settings differ from the defaults in `.env.example`, export them in the agent's
shell.

## Query

The old fan-out `pg query <text>` command (ranked reasoning directions) has
been replaced by read-only vector-search subcommands. Every match carries its
Neo4j `elementId`, so commands chain: search first, then show by elementId.

Search entities by embedding similarity (duplicates are expected when
same-named entities differ by type):

```sh
pg query entity "interest rates" 
pg query entity "interest rates" --top-k 10 --format json
```

Search evidence text across `:ExtractionEvent` and `:StateEvent` ledger rows. A
relationship hit carries the entity pair it connects. A state hit (a figure,
date or other fact about one entity) has that entity as `subject`, a null
`object`, and `state_key`, `value`, `unit` and `as_of`. Each kind is guaranteed
half of `--top-k` when it has enough matches:

```sh
pg query event "rates rising"
pg query event "rates rising" --format json
```

Both commands require a reachable Neo4j instance, a reachable Ollama embedder,
and data already committed to the graph; the similarity threshold reuses
`PG_QUERY_SEED_SIMILARITY`.

Inspect one entity by its elementId — linked entities by default, or its state
rows / ledger rows with `--state` / `--event` (mutually exclusive):

```sh
pg entity show 4:abc:1
pg entity show 4:abc:1 --state
pg entity show 4:abc:1 --event
```

Run `pg query --help` and `pg entity show --help` for all options. JSON output
is structured on stdout; notices go to stderr.

## Reset

`pg reset` deletes every node and relationship in the graph. It is intentionally
coarse — there is no per-source undo — and only runs behind the explicit `--yes`
confirmation flag:

```sh
pg reset --yes
```

Without `--yes` it refuses and prints a reminder (exit 1). On success it prints
the deletion counters (`nodes_deleted`, `relationships_deleted`). Use it to
re-ingest a demo corpus from a clean graph without ad-hoc Cypher.

## Ingest

`pg ingest <path>` runs the full pipeline (load source by extension, chunk,
sequential extraction, resolution, delta assembly, Mode-2 review, commit, stats)
in one blocking invocation:

```sh
pg ingest path/to/source.md
pg ingest path/to/source.pdf
pg ingest path/to/notes/   # folder ingest
```

When `<path>` is a **directory**, every `*.md` / `*.markdown` file directly
inside it (non-recursive, sorted by filename) is ingested one at a time through
the same pipeline: a pre-flight runs once up front, then each file goes through
extraction, review, and commit with its own stats block, followed by an
aggregate summary line (e.g. `Ingested 3 files: OK 2, skipped 1`). An empty
directory fails fast with exit code 2 before any model spend; an unsupported
file inside the folder is skipped with a stderr notice and the rest continue.
Source references stay keyed by filename, so `keep-first` repeat mode works
across re-ingests of the same folder.

### Publication date

Phrases such as "last year" or "in May" are dated against the source's publication
date. `pg ingest` asks the model to read it from the document once and prints it in
the end-of-run transcript. Supply or correct it with `--published`:

```sh
pg ingest path/to/source.md --published 2026-09-01
```

The value must be an ISO 8601 date, and applies to every file of a folder ingest.
If no date is found the transcript says `publication date: unknown`; today's date is
never used in its place. Under the default `keep-first` repeat mode, rows already in
the ledger keep their old `as_of`; pass `--repeat-mode refresh` to replace them.

### Mode-2 review interaction

By default the final Graph delta review is **interactive**: the delta is printed
and the terminal prompts `approve, reject, or edit confidence`:

- **approve** (`a`) — commit the delta and print the end-of-run stats (exit 0)
- **reject** (`r`) — commit nothing; Rejected records with full provenance
  (candidate edge, source ref, evidence, scope conditions, reason, decision)
  are appended to `PG_REJECTED_LOG_PATH` and the command exits **4**
- **edit** (`e`) — set a new confidence (0.0–1.0) on the first edge and
  re-render the delta before deciding

For smoke runs and agents, pass `--yes` to skip the prompt and approve the
delta scripted:

```sh
pg ingest path/to/source.md --yes
```

If stdin closes before a decision (e.g. piped input without `--yes`), the run
fails with a reminder to use `--yes` rather than silently approving.

### Repeat-extraction behavior

By default a claim re-ingested from the same source reference is a **no-op**
(`keep-first`: the matched ledger row is never overwritten, so re-ingest can
never wobble the graph). To let a source deliberately refine its claim, opt
into `refresh`: the matched row's values are replaced and the arrow's
aggregate recomputes from all rows.

```sh
pg ingest path/to/source.md --repeat-mode refresh
```

Precedence: the `--repeat-mode` flag overrides the `PG_REPEAT_MODE` env var,
which overrides the default (`keep-first`). Invalid values fail fast with a
clear error (exit 2) before any pre-flight or graph write.

### End-of-run transcript

After the review decision, `pg ingest` prints the end-of-run stats transcript.
Beyond the basics (source, chunks, extraction/embedding request counts,
ambiguity notes, Mode-2 verdict, committed counts, elapsed seconds) it includes
the v2 pipeline stages:

- **Scan calls** — `scan calls: N (consolidation calls: M)` from the two-pass
  scan: N batched inventory calls plus M batched clustering consolidation calls
  over the unmatched remainder. Omitted when the scan produced nothing or was not run.
- **Dispatch counts** — `dispatch: N calls, B bypassed, D dropped` with a
  per-step breakdown (`steps: decompose=2, ...`) and one `flagged:` note per
  candidate routed to review. `bypassed` are well-formed triples that skipped
  dispatch entirely; `dropped` were discarded as noise or invalid payloads.
  Omitted when the dispatcher is opted out (`--no-novelty-filter`, which skips
  both Jev seams).
- **State tracking** — `states: N committed; filtered states: ...` plus unknown
  state keys passed through uncanonicalized (never-reject stance).

### Source provenance

Every ledger row links to a `:Source` node — one per source id (the
`source_ref` prefix before the first colon, e.g. `book-1` in
`book-1:chapter-2/page-14`) — via a `FROM_SOURCE` edge (ADR-0004). New
ingestion writes the link automatically. Existing graphs backfill with:

```sh
pg backfill-sources
```

Entities without a name embedding are invisible to `pg query entity` and to
semantic resolution. Embed them with (idempotent, needs Ollama):

```bash
pg backfill-entity-embeddings
```

The pass is idempotent: a second run changes no state. The denormalized
`source_ref` string on rows is untouched — ledger identity depends on it — and
rows whose reference lacks a valid source id prefix are reported as errors
rather than linked.

To walk everything one source claimed (rows later contradicted included):

```sh
pg provenance book-1
```

### Environment

`pg ingest` reads the same `.env` settings as the rest of the CLI. The relevant
variables (all optional; defaults shown):

| Variable | Default | Purpose |
| --- | --- | --- |
| `MODEL_GATEWAY_URL` | `http://localhost:8000` | OpenAI-compatible extraction gateway |
| `LLM_MODEL` / `MODEL_GATEWAY_MODEL` | `z-ai/glm-5.3-flash` | Extraction model id |
| `MODEL_GATEWAY_API_KEY` | `local-placeholder` | Bearer token sent to the gateway |
| `PG_LLM_TIMEOUT` | `60` | Seconds a gateway request may sit without receiving data (not a cap on total call time) |
| `PG_LLM_RETRIES` | `2` | Extra attempts after an unusable reply (truncated, malformed, missing tool call, provider error); HTTP and network errors are not retried |
| `PG_REASONING_EFFORT` | unset | `reasoning_effort` sent to the gateway: `max`, `xhigh`, `high`, `medium`, `low`, `minimal` or `none`; unset keeps the model's default |
| `PG_SCAN_MAX_TOKENS` | `16384` | Output token limit per scan call |
| `PG_CONSOLIDATION_MAX_TOKENS` | `16384` | Output token limit per consolidation call |
| `PG_EXTRACTION_MAX_TOKENS` | `16384` | Output token limit per extraction call |
| `PG_SCAN_BATCH_SIZE` | `4` | Chunks per scan call |
| `PG_CONSOLIDATION_BATCH_SIZE` | `80` | Verb and entity candidates per consolidation call |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local bge-m3 embeddings service |
| `OLLAMA_MODEL` | `bge-m3` | Embedding model id |
| `PG_REJECTED_LOG_PATH` | `.pg/rejected.jsonl` | Where review, dispatch and contract rejections are appended |
| `PG_REPEAT_MODE` | `keep-first` | Repeat-extraction behavior (`keep-first` or `refresh`); overridden by `--repeat-mode` |

### Pre-flight and exit codes

Before any model spend, `pg ingest` checks that Neo4j is reachable and that
the uniqueness constraint plus vector index are present. Failures print the
remediation command on stderr and exit non-zero:

- **1** — pre-flight failed (`pg check` / `pg init` hint printed)
- **2** — source path missing, an invalid `--repeat-mode` / `PG_REPEAT_MODE` value, or an invalid LLM setting above
- **3** — orchestrator error during the run
- **4** — Mode-2 review rejected the delta (nothing committed, JSONL log appended)
- **5** — candidates were extracted but the extraction contract rejected every one
  (nothing committed, JSONL log appended)
- **0** — approved and committed

Folder ingest processes every file and exits with the first failing file's code.

Candidates that fail the [extraction contract](docs/extraction-contract.md) are
counted by reason in the end-of-run transcript (`contract rejections:`) and appended to
`PG_REJECTED_LOG_PATH`, one JSON line each, marked `"stage": "contract"`.

Gateway and Ollama are intentionally NOT pre-flighted; their errors surface on
the first real call.

### Degraded mode (Ollama offline)

When Ollama is unreachable the embedder seam degrades gracefully: it warns once
and returns `None`, the semantic resolution layer is skipped, and the alias and
structural layers still run. Entities ingested without embeddings can be
re-embedded later once the service is back.

## Serve over MCP and HTTP (`pg serve`)

`pg serve` runs an MCP server over Streamable HTTP, so agents can use the graph
without calling the CLI. The same tools are also a plain
[HTTP API](#http-api) for other applications. Start Neo4j and apply the schema first (see
[Start Neo4j](#start-neo4j)), export the environment variables below, then run it
in the foreground from the folder whose `.pg/` you want to use:

```sh
pg serve                # http://127.0.0.1:8420/mcp
pg serve --port 9000    # if 8420 is taken
pg serve --host 0.0.0.0 # reachable from other machines; read "Access" first
```

Startup prints both URLs and the absolute paths of the rejected log and the working
relation registry. Stop it with Ctrl-C. The server starts even when Neo4j, Ollama
or the model gateway is down.

Register it with Claude Code while the server is running (change the port here if
you changed it above):

```sh
claude mcp add --transport http principle-graph http://127.0.0.1:8420/mcp
```

### Tools

| Tool | Parameters (defaults) | What it does |
| --- | --- | --- |
| `search_entities` | `term`, `top_k` (5, max 100) | Find entities by meaning |
| `search_events` | `term`, `top_k` (5, max 100) | Search claim and state evidence by meaning |
| `get_entity` | `element_id`, `view` (`entities`, `states` or `events`; default `entities`) | One entity's links, state rows or ledger events |
| `get_provenance` | `source_id`, `offset` (0), `limit` (50, max 100) | Everything one source claimed |
| `ingest` | `content`, `source_id`, `repeat_mode` (`keep-first` or `refresh`; default `keep-first`) | **Writes:** extract claims and commit them |
| `fact_check` | `source_id` or `domain` (exactly one), `offset` (0), `limit` (20, max 20) | **Writes:** check claims against web search and append Verdicts |

`get_provenance` and `fact_check` are paged: call again with `offset=next_offset`
until `next_offset` is null. Admin commands such as `init` and `reset` are only in
the CLI.

### HTTP API

Applications on this machine can call every tool above without an MCP client:
`POST /api/<tool>`, on the same port, with a JSON object of the tool's parameters.
Defaults and limits are the same, and an empty body means `{}`.

```sh
curl http://127.0.0.1:8420/api/search_entities \
  -H 'Content-Type: application/json' \
  -d '{"term": "interest rates", "top_k": 3}'
```

A `200` response is the JSON object the MCP tool returns. A failure is
`{"error": "<message>"}`:

| Status | Meaning |
| --- | --- |
| `400` | Malformed JSON, not a JSON object, invalid arguments, or a `Content-Type` other than `application/json` |
| `403`, `421` | `Origin` or `Host` is not this machine |
| `404` | Unknown tool, or `get_entity` found no such entity |
| `413` | Body over 4 MiB |
| `500` | A backend or the tool failed |

- A call blocks until it is done and reports no progress. `ingest` and `fact_check`
  can take many minutes, and an ingest may first wait for another, so set a long
  client timeout.
- Disconnecting cancels the call at its next step. An ingest that has not reached
  the commit stage writes nothing to the graph.
- A client that times out cannot tell whether the commit happened. Check with
  `get_provenance` before you retry, and retry with the same `source_id`.

### `ingest` commits immediately

There is no review step and **no undo**: the only way back is `pg reset`, which
deletes the whole graph.

- `content` is the full Markdown or plain text, not a file path. PDFs go through
  `pg ingest`.
- Use one stable `source_id` per document, without `:`. The same text under two
  ids counts as independent support and inflates confidence.
- The novelty filter is always on.
- `PG_REPEAT_MODE` does not apply; only the `repeat_mode` parameter does.
- One server runs one ingest at a time, so a call may wait. A `pg ingest` run in a
  terminal is not part of that queue.
- Cancelling before the commit stage writes nothing to the graph. Rejected-log
  lines and staged verbs written before the cancel remain.
- The returned lists and `committed_*` counts describe the proposed delta, not a
  diff of the graph.

### Access

The server has **no authentication**: whoever can reach it can read the graph, write to it
and spend model credit, and an ingest cannot be undone. By default it binds `127.0.0.1`, so
that is any process on this machine.

`--host` binds another address, such as `0.0.0.0` for every IPv4 address. The server then
prints a warning. Use it only where something else decides who can connect, such as a
container port published on `127.0.0.1`, a Kubernetes NetworkPolicy, or a firewall. Never
expose the port to the internet.

Requests from web pages on other sites are refused at every address. On `127.0.0.1` the
`Host` header must also name this machine.

### Working folder

`.pg/` is relative to the folder the server was started in:

- `.pg/rejected.jsonl`: rejected candidates (`PG_REJECTED_LOG_PATH` overrides it).
- `.pg/relation-registry.yaml`: verbs staged by ingestion.

Starting the server elsewhere uses a different staged-verb registry, so use the
same folder as your `pg ingest` runs.

### Server environment

The server reads variables from its own process environment. It does not load
`.env`, and variables set in the MCP client do not reach it. Restart the server
after changing one.

```sh
set -a; . ./.env; set +a
export OPENROUTER_API_KEY=...   # not in .env.example
pg serve
```

| Variables | Needed for |
| --- | --- |
| `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` | Every tool |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | The search tools and `ingest` |
| `OPENROUTER_API_KEY` | `ingest`, which fails without it |
| `MODEL_GATEWAY_URL`, `LLM_MODEL` / `MODEL_GATEWAY_MODEL`, `MODEL_GATEWAY_API_KEY` | `ingest` and `fact_check` |

`fact_check` also needs internet access (it searches DuckDuckGo). The optional
tuning variables in [Environment](#environment) apply too, except
`PG_REPEAT_MODE`. An invalid `PG_LLM_*`, `PG_REASONING_EFFORT`, `PG_*_MAX_TOKENS`
or `PG_*_BATCH_SIZE` value stops the server at startup with exit code 2.

## Tests

Run the full suite from the repository root:

```sh
PYTHONPATH=src python -m pytest -q
```

Run the demo tests only:

```sh
PYTHONPATH=src python -m pytest tests/test_demo.py -v
```

## Further documentation

- [Neo4j schema](docs/schema/neo4j-schema.md)
- [Extraction contract](docs/extraction-contract.md)
- [Fan-out query contract](docs/fanout-query.md)
