from __future__ import annotations

import re
from pathlib import Path

from principle_graph.cli import schema_statements

DDL = (Path(__file__).parents[1] / "src/principle_graph/data/neo4j-schema.cypher").read_text()


def test_semicolon_inside_comment_does_not_split_a_statement():
    text = "// note; with semicolon\nCREATE INDEX a IF NOT EXISTS FOR (n:N) ON (n.x);\n// tail; more\n"
    assert schema_statements(text) == ["CREATE INDEX a IF NOT EXISTS FOR (n:N) ON (n.x)"]


def test_shipped_schema_yields_only_create_statements():
    statements = schema_statements(DDL)
    assert statements
    assert all(re.match(r"CREATE\b", statement) for statement in statements), statements
