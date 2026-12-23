"""Sequential, tool-call based extraction from source chunks."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, Sequence

from .extraction_contract import (
    AS_OF_ANCHOR_RULE,
    AS_OF_DESCRIPTION,
    LABEL_PATTERN,
    Chunk,
    ContractError,
    publication_date,
    validate_state,
    validate_triple,
)

_LABEL_SCHEMA: dict[str, str] = {"type": "string", "pattern": LABEL_PATTERN}

PROPOSE_TRIPLE_TOOL: dict[str, Any] = {
    "name": "propose_triple",
    "description": "Propose one relationship explicitly asserted or reasonably implied by the supplied chunk.",
    "input_schema": {
        "type": "object",
        "properties": {
            "subject": {"type": "string"},
            "subject_type": _LABEL_SCHEMA,
            "relation": _LABEL_SCHEMA,
            "object": {"type": "string"},
            "object_type": _LABEL_SCHEMA,
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "evidence": {"type": "string"},
            "scope_conditions": {"type": "string"},
            "domain": _LABEL_SCHEMA,
            "source_ref": {"type": "string"},
        },
        "required": [
            "subject", "subject_type", "relation", "object", "object_type",
            "confidence", "evidence", "scope_conditions", "source_ref",
        ],
        "additionalProperties": False,
    },
}

PROPOSE_STATE_TOOL: dict[str, Any] = {
    "name": "propose_state",
    "description": "Propose one numeric or qualitative measurement of an entity that is explicitly asserted or reasonably implied by the supplied chunk.",
    "input_schema": {
        "type": "object",
        "properties": {
            "entity": {"type": "string"},
            "entity_type": _LABEL_SCHEMA,
            "state_key": _LABEL_SCHEMA,
            "value": {"type": ["string", "number"]},
            "unit": {"type": "string"},
            "as_of": {"type": "string", "format": "date-time", "description": AS_OF_DESCRIPTION},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "evidence": {"type": "string"},
            "scope_conditions": {"type": "string"},
            "source_ref": {"type": "string"},
        },
        "required": [
            "entity", "entity_type", "state_key", "value", "unit", "as_of",
            "confidence", "evidence", "scope_conditions", "source_ref",
        ],
        "additionalProperties": False,
    },
}

PUBLICATION_DATE_TOOL: dict[str, Any] = {
    "name": "report_publication_date",
    "description": "Report when the supplied document was published.",
    "input_schema": {
        "type": "object",
        "properties": {"published": {
            "type": "string",
            "description": "YYYY-MM-DD, or an empty string when the document does not say.",
        }},
        "required": ["published"],
        "additionalProperties": False,
    },
}

PUBLICATION_DATE_PROMPT = """Report when this document was published, from what it
states about itself: masthead, issue line, dateline, byline or file name. For a
month, season or year, give its first day. Events the text mentions are not its
publication date, and neither is today's date. If the document does not say,
report an empty string."""

# The masthead or dateline sits at the start of a document.
_DATE_EXCERPT_CHARS = 4000

SYSTEM_PROMPT = """You extract relationship candidates and entity measurements from exactly one supplied source chunk.
Extract only relationships explicitly asserted or reasonably implied by that chunk.
Do not use general or outside knowledge. If a field cannot be grounded in the chunk,
omit the candidate. Preserve qualifiers in scope_conditions; for an unconditional
claim set scope_conditions to an empty string. Return zero or more
propose_triple or propose_state tool calls and no prose claims outside tool calls.
The label fields subject_type, relation, object_type, entity_type, state_key and
domain are lowercase snake_case: letters and digits joined by single underscores,
starting with a letter ("political_party", "member_of"; never "political party" or
"policy/budget"). Entity names, values and evidence keep their normal spelling.
Shape every entity as follows:
- Atomicity: subject and object each name exactly one thing (a person, organization,
country, place, event, policy, agreement, product, technology, market, or concept).
Never use a clause, sentence, list, or possessive description as an entity; move such
content into the relation, scope_conditions, or evidence instead.
- Canonical naming: use the canonical form — name people by their full name ("Friedrich Merz", never "Merz"
or "Germany's chancellor") and organizations by one standard short name ("Bank of
Japan", never "BOJ" and "Bank of Japan" in the same run).
- Decomposition: a proposition about several actors becomes one separate propose_triple per
actor, all sharing the same evidence sentence from the chunk. Never collapse a multi-actor
claim into a compound entity such as "France and Canada".
- Event-nodes are second-class: if a subject-verb-object sentence carries the whole
claim, emit it as the edge itself. Create an event entity only for events discussed
as things ("EU-Canada summit", "November 10 truce expiry").
- Names stay bare: move parenthetical qualifiers ("the ECB (European Central Bank)",
"rates (2024)") into scope_conditions or evidence and keep the name itself clean.
Use propose_state for numeric or qualitative measurements of an entity (approval
ratings, rates, volumes, levels such as "elevated"): quantities and measurements
route to propose_state, the entity carries the state, and the measurement never
becomes its own node or endpoint. Use the chunk's source_ref verbatim.
A state's as_of is an ISO 8601 datetime in UTC (2026-09-01T00:00:00Z), never prose such
as "May" or "Autumn 2026". Judge the best value from the chunk, its section_path,
source_ref and publication_date, and use the first instant of a period; if they give no
basis for even a year, omit the measurement.
""" + AS_OF_ANCHOR_RULE + """
Example: a report published 2031-03-10 says "The ferry line was sold last year. Fares
rose in June and two routes closed in August." The narrative is about 2030, so the fare
rise is 2030-06-01 and the closures are 2030-08-01, not 2031.
There is no cap on how many candidates you may propose for a chunk; propose every
grounded candidate. Confidence is for this extraction event only; ambiguity lowers it.
Include domain only when the chunk itself grounds the claim in a topic area —
never guess; omit the field to leave the row untagged."""


class MessagesClient(Protocol):
    def create(self, **kwargs: Any) -> Any: ...


@dataclass
class ExtractionRun:
    """Disposable scratch state produced by one sequential extraction run."""

    candidates: list[dict[str, Any]] = field(default_factory=list)
    # Validated ``propose_state`` candidates (issue #98): same provenance
    # discipline as triples; stored separately so the triple pipeline is untouched.
    state_candidates: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    completed_chunks: list[str] = field(default_factory=list)


def read_publication_date(chunks: Sequence[Chunk], client: MessagesClient, *,
                          model: str, source_id: str) -> str:
    """The date the document says it was published (``YYYY-MM-DD``), or ``""``."""
    excerpt = "\n\n".join(chunk.text for chunk in chunks)[:_DATE_EXCERPT_CHARS]
    response = client.create(
        model=model,
        system=PUBLICATION_DATE_PROMPT,
        max_tokens=4096,
        tools=[PUBLICATION_DATE_TOOL],
        tool_choice={"type": "tool", "name": PUBLICATION_DATE_TOOL["name"]},
        messages=[{"role": "user",
                   "content": f"file name: {source_id}\n\ndocument opening:\n{excerpt}"}],
    )
    for block in SequentialExtractor._tool_blocks(response):
        value = getattr(block, "input", None)
        if getattr(block, "name", None) == PUBLICATION_DATE_TOOL["name"] and isinstance(value, dict):
            return publication_date(value.get("published"))
    return ""


class SequentialExtractor:
    """Process chunks in order, retaining only structurally valid tool calls."""

    def __init__(self, client: MessagesClient, *, model: str = "claude-sonnet-4-20250514", system: str = SYSTEM_PROMPT,
                 max_tokens: int = 16384) -> None:
        self.client = client
        self.max_tokens = max_tokens
        self.model = model
        self.system = system

    def run(self, chunks: Sequence[Chunk], *, verb_menu: Sequence[str] = (),
            entity_roster: Sequence[str] = (), published: str = "",
            on_chunk: Callable[[int, int], None] | None = None) -> ExtractionRun:
        """``on_chunk(done, total)`` fires before each chunk; its errors propagate."""
        # Issue #102: the two-pass scan's verb menu + entity roster ride every
        # chunk prompt; empty menus render the pre-scan prompt unchanged.
        scratch = ExtractionRun()
        for done, chunk in enumerate(chunks):
            if on_chunk is not None:
                on_chunk(done, len(chunks))
            response = self.client.create(
                model=self.model,
                system=self.system,
                max_tokens=self.max_tokens,
                tools=[PROPOSE_TRIPLE_TOOL, PROPOSE_STATE_TOOL],
                tool_choice={"type": "auto"},
                messages=[{"role": "user", "content": self._chunk_prompt(
                    chunk, verb_menu=verb_menu, entity_roster=entity_roster,
                    published=published)}],
            )
            for block in self._tool_blocks(response):
                name = getattr(block, "name", None)
                if name == "propose_triple":
                    validate, accepted = validate_triple, scratch.candidates
                elif name == "propose_state":
                    validate, accepted = validate_state, scratch.state_candidates
                else:
                    continue
                candidate: dict[str, Any] = {}
                try:
                    candidate = self._input(block)
                    validate(candidate)
                    if candidate["source_ref"] != chunk.source_ref:
                        raise ContractError("source_ref must match the supplied chunk")
                except (ContractError, TypeError, ValueError) as error:
                    scratch.rejected.append({
                        "chunk_id": chunk.id, "source_ref": chunk.source_ref,
                        "tool": name, "candidate": candidate, "reason": str(error)})
                else:
                    accepted.append(candidate)
            scratch.completed_chunks.append(chunk.id)
        return scratch

    @staticmethod
    def _chunk_prompt(chunk: Chunk, *, verb_menu: Sequence[str] = (),
                      entity_roster: Sequence[str] = (), published: str = "") -> str:
        metadata = f"source_ref: {chunk.source_ref}\nchunk_id: {chunk.id}"
        if chunk.section_path:
            metadata += f"\nsection_path: {' / '.join(chunk.section_path)}"
        if chunk.pages:
            metadata += f"\npages: {', '.join(map(str, chunk.pages))}"
        metadata += f"\npublication_date: {published or 'unknown'}"
        # Issue #102 injection point (PRD #95 Handoffs): after the metadata
        # block, before `chunk text:`.
        sections = ""
        if verb_menu:
            sections += f"\nverb menu: {', '.join(verb_menu)}"
        if entity_roster:
            sections += f"\nentity roster: {'; '.join(entity_roster)}"
        return f"Extract from this chunk.\n\n{metadata}{sections}\n\nchunk text:\n{chunk.text}"

    @staticmethod
    def _tool_blocks(response: Any) -> list[Any]:
        return [block for block in getattr(response, "content", ()) if getattr(block, "type", None) == "tool_use"]

    @staticmethod
    def _input(block: Any) -> dict[str, Any]:
        value = getattr(block, "input", None)
        if not isinstance(value, dict):
            raise ContractError("tool input must be an object")
        return value


def extract_chunks(chunks: Sequence[Chunk], client: MessagesClient, **kwargs: Any) -> ExtractionRun:
    """Convenience wrapper for a single sequential extraction session."""
    menu = kwargs.pop("verb_menu", ())
    roster = kwargs.pop("entity_roster", ())
    published = kwargs.pop("published", "")
    return SequentialExtractor(client, **kwargs).run(
        chunks, verb_menu=menu, entity_roster=roster, published=published)
