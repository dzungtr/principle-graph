---
name: pg-research
description: Research a topic starting from the second brain (Principle Graph) - take research directions from the graph, investigate them, and write one narrative report. Use when the user asks to research, investigate, forecast or write up a topic the graph may cover - world events, politics, economy, policy, deals, defence, trade. For a quick question, use pg-query. Also runs on /pg-research.
argument-hint: "<topic> [--top-k N] [--depth N]"
---

# pg-research

The graph sets the direction, research fills it out, and the result is one story.

Read only on the graph: never run `pg ingest`, `pg reset`, `pg init` or any
backfill command.

## Step 1: gather from the graph

Follow steps 1 to 5 of [pg-query](../pg-query/SKILL.md), installed beside this
skill, with the same `--top-k` and `--depth` arguments, using its Settings
section if `pg` fails. Do not write its step 6 answer.

## Step 2: set the directions

Turn the result into research directions. Each one comes from a graph lead (a
quote, state or entity) or from a gap the topic needs filled. Add what your own
knowledge suggests looking for. Show the user the directions, then carry on
without waiting.

## Step 3: research

Give the research to a background agent, with the directions, the graph claims
and their `source_ref`, and these rules. The agent follows each direction to
primary sources (official publications, data, specs, first-party APIs).

## Step 4: write

Write one narrative with a thesis, saved to
`docs/research/YYYY-MM-DD-<topic>.md` under the current working directory, and
tell the user the full path.

- Weave graph material, research and judgement into continuous prose. Do not
  split or label them as fact and judgement, or as confirmed and unconfirmed.
- Work scenarios and signposts into the story.
- Keep citations light, as links or numbered notes: a URL for research, the
  `source_ref` for a graph claim.
- Paraphrase the graph's sources rather than quoting them at length.

## Rules

- Trust the graph. Only trusted sources are ingested, so state what it holds as
  fact, and follow it where another source differs. Tell the user about such
  conflicts in your reply, not in the report.
- Dates come from the extraction model and can be wrong. Check them against the
  quote.
- Do not invent facts.
