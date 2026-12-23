"""Stable offset paging over ledger rows. Pure."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def page(rows: Iterable[Any], offset: int, limit: int) -> dict:
    """``{results, total, next_offset}`` for one page; ``next_offset`` is None on the last.

    Rows are ordered by ledger identity first: the graph orders them by
    ``created_at`` alone, which leaves ties in no fixed order between calls.
    """
    if offset < 0 or limit < 1:
        raise ValueError("offset must be >= 0 and limit >= 1")
    ordered = sorted(rows, key=lambda row: (row.identity, repr(row)))
    end = offset + limit
    return {"results": ordered[offset:end], "total": len(ordered),
            "next_offset": end if end < len(ordered) else None}
