"""Auth context + dev-stub bootstrap.

The dev stub creates a single Organization + User + Membership the
first time the dev container boots, so contributors can hit the API
without configuring AUTH_SECRET. The dev stub user is always an Owner
so dev-mode can exercise every endpoint, including admin-gated ones.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.roles import ROLE_OWNER
from app.models import Membership, Organization, User


@dataclass(frozen=True)
class AuthContext:
    """Resolved request principal — passed by `current_auth` to every
    org-scoped endpoint. Carries the Membership role so endpoints can
    enforce Owner-only mutations without re-querying the DB."""

    user: User
    organization: Organization
    role: str

    @property
    def is_owner(self) -> bool:
        return self.role == ROLE_OWNER


def get_or_create_dev_context(db: Session) -> AuthContext:
    org = db.scalar(select(Organization).where(Organization.slug == "local-dev"))
    if org is None:
        org = Organization(name="Local Development", slug="local-dev")
        db.add(org)
        db.flush()

    user = db.scalar(select(User).where(User.email == settings.dev_auth_email))
    if user is None:
        user = User(email=settings.dev_auth_email, display_name=settings.dev_auth_name)
        db.add(user)
        db.flush()

    membership = db.scalar(
        select(Membership).where(
            Membership.organization_id == org.id,
            Membership.user_id == user.id,
        )
    )
    if membership is None:
        membership = Membership(
            organization_id=org.id, user_id=user.id, role=ROLE_OWNER
        )
        db.add(membership)
    db.commit()
    db.refresh(org)
    db.refresh(user)
    return AuthContext(user=user, organization=org, role=membership.role)
