"""Validation and deterministic chunk-boundary helpers for extraction."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

LABEL_PATTERN = r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$"
_LABEL = re.compile(LABEL_PATTERN)
_REQUIRED = (
    "subject", "subject_type", "relation", "object", "object_type",
    "confidence", "evidence", "source_ref",
)


class ContractError(ValueError):
    """A candidate extraction does not satisfy the tool contract."""


# How every model-facing surface asks for ``as_of``.
AS_OF_DESCRIPTION = (
    "When the measurement held, as an ISO 8601 datetime in UTC, e.g. "
    "2026-09-01T00:00:00Z. Choose the best value the source supports; for a "
    "period (month, quarter, season, year) give its first instant."
)
# How every surface that dates a measurement anchors relative time.
AS_OF_ANCHOR_RULE = (
    "publication_date is when the source was published, not necessarily when its "
    "measurements held. Resolve relative expressions (\"last year\", \"two months "
    "ago\") against publication_date, never against today's date. Take the year of "
    "a bare month from the surrounding narrative; do not simply pair it with the "
    "publication year. When publication_date is unknown, do not assume one."
)
# A full calendar date, optionally with a time and offset. Month-only and
# year-only spellings are excluded here: the model picks the day, not the code.
_ISO_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?")


def parse_as_of(value: Any) -> datetime | None:
    """The UTC instant an ISO 8601 date or datetime names, else ``None``.

    A date alone means midnight, and a time without an offset is read as UTC.
    """
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    if not _ISO_DATETIME.fullmatch(text):
        return None
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def publication_date(value: Any) -> str:
    """``YYYY-MM-DD`` for an ISO 8601 date or datetime, else ``""`` (unknown)."""
    return value.strip()[:10] if parse_as_of(value) else ""


def format_as_of(instant: datetime) -> str:
    """Canonical stored spelling: ``YYYY-MM-DDTHH:MM:SSZ`` (whole seconds)."""
    return instant.replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def normalize_label(value: str) -> str:
    """Snake_case spelling of a label: case, accents, spaces and punctuation folded.

    Returns ``""`` when letters outside ASCII would have to be discarded, so a
    label is never silently reduced to a different word.
    """
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    folded = "".join(char for char in decomposed if not unicodedata.combining(char))
    if any(char.isalnum() and not char.isascii() for char in folded):
        return ""
    return re.sub(r"[^a-z0-9]+", "_", folded).strip("_")


def _label(value: Any, key: str) -> str:
    label = normalize_label(value) if isinstance(value, str) else ""
    if not _LABEL.fullmatch(label):
        raise ContractError(f"{key} must be lowercase snake_case")
    return label


def _scope(candidate: dict[str, Any]) -> str:
    """Scope text; omitted, null or blank all mean unconditional (``""``)."""
    scope = candidate.get("scope_conditions")
    if scope is None:
        return ""
    if not isinstance(scope, str):
        raise ContractError("scope_conditions must be a string (empty when unconditional)")
    return scope if scope.strip() else ""


def validate_triple(candidate: dict[str, Any]) -> dict[str, Any]:
    """Validate a candidate and normalize it in place without changing its claim.

    Only label fields and a blank scope are rewritten, and only once every
    check passes: a rejected candidate is left exactly as the model sent it.
    """
    missing = [key for key in _REQUIRED if key not in candidate]
    if missing:
        raise ContractError(f"missing fields: {', '.join(missing)}")
    for key in ("subject", "object", "evidence", "source_ref"):
        if not isinstance(candidate[key], str) or not candidate[key].strip():
            raise ContractError(f"{key} must be a non-empty string")
    normalized: dict[str, Any] = {"scope_conditions": _scope(candidate)}
    for key in ("subject_type", "relation", "object_type"):
        normalized[key] = _label(candidate[key], key)
    confidence = candidate["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise ContractError("confidence must be a number in [0, 1]")
    # Optional domain tag (PRD #76 slice #78): absent or blank means untagged.
    # Canonicalization against the domain registry happens at the write boundary.
    domain = candidate.get("domain")
    tagged = domain is not None and not (isinstance(domain, str) and not domain.strip())
    if tagged:
        normalized["domain"] = _label(domain, "domain")
    else:
        candidate.pop("domain", None)
    candidate.update(normalized)
    return candidate


_REQUIRED_STATE = (
    "entity", "entity_type", "state_key", "value", "unit", "as_of",
    "confidence", "evidence", "source_ref",
)


def validate_state(candidate: dict[str, Any]) -> dict[str, Any]:
    """Validate a ``propose_state`` candidate and normalize it in place.

    Same provenance discipline as :func:`validate_triple` (issue #98): non-empty
    strings for the claim text, snake_case labels, bounded confidence, and the
    chunk's exact ``source_ref``. ``value`` may be numeric or qualitative
    (``elevated``) — both normalize to a string; ``state_key`` canonicalization
    against the state registry happens at the write boundary, not here.
    ``as_of`` is rewritten to its canonical UTC form.
    """
    missing = [key for key in _REQUIRED_STATE if key not in candidate]
    if missing:
        raise ContractError(f"missing fields: {', '.join(missing)}")
    for key in ("entity", "evidence", "source_ref"):
        if not isinstance(candidate[key], str) or not candidate[key].strip():
            raise ContractError(f"{key} must be a non-empty string")
    normalized: dict[str, Any] = {"scope_conditions": _scope(candidate)}
    for key in ("entity_type", "state_key"):
        normalized[key] = _label(candidate[key], key)
    confidence = candidate["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise ContractError("confidence must be a number in [0, 1]")
    value = candidate["value"]
    if isinstance(value, bool) or not isinstance(value, (int, float, str)) \
            or not str(value).strip():
        raise ContractError("value must be a non-empty string or number")
    normalized["value"] = str(value).strip()
    if not isinstance(candidate["unit"], str):
        raise ContractError("unit must be a string (empty for qualitative values)")
    instant = parse_as_of(candidate["as_of"])
    if instant is None:
        raise ContractError("as_of must be an ISO 8601 datetime")
    normalized["as_of"] = format_as_of(instant)
    candidate.update(normalized)
    return candidate


@dataclass(frozen=True)
class Chunk:
    id: str
    text: str
    section_path: tuple[str, ...]
    pages: tuple[int, ...] = ()
    source_ref: str = ""


def _chunk(text: str, ordinal: int, source_id: str, path: tuple[str, ...], pages: tuple[int, ...] = ()) -> Chunk:
    chunk_id = f"chunk-{ordinal}"
    return Chunk(chunk_id, text, path, pages, f"{source_id}:{chunk_id}")


def chunk_markdown(source: str, source_id: str = "markdown") -> list[Chunk]:
    """Split Markdown at headings, retaining headings and paragraph blocks."""
    lines = source.splitlines()
    chunks: list[Chunk] = []
    current: list[str] = []
    path: list[str] = []
    ordinal = 0

    def emit() -> None:
        nonlocal ordinal
        text = "\n".join(current).strip()
        if text:
            ordinal += 1
            chunks.append(_chunk(text, ordinal, source_id, tuple(path)))

    for line in lines:
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match and current:
            emit()
            current = []
        if match:
            level, heading = len(match.group(1)), match.group(2)
            path = path[: level - 1] + [heading]
        current.append(line)
    emit()
    return chunks


_CONTINUATION_WORDS = frozenset(
    "a an and as at by for from in of on or than that the to with".split()
)


def _looks_like_page_continuation(text: str, next_paragraph: str) -> bool:
    """Return whether a page's final paragraph probably continues on the next page.

    PDF extraction does not preserve the layout signal distinguishing a paragraph
    break from a page break.  Be conservative: punctuation, a hyphen, or a
    sentence ending in a conjunction/preposition is useful evidence of a wrapped
    sentence; an arbitrary unterminated phrase is not.
    """
    if not text or not next_paragraph or re.match(r"^(chapter\s+\d+|\d+(?:\.\d+)*\s+\S.+)$", next_paragraph, re.I):
        return False
    if text.endswith((",", ";", ":", "-", "—")):
        return True
    if re.search(r"\b(?:" + "|".join(_CONTINUATION_WORDS) + r")$", text, re.I):
        return True
    return False


def chunk_pdf_pages(pages: list[str], source_id: str = "pdf") -> list[Chunk]:
    """Chunk extracted PDF pages, joining likely paragraphs crossing page breaks."""
    chunks: list[Chunk] = []
    ordinal = 0
    for page_number, page in enumerate(pages, 1):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", page.strip()) if p.strip()]
        for paragraph in paragraphs:
            if (chunks and chunks[-1].pages[-1] == page_number - 1
                    and _looks_like_page_continuation(chunks[-1].text, paragraph)):
                previous = chunks[-1]
                chunks[-1] = Chunk(previous.id, previous.text + "\n" + paragraph, previous.section_path, previous.pages + (page_number,), previous.source_ref)
                continue
            ordinal += 1
            chunks.append(_chunk(paragraph, ordinal, source_id, (), (page_number,)))
    return chunks


def chunk_pdf(source: str, source_id: str = "pdf") -> list[Chunk]:
    """Extract and chunk a PDF file using pypdfium2."""
    try:
        import pypdfium2
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise RuntimeError("PDF chunking requires pypdfium2") from exc
    document = pypdfium2.PdfDocument(source)
    try:
        return chunk_pdf_pages([_page_text(page) for page in document], source_id)
    finally:
        document.close()


def _page_text(page) -> str:
    text = page.get_textpage().get_text_bounded()
    # PDFium ends lines with CRLF and marks a line-end hyphen with U+0002.
    return text.replace("\r\n", "\n").replace("\x02", "-\n")
