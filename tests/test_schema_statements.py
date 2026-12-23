from __future__ import annotations

import re

from principle_graph.schema import schema_statements


def test_packaged_schema_yields_only_create_statements():
    statements = schema_statements()
    assert statements
    assert all(re.match(r"CREATE\b", statement) for statement in statements), statements
