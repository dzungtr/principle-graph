---
name: pg-answer
description: Answer a question from the Principle Graph with the pg CLI by searching events, walking linked entities (5 levels by default), and reading each entity's events and states. Use when the user wants a question answered from the graph, or runs /pg-answer.
argument-hint: "<question> [--top-k N] [--depth N]"
---

# pg-answer

Answer the question in the arguments from the graph. Read commands only: never
run `ingest`, `reset`, `init` or any backfill or normalize command.

Run from the repo root, loading the environment in each shell:

```sh
set -a; . ./.env; set +a
pg check
```

Neo4j and Ollama must be reachable.

## Variables

Take these from the arguments when given; otherwise use the default. The rest
of the arguments is the question.

| Variable | Argument | Default | Effect |
|---|---|---|---|
| `TOP_K` | `--top-k` | `10` | hits returned by each search |
| `DEPTH` | `--depth` | `5` | levels of linked entities to walk |

Each shell is new, so put the values into the commands below, and state the
values used in the answer.

## Steps

1. **List relevant events.** Search with several terms drawn from the question.
   Each hit names the subject and object entity with their elementIds.

   ```sh
   pg query event "<term>" --top-k <TOP_K>
   ```

2. **Find linked entities, up to `DEPTH` levels.** Start from the entities in the
   relevant hits.

   ```sh
   python3 .claude/skills/pg-answer/pgwalk.py links <elementId> --depth <DEPTH>
   ```

   The starting entity appears in the output as its elementId.

3. **Read events and states** for every entity that bears on the question. Pass
   several ids at once, and say how many entities you skipped.

   ```sh
   python3 .claude/skills/pg-answer/pgwalk.py facts <elementId> <elementId>
   ```

4. **Construct the answer** from what you read.

## Rules

- If step 1 finds nothing relevant, say so and do not walk unrelated entities.
  `pg query entity "<term>" --top-k <TOP_K>` can confirm that an entity is absent.
- A search score does not prove relevance. Judge the evidence quotes.
- Tag each claim `[graph]` or `[own]`. Never present model knowledge as graph
  content.
- `pg query event` does not search state rows. Dates and figures such as
  deadlines often appear only in step 3.
- Report coverage (full, partial or none) and what was missing.
