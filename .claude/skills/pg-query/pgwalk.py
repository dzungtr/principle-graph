#!/usr/bin/env python3
"""Read-only multi-hop helper over the `pg` read commands.

pgwalk.py gather <term> [<term> ...] [--top-k 10] [--depth 5] [--max-entities 30]
                                               search, walk and read in one go
pgwalk.py links <elementId> [--depth 5]        linked entities by level
pgwalk.py facts <elementId> [<elementId> ...]  events and states per entity
"""
import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor


def pg(*args):
    command = ["pg", *args, "--format", "json"]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(done.stderr.strip() or done.stdout.strip())
    return json.loads(done.stdout)["results"]


def show(element_id, *flags):
    return pg("entity", "show", element_id, *flags)


def gather(terms, top_k, depth, max_entities, pool):
    """Print quotes, states and entity names reachable from the search terms."""
    quotes, seeds = {}, {}
    for term in terms:
        for hit in pg("query", "event", term, "--top-k", str(top_k)):
            quotes.setdefault(hit["evidence"], hit["source_ref"])
            for end in (hit["subject"], hit["object"]):
                seeds.setdefault(end["element_id"], end["name"])
        for hit in pg("query", "entity", term, "--top-k", str(top_k)):
            seeds.setdefault(hit["element_id"], hit["name"])
    reached = {element_id: (name, 0) for element_id, name in seeds.items()}
    frontier = list(reached)
    for level in range(1, depth + 1):
        nxt = []
        for rows in pool.map(show, frontier):
            for row in rows:
                if row["element_id"] not in reached:
                    reached[row["element_id"]] = (row["name"], level)
                    nxt.append(row["element_id"])
        if not nxt:
            break
        frontier = nxt
    # Insertion order is search hits first, then nearest levels.
    read = list(reached)[:max_entities]
    states = []
    for element_id, rows in zip(read, pool.map(lambda i: show(i, "--state"), read)):
        for row in rows:
            states.append(f"{reached[element_id][0]} | {row['state_key']} = {row['value']} "
                          f"{row.get('unit') or ''} | as_of {row['as_of'][:10]}")
    for rows in pool.map(lambda i: show(i, "--event"), read):
        for row in rows:
            quotes.setdefault(row["evidence"], row["source_ref"])
    print(f"## settings\ntop_k={top_k} depth={depth} max_entities={max_entities}")
    print(f"## quotes ({len(quotes)})")
    for text, ref in quotes.items():
        print(f"- {text} [{ref}]")
    print(f"## states ({len(states)})")
    for line in states:
        print(f"- {line}")
    print(f"## entities (read {len(read)} of {len(reached)}; number = hops from a search hit)")
    print(", ".join(f"{name} {level}" for name, level in reached.values()))


def links(root, depth, pool):
    seen, frontier = {root}, [(root, root)]
    for level in range(1, depth + 1):
        found = {}
        print(f"## level {level}")
        for (_, name), rows in zip(frontier, pool.map(lambda node: show(node[0]), frontier)):
            for row in rows:
                if row["element_id"] in seen:
                    continue
                ends = (name, row["name"]) if row["direction"] == "outgoing" else (row["name"], name)
                entry = found.setdefault(row["element_id"], (row["name"], row["type"], []))
                entry[2].append(f"{ends[0]} -{row['relation']}-> {ends[1]}")
        if not found:
            print("(no new entities)")
            break
        for element_id, (name, kind, via) in found.items():
            print(f"{element_id}  {name} ({kind})  via: {'; '.join(via)}")
        seen.update(found)
        frontier = [(element_id, entry[0]) for element_id, entry in found.items()]
    print(f"total linked entities: {len(seen) - 1}")


def facts(element_ids, pool):
    events = pool.map(lambda element_id: show(element_id, "--event"), element_ids)
    states = pool.map(lambda element_id: show(element_id, "--state"), element_ids)
    for element_id, event_rows, state_rows in zip(element_ids, events, states):
        print(f"# {element_id}")
        for label, rows in (("events", event_rows), ("states", state_rows)):
            print(f"{label}: {len(rows)}")
            for row in rows:
                kept = {k: v for k, v in row.items() if k != "element_id" and v not in ("", None)}
                print("-", json.dumps(kept, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("gather")
    collect.add_argument("terms", nargs="+")
    collect.add_argument("--top-k", type=int, default=10)
    collect.add_argument("--depth", type=int, default=5)
    collect.add_argument("--max-entities", type=int, default=30)
    walk = commands.add_parser("links")
    walk.add_argument("element_id")
    walk.add_argument("--depth", type=int, default=5)
    commands.add_parser("facts").add_argument("element_ids", nargs="+")
    args = parser.parse_args()
    with ThreadPoolExecutor(4) as pool:
        if args.command == "gather":
            gather(args.terms, args.top_k, args.depth, args.max_entities, pool)
        elif args.command == "links":
            links(args.element_id, args.depth, pool)
        else:
            facts(args.element_ids, pool)


if __name__ == "__main__":
    main()
