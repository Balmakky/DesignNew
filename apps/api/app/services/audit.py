"""Audit log writer — wraps the AuditEvent model.

Single entry point so call sites don't have to remember the column
names. Failures are non-fatal — auditing should never break the
underlying business action.

Event type vocabulary (free-form strings, but keep stable for
queryability):
  user.signup, user.login, user.logout, user.password_reset
  org.member.invited, org.member.invite_revoked, org.member.invite_accepted
  org.member.role_changed, org.member.removed
  project.created, project.deleted
  rfi.generated, rfi.issued
  submission.reassigned
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditEvent

logger = logging.getLogger(__name__)


def record(
    db: Session,
    *,
    organization_id: str,
    actor_user_id: str | None,
    event_type: str,
    entity_type: str,
    entity_id: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Persist one audit row. Caller is responsible for db.commit().

    Failures swallow + log, never raise — auditing should never break
    the underlying business action."""
    try:
        ev = AuditEvent(
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            payload=payload or {},
        )
        db.add(ev)
    except Exception:
        logger.exception(
            "Failed to write audit event %s for entity %s/%s",
            event_type,
            entity_type,
            entity_id,
        )
