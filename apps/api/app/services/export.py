import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import ReviewRun
from app.schemas import ReviewRunRead
from app.services.storage import LocalObjectStorage


class ExportService:
    def __init__(self, storage: LocalObjectStorage) -> None:
        self.storage = storage

    def export_json(self, db: Session, run: ReviewRun) -> Path:
        payload = ReviewRunRead.model_validate(run).model_dump(mode="json")
        path = self._export_path(run.id, "json")
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    def export_markdown(self, db: Session, run: ReviewRun) -> Path:
        lines = [
            f"# Compliance Review Report",
            "",
            f"Review run: `{run.id}`",
            f"Status: `{run.status.value}`",
            f"Summary: {run.summary or 'No summary'}",
            "",
            "## Issues",
        ]
        for issue in run.issues:
            lines.extend(
                [
                    "",
                    f"### {issue.issue_code}: {issue.title}",
                    "",
                    f"- Discipline: {issue.discipline}",
                    f"- Severity: {issue.severity.value}",
                    f"- Status: {issue.status.value}",
                    f"- Confidence: {issue.confidence:.2f}",
                    f"- Requirement: {issue.requirement_summary}",
                    f"- Gap: {issue.gap_analysis}",
                    f"- Recommendation: {issue.recommendation}",
                    "",
                    "Evidence:",
                ]
            )
            for ev in issue.evidence:
                lines.append(
                    f"- {ev.evidence_type}: {ev.source_title}"
                    f"{' section ' + ev.section_number if ev.section_number else ''}"
                    f"{' page ' + str(ev.page_number) if ev.page_number else ''}: {ev.snippet[:240]}"
                )
        path = self._export_path(run.id, "md")
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def _export_path(self, run_id: str, suffix: str) -> Path:
        target = self.storage.root / "exports" / f"review-{run_id}.{suffix}"
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

