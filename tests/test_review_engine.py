from app.models import FileRole, Project, Submission, SubmissionFile
from app.services.review_engine import DocumentClassifier, IssueSynthesizer


def _make_submission(
    description: str,
    project_name: str = "Hospital fire review",
    files: list[SubmissionFile] | None = None,
) -> Submission:
    project = Project(
        organization_id="org",
        created_by_id="user",
        name=project_name,
    )
    submission = Submission(
        project_id="project",
        label="S-001",
        description=description,
    )
    # Attach transient relationships without a database round-trip.
    submission.project = project
    submission.files = files or []
    return submission


def test_classifier_infers_fire_life_safety_from_context() -> None:
    submission = _make_submission(
        description="Review occupancy, sprinkler status, egress and fire rating.",
        files=[
            SubmissionFile(
                submission_id="submission",
                role=FileRole.design,
                filename="life-safety-plan.pdf",
                content_type="application/pdf",
                storage_key="x",
                size_bytes=10,
                extracted_text="exit access travel distance and sprinkler notes",
            )
        ],
    )

    result = DocumentClassifier().classify(submission)

    assert "fire-life-safety" in result["disciplines"]
    assert result["drawing_types"][0]["type"] == "life_safety_plan"


def test_classifier_falls_back_to_architectural_when_no_hints() -> None:
    submission = _make_submission(
        description="Generic review",
        project_name="Generic project",
        files=[],
    )

    result = DocumentClassifier().classify(submission)

    # Default fallback disciplines when nothing specific is detected.
    assert "architectural" in result["disciplines"]
    assert "fire-life-safety" in result["disciplines"]


# ---------------------------------------------------------------------------
# Fallback synthesis (no LLM configured)
# ---------------------------------------------------------------------------
# Without an API key the engine produces issue prose deterministically. The
# old implementation pasted the BM25 snippet straight into both the title and
# the requirement summary, which leaked OCR table noise like
# "NL NL | NL | NL" and duplicated chunk fragments into the reviewer UI.
# These tests pin the cleaner output the synthesizer now produces.


def _synth() -> IssueSynthesizer:
    """Bypass __init__ — we only exercise pure-string helpers here."""

    return IssueSynthesizer.__new__(IssueSynthesizer)


def test_clean_snippet_drops_repeated_sentence_runs() -> None:
    raw = (
        "CHAPTER 10—MEANS OF EGRESS be able to have unprotected openings. "
        "CHAPTER 10—MEANS OF EGRESS be able to have unprotected openings. "
        "This is similar to the exterior wall for an enclosed interior exit stairway."
    )
    cleaned = _synth()._clean_snippet(raw)
    # The duplicate header sentence appears exactly once.
    assert cleaned.count("CHAPTER 10—MEANS OF EGRESS") == 1


def test_clean_snippet_strips_table_row_noise() -> None:
    raw = (
        "Steel storage racks shall be designed with R=4, Qo=2, Cd=3 per "
        "Section 15.5.3.1 with no height limits Section 15.5.3.1 4 2 3% "
        "NL NL | NL | NL | NL"
    )
    cleaned = _synth()._clean_snippet(raw)
    assert "NL" not in cleaned, f"NL table-row noise leaked through: {cleaned!r}"
    assert "4 2 3%" not in cleaned, (
        f"trailing numeric table data leaked through: {cleaned!r}"
    )
    # The actual rule prose is preserved.
    assert "Steel storage racks shall be designed with R=4" in cleaned


def test_fallback_title_prefers_section_metadata() -> None:
    result = {
        "title": "SBC 201 Chapter 10",
        "snippet": "CHAPTER 10—MEANS OF EGRESS …",
        "metadata": {
            "section_number": "1023.7",
            "section_title": "Enclosure under stairways",
        },
    }
    title = _synth()._fallback_title(result, "fire-life-safety")
    assert title == "§ 1023.7 — Enclosure under stairways"


def test_fallback_title_uses_doc_title_with_section_when_no_section_title() -> None:
    result = {
        "title": "ASCE 7-22",
        "snippet": "Steel storage racks ...",
        "metadata": {"section_number": "15.5.3.1", "section_title": ""},
    }
    title = _synth()._fallback_title(result, "structural")
    assert "ASCE 7-22" in title
    assert "15.5.3.1" in title
    # Crucially: no leaked snippet text in the title.
    assert "storage rack" not in title.lower()


def test_fallback_title_falls_back_to_first_clean_sentence() -> None:
    result = {
        "title": "",
        "snippet": (
            "Walls and partitions extending more than 6 feet shall be of "
            "incombustible construction. NL NL | NL | NL"
        ),
        "metadata": {},
    }
    title = _synth()._fallback_title(result, "architectural")
    assert title.startswith("Walls and partitions")
    assert "NL" not in title
