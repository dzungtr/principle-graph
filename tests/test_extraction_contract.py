import pytest

from principle_graph.extraction_contract import (
    ContractError,
    chunk_markdown,
    chunk_pdf_pages,
    validate_state,
    validate_triple,
)


VALID = {
    "subject": "rates",
    "subject_type": "policy_action",
    "relation": "reduces",
    "object": "borrowing",
    "object_type": "economic_behavior",
    "confidence": 0.5,
    "evidence": "The text links higher rates to less borrowing.",
    "scope_conditions": "short run",
    "source_ref": "book:chapter-1/page-2",
}


def test_validates_contract_and_allows_new_normalized_labels():
    assert validate_triple({**VALID, "relation": "influences_demand"}) == {**VALID, "relation": "influences_demand"}


@pytest.mark.parametrize("field,raw,expected", [
    ("subject_type", "political party", "political_party"),
    ("object_type", "currency initiative", "currency_initiative"),
    ("subject_type", "policy/budget", "policy_budget"),
    ("relation", "Member-Of", "member_of"),
    ("relation", "  causes- ", "causes"),
    ("object_type", "Coup d'\u00c9tat", "coup_d_etat"),
    ("domain", "Monetary Policy", "monetary_policy"),
    ("domain", "econ-1", "econ_1"),
])
def test_label_formatting_is_normalised_not_rejected(field, raw, expected):
    assert validate_triple({**VALID, field: raw})[field] == expected


def test_normalisation_leaves_claim_text_untouched():
    claim = {**VALID, "subject": "  Bank of Japan ", "object": "Yen/Dollar Swaps",
             "evidence": "Said: \"X-Y\".", "scope_conditions": "In FY2026, if A & B",
             "subject_type": "Central Bank"}
    result = validate_triple(dict(claim))
    assert result == {**claim, "subject_type": "central_bank"}


def test_state_labels_are_normalised():
    result = validate_state({
        "entity": "Bank of Japan", "entity_type": "Central Bank",
        "state_key": "Policy-Rate", "value": "Very High", "unit": "Percent", "as_of": "2026-01-01",
        "confidence": 0.5, "evidence": "text", "scope_conditions": "", "source_ref": "a:1"})
    assert (result["entity_type"], result["state_key"]) == ("central_bank", "policy_rate")
    assert (result["entity"], result["value"], result["unit"]) == ("Bank of Japan", "Very High", "Percent")


@pytest.mark.parametrize("value", ["", " -/ ", "2026 election", 7, None])
def test_rejects_labels_with_no_snake_case_form(value):
    candidate = {**VALID, "subject_type": value}
    with pytest.raises(ContractError):
        validate_triple(candidate)
    assert candidate["subject_type"] == value


def test_rejected_candidate_keeps_the_raw_labels():
    candidate = {**VALID, "relation": "Member Of", "confidence": 2}
    with pytest.raises(ContractError):
        validate_triple(candidate)
    assert candidate["relation"] == "Member Of"


@pytest.mark.parametrize("scope", ["", "   ", None])
def test_unconditional_claim_has_empty_scope(scope):
    assert validate_triple({**VALID, "scope_conditions": scope})["scope_conditions"] == ""


def test_omitted_scope_is_filled_with_empty_string():
    candidate = {key: value for key, value in VALID.items() if key != "scope_conditions"}
    assert validate_triple(candidate)["scope_conditions"] == ""


def test_rejects_non_string_scope():
    with pytest.raises(ContractError):
        validate_triple({**VALID, "scope_conditions": ["a"]})


def test_rejects_missing_fields_and_bad_confidence():
    with pytest.raises(ContractError):
        validate_triple({key: value for key, value in VALID.items() if key != "evidence"})
    with pytest.raises(ContractError):
        validate_triple({**VALID, "confidence": 1.1})


def test_markdown_chunks_retain_heading_and_source_order():
    chunks = chunk_markdown("# Chapter\nintro\n## Section\nbody")
    assert [chunk.text for chunk in chunks] == ["# Chapter\nintro", "## Section\nbody"]
    assert chunks[1].section_path == ("Chapter", "Section")
    assert [chunk.id for chunk in chunks] == ["chunk-1", "chunk-2"]
    assert chunks[0].source_ref == "markdown:chunk-1"


def test_pdf_chunks_retain_page_numbers_and_paragraph_boundaries():
    chunks = chunk_pdf_pages(["first paragraph\n\nsecond paragraph", "third"])
    assert [chunk.text for chunk in chunks] == ["first paragraph", "second paragraph", "third"]
    assert [chunk.pages for chunk in chunks] == [(1,), (1,), (2,)]
    assert [chunk.source_ref for chunk in chunks] == ["pdf:chunk-1", "pdf:chunk-2", "pdf:chunk-3"]


def test_pdf_chunk_crossing_page_break_keeps_page_range():
    chunks = chunk_pdf_pages(["Chapter 1\n\nA paragraph that", "continues on the next page."])
    assert len(chunks) == 2
    assert chunks[-1].text == "A paragraph that\ncontinues on the next page."
    assert chunks[-1].pages == (1, 2)


def test_pdf_chunk_does_not_merge_separate_page_paragraphs():
    chunks = chunk_pdf_pages(["Chapter 1\n\nfirst paragraph", "a separate new paragraph"])
    assert [chunk.text for chunk in chunks] == [
        "Chapter 1", "first paragraph", "a separate new paragraph"
    ]
    assert [chunk.pages for chunk in chunks] == [(1,), (1,), (2,)]


def test_pdf_chunk_merges_unterminated_paragraph_without_heading():
    chunks = chunk_pdf_pages(["the long paragraph continues onto the", "next page mid-sentence"])
    assert len(chunks) == 1
    assert chunks[0].text == "the long paragraph continues onto the\nnext page mid-sentence"
    assert chunks[0].pages == (1, 2)


def test_markdown_source_id_is_traceable():
    chunk = chunk_markdown("# Intro\ntext", source_id="book-1")[0]
    assert chunk.source_ref == "book-1:chunk-1"


# --- Optional domain field (issue #78) ---

def test_domain_absent_means_untagged_and_candidate_is_unchanged():
    assert "domain" not in validate_triple(dict(VALID))


def test_domain_snake_case_passes_validation():
    assert validate_triple({**VALID, "domain": "economics"})["domain"] == "economics"


@pytest.mark.parametrize("domain", ["", "  ", None])
def test_blank_domain_means_untagged(domain):
    assert "domain" not in validate_triple({**VALID, "domain": domain})


@pytest.mark.parametrize("domain", ["--", 3])
def test_rejects_malformed_domain(domain):
    with pytest.raises(ContractError):
        validate_triple({**VALID, "domain": domain})
