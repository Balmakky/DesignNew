"""Auth endpoints — signup, login, logout, me.

Also keeps the dev /auth/dev-session shim so existing dev-mode tools
(seed scripts, smoke tests) keep working.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_auth
from app.core.config import settings
from app.db.session import get_db
from app.models import Membership, User
from app.schemas import DevSessionRead
from app.services import audit
from app.services.auth import AuthContext
from app.services.email import get_email_service
from app.services.sessions import (
    SignupError,
    create_session,
    needs_rehash,
    real_auth_enabled,
    resolve_session,
    revoke_session,
    signup_new_user,
    verify_password,
    hash_password,
)
from app.services.tokens import (
    TokenError,
    consume_reset_token,
    consume_verify_token,
    make_reset_token,
    make_verify_token,
    password_hash_matches,
)

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class SignupRequest(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    password: str = Field(min_length=10, max_length=200)
    display_name: str = Field(min_length=1, max_length=200)
    organization_name: str = Field(default="", max_length=200)


class LoginRequest(BaseModel):
    email: str
    password: str


class MeResponse(BaseModel):
    user_id: str
    email: str
    display_name: str
    organization_id: str
    organization_name: str
    # "owner" | "member" — drives client-side hide-vs-disable for
    # Owner-only UI affordances (project create, KB write, member
    # management). Server enforces too — this is just so we don't
    # render dead buttons.
    role: str = "member"


# ---------------------------------------------------------------------------
# Cookie helper
# ---------------------------------------------------------------------------


def _set_session_cookie(response: Response, value: str) -> None:
    response.set_cookie(
        settings.auth_cookie_name,
        value,
        max_age=60 * 60 * 24 * settings.auth_session_days,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        settings.auth_cookie_name,
        path="/",
        secure=settings.auth_cookie_secure,
        httponly=True,
        samesite="lax",
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("/signup", status_code=201)
def signup(
    payload: SignupRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    if not real_auth_enabled():
        raise HTTPException(
            status_code=503,
            detail=(
                "Real auth isn't enabled on this deployment "
                "(set AUTH_SECRET in the env)."
            ),
        )
    try:
        user = signup_new_user(
            db,
            email=payload.email,
            display_name=payload.display_name,
            organization_name=payload.organization_name,
            password=payload.password,
        )
    except SignupError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Send the verification email. Failures here are non-fatal — the
    # account is created and the user is logged in regardless; they
    # can re-request verification later.
    try:
        token = make_verify_token(user.id)
        link = f"{settings.public_app_url.rstrip('/')}/verify?token={token}"
        get_email_service().send_verification(
            to=user.email, name=user.display_name, link=link
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Failed to send verification email for new user %s", user.id
        )

    _, cookie_value = create_session(
        db,
        user,
        user_agent=request.headers.get("user-agent"),
        ip_address=_client_ip(request),
    )
    body = _me_payload(db, user)
    # Audit — first signup is the bootstrap of the entire org.
    if body.organization_id:
        audit.record(
            db,
            organization_id=body.organization_id,
            actor_user_id=user.id,
            event_type="user.signup",
            entity_type="user",
            entity_id=user.id,
            payload={"email": user.email},
        )
        db.commit()
    # Build the response explicitly so Set-Cookie attaches to the
    # actual outbound response (the parameter-Response injection
    # pattern can be flaky when proxied through Next.js rewrites).
    response = JSONResponse(content=body.model_dump(), status_code=201)
    _set_session_cookie(response, cookie_value)
    return response


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    if not real_auth_enabled():
        raise HTTPException(
            status_code=503,
            detail="Real auth isn't enabled on this deployment.",
        )
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    # Constant-ish-time password check — even if the user doesn't exist
    # we still hash a dummy string so timing doesn't leak whether the
    # email is registered.
    if user is None or not user.is_active:
        verify_password("$argon2id$v=19$m=65536,t=3,p=2$0000000000000000$dummy", payload.password)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not verify_password(user.password_hash, payload.password):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    # Silently upgrade hash if Argon2 params have evolved
    if user.password_hash and needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)
        db.commit()

    _, cookie_value = create_session(
        db,
        user,
        user_agent=request.headers.get("user-agent"),
        ip_address=_client_ip(request),
    )
    body = _me_payload(db, user)
    if body.organization_id:
        audit.record(
            db,
            organization_id=body.organization_id,
            actor_user_id=user.id,
            event_type="user.login",
            entity_type="user",
            entity_id=user.id,
            payload={},
        )
        db.commit()
    response = JSONResponse(content=body.model_dump(), status_code=200)
    _set_session_cookie(response, cookie_value)
    return response


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Response:
    cookie_value = request.cookies.get(settings.auth_cookie_name)
    session = resolve_session(db, cookie_value)
    if session is not None:
        revoke_session(db, session.id)
    _clear_session_cookie(response)
    return Response(status_code=204)


@router.get("/me", response_model=MeResponse)
def me(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
) -> MeResponse:
    return _me_payload(db, auth.user)


# Keep the dev session endpoint for backward compat with smoke scripts.
@router.get("/dev-session", response_model=DevSessionRead)
def dev_session(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
) -> DevSessionRead:
    return DevSessionRead(user=auth.user, organization=auth.organization)


# ---------------------------------------------------------------------------
# Email verification + password reset
# ---------------------------------------------------------------------------


class VerifyRequest(BaseModel):
    token: str


@router.post("/verify-email", status_code=204)
def verify_email(
    payload: VerifyRequest,
    db: Session = Depends(get_db),
) -> Response:
    """Consume a verification token and mark the user's email verified.
    Idempotent — re-clicking the link on an already-verified account
    is a no-op (still 204)."""
    if not real_auth_enabled():
        raise HTTPException(status_code=503, detail="Real auth not enabled.")
    try:
        user_id = consume_verify_token(payload.token)
    except TokenError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=400, detail="This link is invalid.")
    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(timezone.utc).replace(
            tzinfo=None
        )
        db.commit()
    return Response(status_code=204)


@router.post("/resend-verification", status_code=204)
def resend_verification(
    auth: AuthContext = Depends(current_auth),
    db: Session = Depends(get_db),
) -> Response:
    """Re-send the verification email to the currently signed-in user."""
    if auth.user.email_verified_at is not None:
        return Response(status_code=204)
    try:
        token = make_verify_token(auth.user.id)
        link = f"{settings.public_app_url.rstrip('/')}/verify?token={token}"
        get_email_service().send_verification(
            to=auth.user.email, name=auth.user.display_name, link=link
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Failed to send verification email to %s", auth.user.id
        )
    return Response(status_code=204)


class ForgotPasswordRequest(BaseModel):
    email: str


@router.post("/forgot-password", status_code=204)
def forgot_password(
    payload: ForgotPasswordRequest,
    db: Session = Depends(get_db),
) -> Response:
    """Send a password-reset email if the address matches an account.

    Always returns 204 — never reveals whether the email is registered.
    Email enumeration via this endpoint is a small but standard
    information leak; the constant 204 closes it.
    """
    if not real_auth_enabled():
        raise HTTPException(status_code=503, detail="Real auth not enabled.")
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is not None and user.is_active:
        try:
            token = make_reset_token(user.id, user.password_hash)
            link = (
                f"{settings.public_app_url.rstrip('/')}/reset?token={token}"
            )
            get_email_service().send_password_reset(
                to=user.email, name=user.display_name, link=link
            )
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "Failed to send password-reset email to %s", user.id
            )
    return Response(status_code=204)


class ResetPasswordRequest(BaseModel):
    token: str
    password: str = Field(min_length=10, max_length=200)


@router.post("/reset-password")
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Consume a reset token, set the new password, and create a fresh
    session (so the user can carry on without a separate login)."""
    if not real_auth_enabled():
        raise HTTPException(status_code=503, detail="Real auth not enabled.")
    try:
        user_id, hash_marker = consume_reset_token(payload.token)
    except TokenError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=400, detail="This link is invalid.")
    # Bind to the *current* hash — if the user already reset since
    # the email went out, this token is dead.
    if not password_hash_matches(hash_marker, user.password_hash):
        raise HTTPException(
            status_code=400,
            detail="This link has already been used.",
        )
    user.password_hash = hash_password(payload.password)
    # A reset implies "I lost control of the previous credential" —
    # revoke every existing session for safety.
    from app.services.sessions import revoke_all_sessions_for_user

    revoke_all_sessions_for_user(db, user.id)
    db.commit()
    db.refresh(user)
    _, cookie_value = create_session(
        db,
        user,
        user_agent=request.headers.get("user-agent"),
        ip_address=_client_ip(request),
    )
    body = _me_payload(db, user)
    response = JSONResponse(content=body.model_dump(), status_code=200)
    _set_session_cookie(response, cookie_value)
    return response


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _me_payload(db: Session, user: User) -> MeResponse:
    """Build a MeResponse from a User row (looks up their first org)."""
    from app.core.roles import ROLE_MEMBER
    from app.models import Membership, Organization

    membership = db.scalar(
        select(Membership).where(Membership.user_id == user.id).limit(1)
    )
    org = (
        db.get(Organization, membership.organization_id) if membership else None
    )
    return MeResponse(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        organization_id=(org.id if org else ""),
        organization_name=(org.name if org else ""),
        role=(membership.role if membership else ROLE_MEMBER),
    )


def _client_ip(request: Request) -> str | None:
    """Extract the client IP, respecting standard proxy headers."""
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else None
