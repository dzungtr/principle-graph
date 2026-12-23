---
name: pg-query
description: Consult the second brain (Principle Graph, via the pg CLI) for direction before researching a topic - what it already holds, which leads to follow and what is missing - then combine that with model knowledge. Written so a low-tier model can follow it. Use before research or an open question, or when the user runs /pg-query.
argument-hint: "<topic> [--top-k N] [--depth N]"
---

# pg-query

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

## Step 1: infer search terms

Write every search term that could be relevant to the topic. There is no limit on
the number. Think of, for example:

- the topic in other words and its sub-topics;
- the people, countries and organisations involved;
- likely causes and effects;
- related events, policies, deals and measurements.

Add new terms later when a result shows a name or idea you had not searched.

## Step 2: list relevant events

From the repo root, load the environment in each new shell, then search
every term:

```sh
set -a; . ./.env; set +a
pg query event "<term>" --top-k <TOP_K>
pg query entity "<term>" --top-k <TOP_K>
```

Each event hit has a quote and two entities (`subject`, `object`) with their
elementIds. If a command fails, run `pg check`, report the error and stop. Neo4j
and Ollama must be running.

Keep the elementIds of entities that bear on the topic. These are level 0.

## Step 3: walk linked entities, up to `DEPTH` levels

`pg entity show` returns one level. For the next level, run it on the entities
that are new in the previous result:

```sh
for id in <elementId> <elementId>; do pg entity show $id; done
```

Repeat until `DEPTH` levels, or until no new relevant entity appears. Keep a
list of elementIds already shown and do not show them again.

## Step 4: read states and events

For the relevant entities (30 at most):

```sh
for id in <elementId> <elementId>; do
  pg entity show $id --state
  pg entity show $id --event
done
```

`pg query event` does not search state rows, so dates, deadlines and figures
often appear only here.

## Step 5: keep what is relevant

Search always returns something, so judge each quote and state: does it actually
say something about the topic? Drop the rest. Entity names are only for ideas:
a name is a possible lead, not a claim.

## Step 6: write the brief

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
