"""Ensure tests import this checkout's ``src`` tree, not an editable install.

Worktree-based runs (and fresh clones without ``pip install -e .``) must test
the code in *this* repository checkout; a globally installed editable copy of
the package must never shadow it.
"""
from pathlib import Path
import sys

_SRC = Path(__file__).resolve().parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import pytest


class _BlockedDriver:
    """Stand-in returned when a test reaches the real Neo4j driver factory."""

    def __init__(self, uri: str) -> None:
        self.uri = uri

    def _refuse(self, *_args, **_kwargs):
        raise ConnectionError(
            f"test guard: real Neo4j access to {self.uri} is blocked; inject a fake driver")

    verify_connectivity = session = execute_query = _refuse

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_live_neo4j(monkeypatch):
    """No test may open a real Neo4j connection (the default URI is a live graph)."""
    import neo4j

    monkeypatch.setattr(neo4j.GraphDatabase, "driver",
                        staticmethod(lambda uri, *a, **k: _BlockedDriver(uri)))
