"""RFI export helpers — CSV.

The PDF deliverable is rendered on the frontend via a print
stylesheet + window.print() (matches the existing report-export
pattern), so there's no server-side PDF library dependency. This
module owns the CSV format only.

CSV columns are chosen to drop directly into Procore's RFI import
template. Procore accepts CSV with these headers (case-insensitive):

  Number, Subject, Question, Suggested Answer, Discipline,
  Drawing Reference, Specification Reference, Status,
  Date Initiated, Date Responded, Response

Anything Procore doesn't recognise is ignored on import, which means
extra columns (issue_id, internal RFI id, etc.) are safe to include
for re-import / round-tripping.
"""

from __future__ import annotations

import csv
import io
from typing import Iterable

from app.models import Rfi


# Procore-friendly status mapping. Procore's lifecycle strings differ
# from ours — translate so a CSV import doesn't reject our rows.
_STATUS_TO_PROCORE: dict[str, str] = {
    "draft": "Draft",
    "issued": "Open",
    "responded": "Pending Closure",
    "closed": "Closed",
    "withdrawn": "Closed",  # Procore has no "withdrawn"; closed is the
    # safest landing spot — and the response_text will indicate why.
}


def _fmt_dt(dt) -> str:
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%d")


def render_rfis_csv(rfis: Iterable[Rfi]) -> str:
    """Render a list of RFIs as a CSV string ready to import into
    Procore (or any RFI tracker that accepts the standard column set).
    """
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(
        [
            "Number",
            "Subject",
            "Question",
            "Suggested Answer",
            "Discipline",
            "Drawing Reference",
            "Specification Reference",
            "Status",
            "Date Initiated",
            "Date Responded",
            "Response",
            # Internal columns — Procore will ignore these on import,
            # but they let the firm's data team round-trip exports
            # back into the platform if they want to.
            "Internal RFI ID",
            "Source Finding ID",
        ]
    )
    for rfi in rfis:
        status_value = (
            rfi.status.value
            if hasattr(rfi.status, "value")
            else str(rfi.status)
        )
        writer.writerow(
            [
                f"RFI-{rfi.rfi_number:03d}",
                rfi.subject,
                rfi.question,
                rfi.suggested_response or "",
                rfi.discipline or "",
                rfi.drawing_reference or "",
                rfi.clause_reference or "",
                _STATUS_TO_PROCORE.get(status_value, status_value),
                _fmt_dt(rfi.issued_at),
                _fmt_dt(rfi.responded_at),
                rfi.response_text or "",
                rfi.id,
                rfi.issue_id or "",
            ]
        )
    return buf.getvalue()
