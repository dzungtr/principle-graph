"""Stable paging over ledger rows."""
from __future__ import annotations

import random

import pytest

from principle_graph.ledger import LedgerRow
from principle_graph.paging import page


def _rows(count):
    return [LedgerRow(f"s{n:03d}", "CAUSES", "o", "src:1", 0.5, f"ev{n}") for n in range(count)]


def _walk(rows, limit):
    offset, seen = 0, []
    while offset is not None:
        result = page(rows, offset, limit)
        assert result["total"] == len(rows)
        seen.extend(result["results"])
        offset = result["next_offset"]
    return seen


def test_paging_returns_every_row_exactly_once_whatever_the_input_order():
    rows = _rows(120)
    shuffled = random.Random(1).sample(rows, len(rows))

    assert _walk(rows, 50) == rows
    assert _walk(shuffled, 50) == rows


def test_next_offset_is_null_on_the_last_page():
    assert page(_rows(3), 0, 2)["next_offset"] == 2
    assert page(_rows(4), 2, 2)["next_offset"] is None
    assert page([], 0, 2) == {"results": [], "total": 0, "next_offset": None}


@pytest.mark.parametrize(("offset", "limit"), [(-1, 1), (0, 0)])
def test_invalid_bounds_are_refused(offset, limit):
    with pytest.raises(ValueError):
        page(_rows(1), offset, limit)
