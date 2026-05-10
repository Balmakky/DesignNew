"""FastAPI dependencies — auth resolution + RBAC gates.

When ``AUTH_SECRET`` is set we resolve a real session from the cookie.
When it's not, we fall back to the dev stub so local development doesn't
need to change. This single switch is the boundary between "demo mode"
and "real users."

RBAC enforcement happens via two FastAPI dependencies:

  current_auth   — resolves the request principal (User + Org + role).
                   Use on any endpoint that needs an authenticated
                   caller.
  require_owner  — wraps current_auth and raises 403 if the caller
                   isn't an Owner of their org. Use on endpoints that
                   mutate org-shared resources (project create/edit/
                   delete, KB folder/document writes, member
                   management).
"""

from __future__ import annotations

from collections.abc import Generator

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models import Membership, Organization, User
from app.services.auth import AuthContext, get_or_create_dev_context
from app.services.sessions import real_auth_enabled, resolve_session


def current_auth(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthContext:
    if not real_auth_enabled():
        return get_or_create_dev_context(db)

    cookie_value = request.cookies.get(settings.auth_cookie_name)
    session = resolve_session(db, cookie_value)
    if session is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Account inactive or removed")

    # Resolve the user's primary org membership. Multi-org support
    # beyond "one user → one org" is a post-beta feature; until then
    # we take the first membership by created_at.
    membership = db.scalar(
        select(Membership)
        .where(Membership.user_id == user.id)
        .order_by(Membership.created_at.asc())
        .limit(1)
    )
    if membership is None:
        raise HTTPException(
            status_code=403,
            detail="No organization membership for this user",
        )
    org = db.get(Organization, membership.organization_id)
    if org is None:
        raise HTTPException(
            status_code=500, detail="Organization missing for membership"
        )
    return AuthContext(user=user, organization=org, role=membership.role)


def require_owner(
    auth: AuthContext = Depends(current_auth),
) -> AuthContext:
    """Endpoint guard for Owner-only operations.

    Raises 403 if the caller is a Member. Use on every project
    mutation endpoint, every KB write endpoint, and the member-
    management surface.
    """
    if not auth.is_owner:
        raise HTTPException(
            status_code=403,
            detail="Owner role required for this action.",
        )
    return auth


DbSession = Generator[Session, None, None]
