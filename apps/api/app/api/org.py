"""Org members + invites endpoints.

Surface:
  GET    /api/org/members            — list (any member)
  PATCH  /api/org/members/{id}       — change role (owner only)
  DELETE /api/org/members/{id}       — remove from org (owner only)
  GET    /api/org/invites            — list pending (owner only)
  POST   /api/org/invites            — send invite (owner only)
  DELETE /api/org/invites/{id}       — revoke (owner only)
  POST   /api/org/invites/accept     — consume token, create membership

Last-Owner safeguard: the only Owner can't be demoted or removed.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.api.deps import current_auth, require_owner
from app.core.config import settings
from app.core.roles import ALL_ROLES, ROLE_MEMBER, ROLE_OWNER
from app.db.session import get_db
from app.models import Invite, Membership, Organization, User
from app.services import audit
from app.services.auth import AuthContext
from app.services.email import get_email_service
from app.services.sessions import (
    create_session,
    hash_password,
)
from app.services.tokens import (
    TokenError,
    consume_invite_token,
    make_invite_token,
)

router = APIRouter(prefix="/org", tags=["org"])


# ──────────────────── Schemas ────────────────────


class MemberRead(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: str
    created_at: datetime


class RoleChangeRequest(BaseModel):
    role: str


class InviteCreate(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    role: str = ROLE_MEMBER


class InviteRead(BaseModel):
    id: str
    email: str
    role: str
    invited_by_id: str | None = None
    invited_by_name: str | None = None
    created_at: datetime
    accepted_at: datetime | None = None
    revoked_at: datetime | None = None


class InviteAcceptRequest(BaseModel):
    token: str
    # Used when the recipient is creating a brand-new account. Ignored
    # if a user with this invite's email already exists.
    display_name: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=200)


# ──────────────────── Helpers ────────────────────


def _last_owner_check(db: Session, org_id: str, user_id: str) -> None:
    """Block the only Owner of an org from being demoted / removed."""
    n = db.scalar(
        select(func.count(Membership.id)).where(
            Membership.organization_id == org_id,
            Membership.role == ROLE_OWNER,
        )
    )
    if (n or 0) <= 1:
        # The user we're about to mutate IS that last Owner only if
        # their current row matches — otherwise they're a Member and
        # the count is one Owner who isn't them.
        target = db.scalar(
            select(Membership).where(
                Membership.organization_id == org_id,
                Membership.user_id == user_id,
            )
        )
        if target is not None and target.role == ROLE_OWNER:
            raise HTTPException(
                status_code=400,
                detail=(
                    "This is the only Owner left in the organization. "
                    "Promote another member to Owner first."
                ),
            )


# ──────────────────── Members ────────────────────


@router.get("/members", response_model=list[MemberRead])
def list_members(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
):
    """Visible to every org member — Members need to know who else is
    in the org for collaboration context. Doesn't expose anything
    Members don't already see when they collaborate."""
    rows = db.execute(
        select(Membership, User)
        .join(User, Membership.user_id == User.id)
        .where(Membership.organization_id == auth.organization.id)
        .order_by(User.display_name.asc())
    ).all()
    return [
        MemberRead(
            user_id=u.id,
            email=u.email,
            display_name=u.display_name,
            role=m.role,
            created_at=m.created_at,
        )
        for (m, u) in rows
    ]


@router.patch("/members/{user_id}", response_model=MemberRead)
def update_member_role(
    user_id: str,
    payload: RoleChangeRequest,
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    if payload.role not in ALL_ROLES:
        raise HTTPException(status_code=400, detail="Unknown role")
    membership = db.scalar(
        select(Membership).where(
            Membership.organization_id == auth.organization.id,
            Membership.user_id == user_id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Member not found")

    # Last-Owner check applies only when DEMOTING the only Owner.
    if (
        membership.role == ROLE_OWNER
        and payload.role != ROLE_OWNER
    ):
        _last_owner_check(db, auth.organization.id, user_id)

    old_role = membership.role
    membership.role = payload.role
    audit.record(
        db,
        organization_id=auth.organization.id,
        actor_user_id=auth.user.id,
        event_type="org.member.role_changed",
        entity_type="membership",
        entity_id=membership.id,
        payload={
            "user_id": user_id,
            "from_role": old_role,
            "to_role": payload.role,
        },
    )
    db.commit()
    db.refresh(membership)
    user = db.get(User, user_id)
    return MemberRead(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=membership.role,
        created_at=membership.created_at,
    )


@router.delete("/members/{user_id}", status_code=204)
def remove_member(
    user_id: str,
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    if user_id == auth.user.id:
        raise HTTPException(
            status_code=400,
            detail="You can't remove yourself. Promote another Owner and ask them to do it.",
        )
    membership = db.scalar(
        select(Membership).where(
            Membership.organization_id == auth.organization.id,
            Membership.user_id == user_id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Member not found")
    if membership.role == ROLE_OWNER:
        _last_owner_check(db, auth.organization.id, user_id)
    db.delete(membership)
    audit.record(
        db,
        organization_id=auth.organization.id,
        actor_user_id=auth.user.id,
        event_type="org.member.removed",
        entity_type="membership",
        entity_id=membership.id,
        payload={"user_id": user_id, "role": membership.role},
    )
    db.commit()
    return None


# ──────────────────── Invites ────────────────────


def _serialise_invite(invite: Invite, inviter: User | None) -> InviteRead:
    return InviteRead(
        id=invite.id,
        email=invite.email,
        role=invite.role,
        invited_by_id=invite.invited_by_id,
        invited_by_name=(inviter.display_name if inviter else None),
        created_at=invite.created_at,
        accepted_at=invite.accepted_at,
        revoked_at=invite.revoked_at,
    )


@router.get("/invites", response_model=list[InviteRead])
def list_invites(
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Pending invites only — accepted ones are kept on the row for
    audit but hidden from the management tray (they're now Members)."""
    rows = db.execute(
        select(Invite, User)
        .outerjoin(User, Invite.invited_by_id == User.id)
        .where(
            Invite.organization_id == auth.organization.id,
            Invite.accepted_at.is_(None),
            Invite.revoked_at.is_(None),
        )
        .order_by(Invite.created_at.desc())
    ).all()
    return [_serialise_invite(i, u) for (i, u) in rows]


@router.post("/invites", response_model=InviteRead, status_code=201)
def create_invite(
    payload: InviteCreate,
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    if payload.role not in ALL_ROLES:
        raise HTTPException(status_code=400, detail="Unknown role")
    email = payload.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Enter a valid email.")

    # If a Membership already exists for this email in the org, refuse.
    existing_user = db.scalar(select(User).where(User.email == email))
    if existing_user is not None:
        clash = db.scalar(
            select(Membership).where(
                Membership.organization_id == auth.organization.id,
                Membership.user_id == existing_user.id,
            )
        )
        if clash is not None:
            raise HTTPException(
                status_code=400,
                detail="That person is already a member of this organization.",
            )

    # If a pending invite already exists for this email, recycle it
    # rather than creating a duplicate.
    pending = db.scalar(
        select(Invite).where(
            Invite.organization_id == auth.organization.id,
            Invite.email == email,
            Invite.accepted_at.is_(None),
            Invite.revoked_at.is_(None),
        )
    )
    if pending is not None:
        invite = pending
        # Refresh role + inviter on resend.
        invite.role = payload.role
        invite.invited_by_id = auth.user.id
    else:
        invite = Invite(
            organization_id=auth.organization.id,
            email=email,
            role=payload.role,
            invited_by_id=auth.user.id,
        )
        db.add(invite)
        db.flush()

    # Send the email with a freshly-signed token. Token carries
    # email + org + role; the DB row is the revoke handle.
    try:
        token = make_invite_token(
            email=email,
            organization_id=auth.organization.id,
            role=payload.role,
        )
        link = (
            f"{settings.public_app_url.rstrip('/')}/accept-invite?token={token}"
        )
        get_email_service().send_invite(
            to=email,
            inviter_name=auth.user.display_name,
            org_name=auth.organization.name,
            link=link,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Failed to send invite email to %s", email
        )

    audit.record(
        db,
        organization_id=auth.organization.id,
        actor_user_id=auth.user.id,
        event_type="org.member.invited",
        entity_type="invite",
        entity_id=invite.id,
        payload={"email": email, "role": payload.role},
    )
    db.commit()
    db.refresh(invite)
    return _serialise_invite(invite, auth.user)


@router.delete("/invites/{invite_id}", status_code=204)
def revoke_invite(
    invite_id: str,
    auth: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
):
    invite = db.scalar(
        select(Invite).where(
            Invite.id == invite_id,
            Invite.organization_id == auth.organization.id,
        )
    )
    if invite is None:
        raise HTTPException(status_code=404, detail="Invite not found")
    if invite.accepted_at is not None:
        raise HTTPException(
            status_code=400,
            detail="That invite was already accepted — remove the member instead.",
        )
    invite.revoked_at = datetime.utcnow()
    audit.record(
        db,
        organization_id=auth.organization.id,
        actor_user_id=auth.user.id,
        event_type="org.member.invite_revoked",
        entity_type="invite",
        entity_id=invite.id,
        payload={"email": invite.email},
    )
    db.commit()
    return None


# ──────────────────── Accept invite ────────────────────


# Public accept endpoint — no auth required; the signed token IS the
# auth. Mounted at /api/auth/accept-invite (not /api/org) so a logged-
# out user hitting it doesn't get tripped up by the org auth check.
public_router = APIRouter(tags=["org"])


def _set_session_cookie(response, value: str) -> None:
    response.set_cookie(
        settings.auth_cookie_name,
        value,
        max_age=60 * 60 * 24 * settings.auth_session_days,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path="/",
    )


@public_router.post("/auth/accept-invite")
def accept_invite(
    payload: InviteAcceptRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    try:
        email, org_id, role = consume_invite_token(payload.token)
    except TokenError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    org = db.get(Organization, org_id)
    if org is None:
        raise HTTPException(status_code=400, detail="Organization no longer exists.")

    invite = db.scalar(
        select(Invite).where(
            Invite.organization_id == org_id,
            Invite.email == email,
            Invite.accepted_at.is_(None),
        )
    )
    if invite is None:
        raise HTTPException(
            status_code=400,
            detail="This invite has already been used or revoked.",
        )
    if invite.revoked_at is not None:
        raise HTTPException(
            status_code=400, detail="This invite has been revoked."
        )

    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        # New account flow — caller must have provided display_name + password.
        if not payload.display_name.strip() or len(payload.password) < 10:
            raise HTTPException(
                status_code=400,
                detail="To create the account, send display_name and a 10+ char password.",
            )
        user = User(
            email=email,
            display_name=payload.display_name.strip(),
            password_hash=hash_password(payload.password),
            is_active=True,
        )
        # Email is implicitly verified — the recipient proved control
        # of the inbox by clicking the invite link.
        user.email_verified_at = datetime.utcnow()
        db.add(user)
        db.flush()

    # Existing or new user — attach Membership.
    existing_mem = db.scalar(
        select(Membership).where(
            Membership.organization_id == org_id,
            Membership.user_id == user.id,
        )
    )
    if existing_mem is None:
        db.add(
            Membership(
                organization_id=org_id, user_id=user.id, role=role
            )
        )
    invite.accepted_at = datetime.utcnow()

    audit.record(
        db,
        organization_id=org_id,
        actor_user_id=user.id,
        event_type="org.member.invite_accepted",
        entity_type="invite",
        entity_id=invite.id,
        payload={"email": email, "role": role},
    )

    _, cookie_value = create_session(
        db,
        user,
        user_agent=request.headers.get("user-agent"),
        ip_address=request.client.host if request.client else None,
    )
    db.commit()

    response = JSONResponse(
        content={
            "user_id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "organization_id": org.id,
            "organization_name": org.name,
            "role": role,
        },
        status_code=200,
    )
    _set_session_cookie(response, cookie_value)
    return response
