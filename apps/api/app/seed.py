"""Local seed: small Saudi Building Code sample with realistic scoping.

Each sample KbRequirement now carries an `applicability_predicate` evaluable
by `app.services.applicability_predicate`. That lets the T2 verifier actually
prove applicability for a given PAR (e.g., drop Group H-only requirements
when the submission is a Group B office, drop high-rise rules when the
building is 2 stories, etc.).

The seeds are deliberately diverse so a smoke test can confirm the verifier
filters correctly across occupancy, height, sprinklered, and hazmat axes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.models import (
    KbChunk,
    KbDocument,
    KbDocumentVersion,
    KbFolder,
    KbRequirement,
    ProcessingStatus,
)
from app.services.auth import get_or_create_dev_context


@dataclass(frozen=True)
class SampleRequirement:
    requirement_key: str
    section_number: str
    section_title: str
    text: str
    summary: str
    discipline_tags: list[str]
    predicate: dict[str, Any]
    confidence: float = 0.78


SAMPLES: list[SampleRequirement] = [
    SampleRequirement(
        requirement_key="1004.1",
        section_number="1004.1",
        section_title="Occupancy and egress — general",
        text=(
            "1004.1 Occupancy and egress. Buildings shall identify the occupancy "
            "classification and provide exit access, exit, and exit discharge "
            "components sized for the occupant load computed for that occupancy."
        ),
        summary=(
            "All buildings shall identify occupancy classification and provide "
            "conforming exit access, exits, and exit discharge."
        ),
        discipline_tags=["fire-life-safety", "architectural"],
        # Universal: applies to any project regardless of PAR values.
        predicate={},
    ),
    SampleRequirement(
        requirement_key="307.1",
        section_number="307.1",
        section_title="Group H — Hazardous occupancy scoping",
        text=(
            "307.1 Hazardous occupancies. Group H includes the use of a building "
            "or structure that involves the manufacturing, processing, generation, "
            "or storage of hazardous materials in quantities that exceed the "
            "maximum allowable quantities per control area. Control areas shall "
            "comply with the requirements of Section 414."
        ),
        summary=(
            "Group H applies only when hazardous materials exceed maximum allowable "
            "quantities per control area; control areas must comply with Section 414."
        ),
        discipline_tags=["fire-life-safety", "hazardous-materials"],
        # Only Group H occupancies or projects that flag hazmat materials.
        predicate={
            "any": [
                {"eq": {"field": "occupancy", "value": "H"}},
                {"eq": {"field": "hazardous_materials", "value": True}},
            ]
        },
    ),
    SampleRequirement(
        requirement_key="403.2",
        section_number="403.2",
        section_title="High-rise construction — structural integrity",
        text=(
            "403.2 High-rise buildings. Buildings having occupied floors located "
            "more than 75 feet (22,860 mm) above the lowest level of fire department "
            "vehicle access shall comply with the requirements of Section 403 for "
            "high-rise buildings, including automatic sprinkler protection throughout."
        ),
        summary=(
            "High-rise buildings (occupied floor > 75 ft above fire apparatus access) "
            "shall comply with Section 403 including automatic sprinkler protection."
        ),
        discipline_tags=["fire-life-safety", "structural"],
        predicate={"gt": {"field": "height_ft", "value": 75}},
    ),
    SampleRequirement(
        requirement_key="903.2.1",
        section_number="903.2.1",
        section_title="Sprinkler protection — Group A-2",
        text=(
            "903.2.1.2 Group A-2. An automatic sprinkler system shall be provided "
            "throughout stories containing a Group A-2 occupancy and in all floors "
            "between the Group A-2 occupancy and the level of exit discharge where "
            "the fire area exceeds 5,000 square feet or the occupant load is 100 or more."
        ),
        summary=(
            "Group A-2 assembly occupancies require automatic sprinklers where fire "
            "area exceeds 5,000 sqft or occupant load is 100 or more."
        ),
        discipline_tags=["fire-life-safety"],
        predicate={
            "all": [
                {"eq": {"field": "occupancy", "value": "A-2"}},
                {"any": [
                    {"gt": {"field": "area_sqft", "value": 5000}},
                    # Occupant load isn't in PAR yet, so we use area as the proxy.
                    # An `exists` guard ensures we only evaluate when we have it.
                    {"exists": {"field": "area_sqft"}},
                ]},
            ]
        },
    ),
    SampleRequirement(
        requirement_key="1020.1",
        section_number="1020.1",
        section_title="Corridor fire-resistance rating",
        text=(
            "1020.1 Corridor fire-resistance rating. Corridors shall be fire-resistance "
            "rated in accordance with Table 1020.1. Corridor walls shall be continuous "
            "from the floor to the underside of the floor or roof deck above."
        ),
        summary=(
            "Corridor walls shall be fire-resistance rated per Table 1020.1 and "
            "continuous from floor to deck above."
        ),
        discipline_tags=["fire-life-safety", "architectural"],
        # Applies to non-residential occupancies — exclude R where corridor rules differ.
        predicate={
            "not": {"in": {"field": "occupancy", "value": ["R-1", "R-2", "R-3", "R-4"]}}
        },
    ),
    SampleRequirement(
        requirement_key="407.4",
        section_number="407.4",
        section_title="Group I-2 — smoke compartments",
        text=(
            "407.4 Smoke compartments. In Group I-2 occupancies, each story shall be "
            "divided into not less than two smoke compartments. The size of each smoke "
            "compartment shall not exceed 22,500 square feet."
        ),
        summary=(
            "Group I-2 stories shall be divided into at least two smoke compartments, "
            "each not exceeding 22,500 sqft."
        ),
        discipline_tags=["fire-life-safety"],
        predicate={"eq": {"field": "occupancy", "value": "I-2"}},
    ),
    SampleRequirement(
        requirement_key="1009.1",
        section_number="1009.1",
        section_title="Accessible means of egress",
        text=(
            "1009.1 Accessible means of egress required. Accessible means of egress "
            "shall comply with this section. Accessible spaces shall be provided with "
            "not less than one accessible means of egress. Where more than one means of "
            "egress is required, not less than two accessible means of egress shall be "
            "provided."
        ),
        summary=(
            "Every accessible space shall have at least one accessible means of egress; "
            "two where more than one means of egress is required."
        ),
        discipline_tags=["accessibility", "fire-life-safety"],
        # Universal accessibility rule.
        predicate={},
    ),
    SampleRequirement(
        requirement_key="1028.1",
        section_number="1028.1",
        section_title="Unsprinklered egress width",
        text=(
            "1028.1 Egress width — unsprinklered. The capacity of means of egress for "
            "stairways in unsprinklered buildings shall be calculated at 0.3 inches per "
            "occupant. All other egress components shall be calculated at 0.2 inches "
            "per occupant."
        ),
        summary=(
            "Unsprinklered buildings use 0.3 in/occupant for stairways and 0.2 in/occupant "
            "for other egress components."
        ),
        discipline_tags=["fire-life-safety"],
        # PAR.sprinklered is a SprinklerStatus enum, normalized to its value
        # string ("none"/"partial"/"full"). Match against the "none" token.
        predicate={"eq": {"field": "sprinklered", "value": "none"}},
    ),
]


def seed() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        auth = get_or_create_dev_context(db)
        folder = (
            db.query(KbFolder)
            .filter_by(organization_id=auth.organization.id, name="Saudi Building Code Sample")
            .first()
        )
        if folder:
            # Idempotent upgrade: if the folder exists from an older seed, top up
            # any requirements whose predicate is still the empty dict so
            # re-running this gives the verifier something to chew on without
            # requiring a full DB wipe.
            _upgrade_existing_predicates(db)
            return

        folder = KbFolder(
            organization_id=auth.organization.id,
            name="Saudi Building Code Sample",
            description="Small seeded code pack for local smoke testing.",
            code_family="SBC",
            version="sample",
        )
        db.add(folder)
        db.flush()
        doc = KbDocument(
            folder_id=folder.id,
            title="SBC Sample Life Safety Requirements",
            code_family="SBC",
        )
        db.add(doc)
        db.flush()
        version = KbDocumentVersion(
            document_id=doc.id,
            version_label="sample",
            source_filename="seeded-sbc-sample.txt",
            content_type="text/plain",
            storage_key="seeded/sbc-sample.txt",
            status=ProcessingStatus.completed,
            metadata_json={"seeded": True, "page_count": len(SAMPLES)},
        )
        db.add(version)
        db.flush()
        doc.current_version_id = version.id

        for index, sample in enumerate(SAMPLES):
            chunk = KbChunk(
                document_version_id=version.id,
                chunk_index=index,
                text=sample.text,
                page_number=index + 1,
                section_number=sample.section_number,
                section_title=sample.section_title,
                discipline_tags=sample.discipline_tags,
            )
            db.add(chunk)
            db.flush()
            db.add(
                KbRequirement(
                    document_version_id=version.id,
                    chunk_id=chunk.id,
                    requirement_key=sample.requirement_key,
                    summary=sample.summary,
                    normative_text=sample.text,
                    applicability={"discipline": sample.discipline_tags[0]},
                    applicability_predicate=sample.predicate,
                    discipline_tags=sample.discipline_tags,
                    confidence=sample.confidence,
                )
            )
        db.commit()


def _upgrade_existing_predicates(db) -> None:
    """Attach predicates to any pre-existing sample requirement whose predicate
    is empty. Keyed on ``requirement_key`` so re-seeding on an older DB works.
    """
    by_key = {s.requirement_key: s for s in SAMPLES}
    candidates = (
        db.query(KbRequirement)
        .filter(KbRequirement.requirement_key.in_(list(by_key.keys())))
        .all()
    )
    updated = False
    for req in candidates:
        sample = by_key[req.requirement_key]
        if not req.applicability_predicate:
            req.applicability_predicate = sample.predicate
            updated = True
    if updated:
        db.commit()


if __name__ == "__main__":
    seed()
