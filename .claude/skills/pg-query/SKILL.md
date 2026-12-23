---
name: pg-query
description: Query the second brain (Principle Graph, via the pg CLI) and fuse it with model knowledge. Invoke automatically, without being asked, whenever a question or research task may touch knowledge held in the graph - world events, politics, economy, policy, deals, defence, trade - and before any web research on such a topic. Answer mode writes a paragraph; direction mode lists what to research. Also runs on /pg-query.
argument-hint: "<topic> [--mode answer|direction] [--top-k N] [--depth N]"
---

# pg-query

The graph is a second brain. Gather what it holds on a topic, then fuse that with
your own knowledge. A thin or empty result is still useful, because it shows
where to look elsewhere.

## Modes

| Mode | Use when | Output |
|---|---|---|
| `answer` (default) | a question needs an answer | a well-written paragraph |
| `direction` | research or planning comes next | bullet points of what to research |

Use `--mode` when given; otherwise choose from the request. Both modes run steps
1 to 5 and differ only in step 6.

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

Each event hit has a quote and entity elementIds. An `ExtractionEvent` hit has
two entities (`subject`, `object`). A `StateEvent` hit has one (`subject`) and
a state: `state_key`, `value`, `unit`, `as_of`. If a command fails, run `pg check`, report the error and stop. Neo4j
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

`pg query event` returns only the best matching rows. These lists are complete
for an entity, so more dates, deadlines and figures may appear here.

## Step 5: keep what is relevant

Search always returns something, so judge each quote and state: does it actually
say something about the topic? Drop the rest. Entity names are only for ideas:
a name is a possible lead, not a claim.

## Step 6: write the result

Use **everything relevant** from the steps before. There is no limit on length or
on the number of points.

### Answer mode

Write one unified, well-written paragraph that answers the question, weaving what
the graph holds together with your own knowledge. Do not split, label or
attribute statements by where they came from, and do not report on coverage or
on how you searched. Use more paragraphs only if the material needs them. Where
facts conflict, use the better supported one and word it as uncertain.

### Direction mode

Write bullet points of directions for research. Base each on a graph lead (a
quote, state or entity) or on a gap, say which, and add what your own knowledge
suggests looking for.

## Rules

- In direction mode, never present your own knowledge as graph content. It is
  unverified and may be out of date.
- Dates come from the extraction model and can be wrong. Check them against the
  quote.
- Do not research further unless asked.
