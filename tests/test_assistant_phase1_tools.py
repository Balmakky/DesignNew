"""Tests for the Phase-1 blind-spot tools added to the reviewer
assistant: search_specifications, get_project_observations,
lookup_code_section, get_page_text, get_sheet_inventory,
list_missing_references.

These are the tools that close the chat's "I can't see the docs"
blind spot. The earlier 17 tools handled findings + KB queries; these
six handle the uploaded specs/narratives, the project-observation
map, verbatim KB clause text, page text, the sheet inventory, and
referenced-but-missing documents.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock


# ---------------------------------------------------------------------------
# Test fixtures — minimal DB-free stand-ins for SubmissionFile, Submission,
# and the Session that the executor expects.
# ---------------------------------------------------------------------------


def _file(
    *,
    file_id: str,
    filename: str,
    role: str = "design",
    extracted_text: str = "",
    page_count: int | None = None,
    document_role: str | None = None,
    document_kind: str | None = None,
    discipline: str | None = None,
    sheet_id: str | None = None,
):
    """Stand-in for a SubmissionFile ORM row."""
    return SimpleNamespace(
        id=file_id,
        filename=filename,
        role=SimpleNamespace(value=role),
        extracted_text=extracted_text,
        page_count=page_count,
        document_role=document_role,
        document_kind=document_kind,
        discipline=discipline,
        sheet_id=sheet_id,
        content_type="application/pdf",
        metadata_json={},
    )


def _submission(
    *,
    submission_id: str = "sub-1",
    project_id: str = "proj-1",
    files=(),
    fact_model: dict | None = None,
):
    return SimpleNamespace(
        id=submission_id,
        project_id=project_id,
        project=SimpleNamespace(organization_id="org-1"),
        files=list(files),
        fact_model=fact_model or {},
        selected_kb_folder_ids=[],
    )


# ---------------------------------------------------------------------------
# search_specifications
# ---------------------------------------------------------------------------


def test_search_specifications_returns_hits_with_role_filter():
    from app.services.assistant_tools import _search_specifications

    spec_file = _file(
        file_id="f-spec",
        filename="security-spec.pdf",
        role="context",
        extracted_text="Central security UPS shall provide 30 minutes of backup.",
        page_count=8,
    )
    drawing_file = _file(
        file_id="f-dwg",
        filename="floor-plan.pdf",
        role="design",
        extracted_text="UPS not relevant in floor plan",
        page_count=1,
    )
    sub = _submission(files=[spec_file, drawing_file])

    db = MagicMock()
    # Replicate the scoping side-channel _scoped_submission expects.
    sub_query = MagicMock()
    sub_query.return_value = sub
    db.get.return_value = sub

    retriever = MagicMock()
    # Hand back lexical hits in the format search_submission_evidence yields.
    retriever.search_submission_evidence.return_value = [
        SimpleNamespace(
            source_id="f-spec",
            title="security-spec.pdf",
            score=0.85,
            snippet="UPS shall provide 30 minutes of backup",
            metadata={},
        ),
        SimpleNamespace(
            source_id="f-dwg",
            title="floor-plan.pdf",
            score=0.10,
            snippet="UPS not relevant",
            metadata={},
        ),
    ]

    out = _search_specifications(
        db, "org-1", retriever,
        {"submission_id": sub.id, "query": "UPS backup", "role_filter": "context"},
    )

    assert out["ui_kind"] == "spec_search_results"
    assert out["result_count"] == 1
    assert out["results"][0]["filename"] == "security-spec.pdf"
    assert out["results"][0]["role"] == "context"


def test_search_specifications_requires_query():
    from app.services.assistant_tools import _search_specifications

    sub = _submission()
    db = MagicMock()
    db.get.return_value = sub
    retriever = MagicMock()

    out = _search_specifications(
        db, "org-1", retriever, {"submission_id": sub.id, "query": "  "}
    )
    assert "error" in out


# ---------------------------------------------------------------------------
# get_project_observations
# ---------------------------------------------------------------------------


def test_get_project_observations_returns_unavailable_when_no_data():
    from app.services.assistant_tools import _get_project_observations

    sub = _submission(fact_model={})
    db = MagicMock()
    db.get.return_value = sub

    out = _get_project_observations(db, "org-1", {"submission_id": sub.id})
    assert out["available"] is False
    assert "no project observations" in out["summary"].lower()


def test_get_project_observations_surfaces_facts_and_choices():
    from app.services.assistant_tools import _get_project_observations

    sub = _submission(
        fact_model={
            "project_observations": {
                "model": "claude-sonnet-test",
                "project_summary": "Mukaab dome with intermediate MEP floors",
                "project_facts": {
                    "stories": "53+",
                    "structural_concept": "RC ribs + steel catwalks",
                },
                "cross_references": [
                    {"title": "Fire Strategy Plan 110131", "from_filename": "study.pdf"},
                ],
                "per_doc": [
                    {
                        "filename": "study.pdf",
                        "notable_design_choices": [
                            {
                                "description": "Catwalks at odd levels serve as fire escape routes",
                                "compliance_topics": ["egress"],
                            },
                        ],
                        "identified_risks": [
                            {
                                "description": "Catwalk removal impacts fire escape strategy",
                                "compliance_topics": ["fire-life-safety"],
                            },
                        ],
                    },
                ],
            },
        },
    )
    db = MagicMock()
    db.get.return_value = sub

    out = _get_project_observations(db, "org-1", {"submission_id": sub.id})
    assert out["available"] is True
    assert out["doc_count"] == 1
    assert out["project_facts"]["stories"] == "53+"
    assert any(
        "catwalks at odd levels" in c["description"].lower()
        for c in out["notable_design_choices"]
    )
    assert any(
        "fire escape" in r["description"].lower()
        for r in out["identified_risks"]
    )


# ---------------------------------------------------------------------------
# get_page_text — character-slice approximation
# ---------------------------------------------------------------------------


def test_get_page_text_slices_by_estimated_page():
    from app.services.assistant_tools import _get_page_text

    # 3 "pages" of 100 chars each, distinguishable so we can verify
    # the slice picks the right one.
    page1 = "PAGE_ONE_CONTENT " * 6 + "x" * 4  # ~100 chars
    page2 = "PAGE_TWO_CONTENT " * 6 + "x" * 4
    page3 = "PAGE_THREE_CONTENT " * 5 + "x" * 5
    full_text = page1 + page2 + page3

    f = _file(
        file_id="f-1",
        filename="study.pdf",
        extracted_text=full_text,
        page_count=3,
    )
    sub = _submission(files=[f])
    db = MagicMock()
    db.get.return_value = sub

    out = _get_page_text(
        db, "org-1",
        {"submission_id": sub.id, "file_id": "f-1", "page": 2},
    )
    assert out["ui_kind"] == "page_text"
    assert out["approximate"] is True
    # Page 2 slice should obviously contain "PAGE_TWO_CONTENT"
    assert "PAGE_TWO_CONTENT" in out["page_text"]


def test_get_page_text_rejects_out_of_range_page():
    from app.services.assistant_tools import _get_page_text

    f = _file(file_id="f-1", filename="x.pdf", extracted_text="abc", page_count=1)
    sub = _submission(files=[f])
    db = MagicMock()
    db.get.return_value = sub

    out = _get_page_text(
        db, "org-1",
        {"submission_id": sub.id, "file_id": "f-1", "page": 99},
    )
    assert "error" in out


def test_get_page_text_handles_empty_text():
    from app.services.assistant_tools import _get_page_text

    f = _file(file_id="f-1", filename="dwg.pdf", extracted_text="", page_count=1)
    sub = _submission(files=[f])
    db = MagicMock()
    db.get.return_value = sub

    out = _get_page_text(
        db, "org-1",
        {"submission_id": sub.id, "file_id": "f-1", "page": 1},
    )
    assert out["page_text"] == ""
    assert "no extracted text" in out["summary"].lower()


# ---------------------------------------------------------------------------
# get_sheet_inventory
# ---------------------------------------------------------------------------


def test_get_sheet_inventory_returns_pages_and_disciplines():
    from app.services.assistant_tools import _get_sheet_inventory

    sub = _submission(
        fact_model={
            "sheet_inventory": {
                "page_count": 3,
                "disciplines_present": ["fire-life-safety", "structural"],
                "pages": [
                    {"sheet_id": "FP-001", "discipline": "fire-life-safety",
                     "role": "life_safety_plan", "summary": "Egress paths"},
                    {"sheet_id": "S-001", "discipline": "structural",
                     "role": "general_notes", "summary": "Structural notes"},
                    {"sheet_id": "S-002", "discipline": "structural",
                     "role": "framing_plan", "summary": "Beam layout"},
                ],
            },
        },
    )
    db = MagicMock()
    db.get.return_value = sub

    out = _get_sheet_inventory(db, "org-1", {"submission_id": sub.id})
    assert out["available"] is True
    assert out["page_count"] == 3
    assert "fire-life-safety" in out["disciplines_present"]
    assert len(out["pages"]) == 3


def test_get_sheet_inventory_filters_by_discipline():
    from app.services.assistant_tools import _get_sheet_inventory

    sub = _submission(
        fact_model={
            "sheet_inventory": {
                "page_count": 3,
                "disciplines_present": ["fire-life-safety", "structural"],
                "pages": [
                    {"sheet_id": "FP-001", "discipline": "fire-life-safety"},
                    {"sheet_id": "S-001", "discipline": "structural"},
                    {"sheet_id": "S-002", "discipline": "structural"},
                ],
            },
        },
    )
    db = MagicMock()
    db.get.return_value = sub

    out = _get_sheet_inventory(
        db, "org-1",
        {"submission_id": sub.id, "discipline_filter": "structural"},
    )
    assert len(out["pages"]) == 2
    assert all(p["discipline"] == "structural" for p in out["pages"])


# ---------------------------------------------------------------------------
# list_missing_references
# ---------------------------------------------------------------------------


def test_list_missing_references_detects_unmatched_sheet_codes():
    """The catwalk study references Fire Strategy 110131/110132; if
    those sheet codes don't appear in any uploaded filename, they
    should be flagged as missing."""
    from app.services.assistant_tools import _list_missing_references

    sub = _submission(
        files=[
            _file(file_id="f-1", filename="3001-ATR-1MMKBA-1S0-SDY-000001.pdf"),
            _file(file_id="f-2", filename="3001-ATR-1MMKBA-1S0-SPC-000010.pdf"),
        ],
        fact_model={
            "project_observations": {
                "cross_references": [
                    {"title": "Fire Strategy Part Plan 110131",
                     "source_filename": "study.pdf"},
                    {"title": "Fire Strategy Part Plan 110132"},
                    # This one IS present — its 000010 code is on file f-2.
                    {"title": "Spec Section 000010"},
                ],
            },
        },
    )
    db = MagicMock()
    db.get.return_value = sub

    out = _list_missing_references(db, "org-1", {"submission_id": sub.id})
    assert out["available"] is True
    assert out["missing_count"] == 2
    assert out["present_count"] == 1
    titles = [m["reference"] for m in out["missing"]]
    assert "Fire Strategy Part Plan 110131" in titles
    assert "Fire Strategy Part Plan 110132" in titles


def test_list_missing_references_handles_no_observations():
    from app.services.assistant_tools import _list_missing_references

    sub = _submission(fact_model={})
    db = MagicMock()
    db.get.return_value = sub

    out = _list_missing_references(db, "org-1", {"submission_id": sub.id})
    assert out["available"] is False
