---
name: pg-direction
description: Consult the second brain (Principle Graph, via the pg CLI) for direction before researching a topic - what it already holds, which leads to follow and what is missing - then combine that with model knowledge. Written so a low-tier model can follow it. Use before research or an open question, or when the user runs /pg-direction.
argument-hint: "<topic> [--top-k N] [--depth N]"
---

# pg-direction

The graph is a second brain: it gives **direction**, not the final answer. Use it
to decide what to research, then add your own knowledge. A thin or empty result
is still useful, because it shows where to look elsewhere.

Read only: never run `pg ingest`, `pg reset`, `pg init` or any backfill command.

## Variables

| Variable | Argument | Default | Effect |
|---|---|---|---|
| `TOP_K` | `--top-k` | `10` | hits per search |
| `DEPTH` | `--depth` | `5` | levels of linked entities to walk |

The rest of the arguments is the topic.

## Step 1: pick 3 search terms

Write 3 short phrases:

1. the topic in your own words;
2. the person, country or organisation the topic is mostly about;
3. one likely cause or effect of the topic.

## Step 2: gather from the graph

Run once, from the repo root:

```sh
set -a; . ./.env; set +a
python3 .claude/skills/pg-direction/pgwalk.py gather "<term 1>" "<term 2>" "<term 3>" --top-k <TOP_K> --depth <DEPTH>
```

If it fails, run `pg check`, report the error and stop. Neo4j and Ollama must be
running.

## Step 3: keep what is relevant

Search always returns something, so judge each quote and state: does it actually
say something about the topic? Drop the rest. The entity list is only for ideas:
a name there is a possible lead, not a claim.

## Step 4: write the brief

Use exactly these headings.

1. **Coverage:** full, partial or none.
2. **What the second brain holds:** up to 8 points, each tagged `[graph]` with
   its source.
3. **Directions to research:** 3 to 5 questions. Base each on a graph lead (a
   quote, state or entity) or on a gap, and say which.
4. **From my own knowledge:** what you can add, each tagged `[own]`, unverified
   and possibly out of date.
5. **Where they differ:** conflicts between the two, or "none seen".

## Rules

- Never present your own knowledge as graph content.
- Dates come from the extraction model and can be wrong. Check them against the
  quote.
- Do not research further unless asked. The brief is the result.
