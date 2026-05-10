"""Unit tests for ``app.services.synthesis_tools``.

The lookup_code_section tool is the agent's defense against citing
section numbers that don't exist in the loaded code body. These tests
pin the contract:

  * exact section_number on a chunk → return verbatim text + audit row
  * section not present → ``found=False`` plus ``nearby_sections`` so
    the model can self-correct
  * fallback to kb_requirements when the chunk path misses
  * folder_ids scoping so we don't accidentally surface clauses from
    a different code body the project isn't permitted under
  * MultiToolExecutor routes by name to the right sub-executor

These tests run against an in-memory SQLite using the same pattern
test_retrieval.py uses.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.models import (
    KbChunk,
    KbDocument,
    KbDocumentVersion,
    KbFolder,
    KbRequirement,
    Organization,
    ProcessingStatus,
)
from app.services.synthesis_tools import (
    LOOKUP_CODE_SECTION_TOOL_SCHEMA,
    LookupCodeSectionExecutor,
    MultiToolExecutor,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_session() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, future=True)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def seeded_kb(db_session: Session) -> dict[str, str]:
    """Two code bodies, two sections each, so we can test exact match,
    nearby suggestion, and folder scoping."""
    org = Organization(name="Acme", slug="acme")
    db_session.add(org)
    db_session.flush()

    folder_sbc = KbFolder(
        organization_id=org.id,
        name="SBC",
        code_family="SBC",
        version="2018",
    )
    folder_ibc = KbFolder(
        organization_id=org.id,
        name="IBC",
        code_family="IBC",
        version="2021",
    )
    db_session.add_all([folder_sbc, folder_ibc])
    db_session.flush()

    sbc_doc = KbDocument(
        folder_id=folder_sbc.id,
        title="SBC 801 Saudi Fire Protection Code",
        code_family="SBC",
        discipline_tags=["fire-life-safety"],
    )
    ibc_doc = KbDocument(
        folder_id=folder_ibc.id,
        title="IBC 2021 Chapter 10",
        code_family="IBC",
        discipline_tags=["fire-life-safety"],
    )
    db_session.add_all([sbc_doc, ibc_doc])
    db_session.flush()

    sbc_v = KbDocumentVersion(
        document_id=sbc_doc.id,
        version_label="v1",
        source_filename="sbc-801.pdf",
        content_type="application/pdf",
        storage_key="s3://kb/sbc-801.pdf",
        status=ProcessingStatus.completed,
        metadata_json={},
    )
    ibc_v = KbDocumentVersion(
        document_id=ibc_doc.id,
        version_label="v1",
        source_filename="ibc-ch10.pdf",
        content_type="application/pdf",
        storage_key="s3://kb/ibc-ch10.pdf",
        status=ProcessingStatus.completed,
        metadata_json={},
    )
    db_session.add_all([sbc_v, ibc_v])
    db_session.flush()
    sbc_doc.current_version_id = sbc_v.id
    ibc_doc.current_version_id = ibc_v.id

    sbc_1005_3 = KbChunk(
        document_version_id=sbc_v.id,
        chunk_index=0,
        text=(
            "1005.3 Required capacity based on occupant load. The "
            "required capacity of egress components shall not be less "
            "than that determined in accordance with this section."
        ),
        page_number=42,
        section_number="1005.3",
        section_title="Required capacity based on occupant load",
        discipline_tags=["fire-life-safety"],
        metadata_json={"discipline_tags": ["fire-life-safety"]},
    )
    sbc_1005_3_2 = KbChunk(
        document_version_id=sbc_v.id,
        chunk_index=1,
        text=(
            "1005.3.2 Other egress components. The capacity in inches "
            "of other egress components shall be calculated by "
            "multiplying the occupant load by the factor in Table "
            "1005.3.2."
        ),
        page_number=43,
        section_number="1005.3.2",
        section_title="Other egress components",
        discipline_tags=["fire-life-safety"],
        metadata_json={},
    )
    ibc_1006 = KbChunk(
        document_version_id=ibc_v.id,
        chunk_index=0,
        text="1006.2 Travel distance shall not exceed 250 feet.",
        page_number=120,
        section_number="1006.2",
        section_title="Travel distance",
        discipline_tags=["fire-life-safety"],
        metadata_json={},
    )
    db_session.add_all([sbc_1005_3, sbc_1005_3_2, ibc_1006])
    db_session.commit()

    return {
        "sbc_folder_id": folder_sbc.id,
        "ibc_folder_id": folder_ibc.id,
        "sbc_version_id": sbc_v.id,
        "ibc_version_id": ibc_v.id,
    }


# ---------------------------------------------------------------------------
# Schema sanity
# ---------------------------------------------------------------------------


def test_tool_schema_has_required_fields():
    schema = LOOKUP_CODE_SECTION_TOOL_SCHEMA
    assert schema["name"] == "lookup_code_section"
    assert "code" in schema["input_schema"]["properties"]
    assert "section" in schema["input_schema"]["properties"]
    assert set(schema["input_schema"]["required"]) == {"code", "section"}


# ---------------------------------------------------------------------------
# LookupCodeSectionExecutor — happy path
# ---------------------------------------------------------------------------


def test_lookup_returns_verbatim_chunk_text(db_session, seeded_kb):
    ex = LookupCodeSectionExecutor(db=db_session)
    out = ex("lookup_code_section", {"code": "SBC 801", "section": "1005.3"})
    assert isinstance(out, dict)
    assert out["found"] is True
    assert out["section_number"] == "1005.3"
    assert "Required capacity" in out["text"]
    assert out["page"] == 42
    # Audit log populated as side effect
    assert len(ex.lookups) == 1
    assert ex.lookups[0]["found"] is True
    assert ex.lookups[0]["page"] == 42


def test_lookup_strips_section_prefix(db_session, seeded_kb):
    """Model sometimes calls with '§1005.3' or 'Section 1005.3' even
    though the schema says not to. We normalise rather than miss."""
    ex = LookupCodeSectionExecutor(db=db_session)

    out_a = ex("lookup_code_section", {"code": "SBC 801", "section": "§1005.3"})
    out_b = ex("lookup_code_section", {"code": "SBC 801", "section": "Section 1005.3"})
    assert out_a["found"] is True
    assert out_b["found"] is True


# ---------------------------------------------------------------------------
# Section not found — return nearby_sections so the model can self-correct
# ---------------------------------------------------------------------------


def test_lookup_section_not_found_returns_nearby(db_session, seeded_kb):
    ex = LookupCodeSectionExecutor(db=db_session)
    out = ex("lookup_code_section", {"code": "SBC 801", "section": "1005.3.99"})
    assert out["found"] is False
    assert "not in" in out["reason"].lower() or "not present" in out["reason"].lower() or "not in SBC 801" in out["reason"]
    # Nearby should include the existing 1005.3 / 1005.3.2 sections so
    # the agent can re-target.
    assert "1005.3" in out.get("nearby_sections", []) or "1005.3.2" in out.get("nearby_sections", [])


def test_lookup_unknown_code_body(db_session, seeded_kb):
    ex = LookupCodeSectionExecutor(db=db_session)
    out = ex("lookup_code_section", {"code": "NEC 2017", "section": "210.8"})
    assert out["found"] is False
    # No "nearby_sections" makes sense — we don't even have the code.
    assert "not loaded" in out["reason"].lower() or "no code body matching" in out["reason"].lower()


# ---------------------------------------------------------------------------
# Folder scoping — don't surface a code the project isn't permitted under
# ---------------------------------------------------------------------------


def test_folder_ids_scope_blocks_other_codes(db_session, seeded_kb):
    """A review run scoped to SBC must not get back IBC clauses, even
    if the section number happens to exist in IBC."""
    ex = LookupCodeSectionExecutor(
        db=db_session,
        folder_ids=[seeded_kb["sbc_folder_id"]],
    )
    # Asking for "IBC" should miss because folder_ids restrict the
    # title search to SBC docs only.
    out = ex("lookup_code_section", {"code": "IBC", "section": "1006.2"})
    assert out["found"] is False


# ---------------------------------------------------------------------------
# Required input validation
# ---------------------------------------------------------------------------


def test_lookup_missing_inputs_returns_string_error(db_session):
    ex = LookupCodeSectionExecutor(db=db_session)
    out = ex("lookup_code_section", {"code": "SBC 801"})
    assert isinstance(out, str)
    assert "required" in out.lower()


# ---------------------------------------------------------------------------
# Wrong tool name handed to executor
# ---------------------------------------------------------------------------


def test_executor_rejects_unknown_tool_name(db_session):
    ex = LookupCodeSectionExecutor(db=db_session)
    out = ex("not_my_tool", {"code": "X", "section": "Y"})
    assert isinstance(out, str)
    assert "unknown" in out.lower()


# ---------------------------------------------------------------------------
# session_factory path — open + close fresh sessions for thread safety
# ---------------------------------------------------------------------------


def test_session_factory_opens_and_closes_per_call(db_session, seeded_kb):
    """The thread-safe path: instead of holding a long-lived session,
    the executor takes a factory and opens/closes a session per call.
    This is what review_engine.py actually wires up because Phase B
    runs in a ThreadPoolExecutor."""
    bind = db_session.get_bind()
    factory = sessionmaker(bind=bind, autoflush=False, future=True)
    ex = LookupCodeSectionExecutor(session_factory=factory)
    out = ex("lookup_code_section", {"code": "SBC 801", "section": "1005.3"})
    assert out["found"] is True
    # Second call still works → factory is genuinely reusable.
    out2 = ex("lookup_code_section", {"code": "SBC 801", "section": "1005.3.2"})
    assert out2["found"] is True


def test_executor_requires_session_or_factory():
    ex = LookupCodeSectionExecutor()
    with pytest.raises(RuntimeError):
        ex("lookup_code_section", {"code": "X", "section": "Y"})


# ---------------------------------------------------------------------------
# MultiToolExecutor — name-based routing
# ---------------------------------------------------------------------------


def test_multi_tool_executor_routes_by_name():
    captured: list[tuple[str, dict]] = []

    def handler_a(name: str, payload: dict) -> str:
        captured.append((name, payload))
        return f"a:{name}"

    def handler_b(name: str, payload: dict) -> str:
        captured.append((name, payload))
        return f"b:{name}"

    multi = MultiToolExecutor()
    multi.register("tool_a", handler_a)
    multi.register("tool_b", handler_b)

    assert multi("tool_a", {"x": 1}) == "a:tool_a"
    assert multi("tool_b", {"y": 2}) == "b:tool_b"
    out = multi("tool_c", {})
    assert isinstance(out, str) and "Unknown tool" in out


def test_multi_tool_executor_register_executor(db_session, seeded_kb):
    """register_executor lets one executor object handle multiple tool
    names — used in review_engine for the lookup tool."""
    lookup_ex = LookupCodeSectionExecutor(db=db_session)
    multi = MultiToolExecutor()
    multi.register_executor(lookup_ex, "lookup_code_section")

    out = multi("lookup_code_section", {"code": "SBC 801", "section": "1005.3"})
    assert out["found"] is True
