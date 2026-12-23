#!/usr/bin/env python3
"""Read-only multi-hop helper over `pg entity show`.

pgwalk.py links <elementId> [--depth 5]        linked entities by level
pgwalk.py facts <elementId> [<elementId> ...]  events and states per entity
"""
import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor


def show(element_id, *flags):
    command = ["pg", "entity", "show", element_id, *flags, "--format", "json"]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(done.stderr.strip() or done.stdout.strip())
    return json.loads(done.stdout)["results"]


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
    walk = commands.add_parser("links")
    walk.add_argument("element_id")
    walk.add_argument("--depth", type=int, default=5)
    commands.add_parser("facts").add_argument("element_ids", nargs="+")
    args = parser.parse_args()
    with ThreadPoolExecutor(4) as pool:
        if args.command == "links":
            links(args.element_id, args.depth, pool)
        else:
            facts(args.element_ids, pool)


if __name__ == "__main__":
    main()
