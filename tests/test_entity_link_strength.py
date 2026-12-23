"""Entity links carry ``confidence`` and ``scope_conditions``."""
from __future__ import annotations

import io
import json
import re
from contextlib import redirect_stdout

import pytest

from principle_graph.cli import main
from principle_graph.queries import GraphQueries

ELEMENT_ID = "4:x:1"
NEIGHBOR = {"relation": "CAUSES", "direction": "outgoing", "element_id": "4:x:2",
            "name": "Inflation", "type": "topic"}
_COALESCE = re.compile(r"coalesce\(r\.(\w+), ([\d.]+|'[^']*')\) AS (\w+)")


class _Session:
    """One link; applies the link query's ``coalesce`` defaults to its properties."""

    def __init__(self, link_properties):
        self._link_properties = link_properties

    def run(self, cypher, **_params):
        if "startNode(r) = e" not in cypher:
            return iter([{"element_id": ELEMENT_ID}])
        row = dict(NEIGHBOR)
        for prop, default, column in _COALESCE.findall(cypher):
            fallback = default[1:-1] if default.startswith("'") else float(default)
            row[column] = self._link_properties.get(prop, fallback)
        return iter([row])

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None


class _Driver:
    def __init__(self, link_properties):
        self._link_properties = link_properties

    def session(self, database=None):
        return _Session(self._link_properties)

    def close(self):
        return None


def _links(link_properties):
    queries = GraphQueries(_Driver(link_properties), "neo4j", None, seed_similarity=0.6)
    return queries.entity_view(ELEMENT_ID, "entities")


def _show(monkeypatch, link_properties, *flags):
    monkeypatch.setattr("principle_graph.cli._driver",
                        lambda _s: _Driver(link_properties))
    out = io.StringIO()
    with redirect_stdout(out):
        assert main(["entity", "show", ELEMENT_ID, *flags]) == 0
    return out.getvalue()


@pytest.mark.parametrize("properties, confidence, scope", [
    ({"confidence": 0.82, "scope_conditions": "when armed"}, 0.82, "when armed"),
    ({}, 0.0, ""),
])
def test_link_row_carries_confidence_and_scope(properties, confidence, scope):
    [row] = _links(properties)

    assert list(row.items()) == [*NEIGHBOR.items(), ("confidence", confidence),
                                 ("scope_conditions", scope)]


def test_json_output_includes_both_fields(monkeypatch):
    out = _show(monkeypatch, {"confidence": 0.82, "scope_conditions": "when armed"},
                "--format", "json")

    [result] = json.loads(out)["results"]
    assert (result["confidence"], result["scope_conditions"]) == (0.82, "when armed")


def test_markdown_output_omits_both_fields(monkeypatch):
    out = _show(monkeypatch, {"confidence": 0.82, "scope_conditions": "when armed"})

    assert out == (f"Entity {ELEMENT_ID} — entities\n"
                   "- outgoing CAUSES  4:x:2  Inflation (topic)\n")
