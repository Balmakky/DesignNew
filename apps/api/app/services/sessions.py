"""Session + password helpers for real (non-stub) auth.

Wraps three concerns:
  1. Password hashing (Argon2id — slow, memory-hard, the modern default).
  2. Session token generation, storage, and lookup. The cookie carries
     a signed bundle (user_id + token); the server stores SHA-256 of
     the token. Comparing hashes means a DB leak doesn't compromise
     active sessions.
  3. Cookie signing via itsdangerous (HMAC-SHA256 over the bundle).
     Tampering with the cookie produces a verification failure — we
     reject the request and force re-auth.

The dev-stub remains available when ``settings.auth_secret`` is empty
(local dev keeps working without changing env). When AUTH_SECRET is
set, ``current_auth`` switches to real session resolution.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AuthSession, Membership, Organization, User


# ---------------------------------------------------------------------------
# Password hashing — Argon2id with sensible defaults
# ---------------------------------------------------------------------------

# Time + memory parameters tuned for ~250–500ms per hash on modern CPUs.
# Slow enough to throttle brute-force, fast enough that login feels snappy.
_PH = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2)


def hash_password(plain: str) -> str:
    return _PH.hash(plain)


def verify_password(stored_hash: str | None, plain: str) -> bool:
    if not stored_hash:
        return False
    try:
        _PH.verify(stored_hash, plain)
        return True
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def needs_rehash(stored_hash: str) -> bool:
    """True if the stored hash should be regenerated (params drifted).

    Call this after a successful verify; rehash + persist if True so the
    user's password silently upgrades to the latest cost parameters.
    """
    try:
        return _PH.check_needs_rehash(stored_hash)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Session tokens
# ---------------------------------------------------------------------------

_COOKIE_SALT = "wh-session-v1"


def _serializer() -> URLSafeSerializer:
    """Build the signer lazily so a misconfigured AUTH_SECRET shows up
    at first-use, not at import time (lets the platform boot far enough
    to surface a useful error)."""
    if not settings.auth_secret:
        raise RuntimeError(
            "AUTH_SECRET is not set — refusing to mint sessions without "
            "a signing key. Generate one with `python -c \"import secrets; "
            "print(secrets.token_urlsafe(48))\"` and put it in your env."
        )
    return URLSafeSerializer(settings.auth_secret, salt=_COOKIE_SALT)


def _hash_token(token: str) -> str:
    """SHA-256 of the raw token. Stored in DB; raw token only ever lives
    in the cookie."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def real_auth_enabled() -> bool:
    """When True the session resolver runs; when False the dev stub
    keeps serving a hardcoded admin context (preserves local dev UX
    without forcing every contributor to set AUTH_SECRET)."""
    return bool(settings.auth_secret)


def create_session(
    db: Session,
    user: User,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> tuple[AuthSession, str]:
    """Mint a new session row and return (row, signed_cookie_value)."""
    raw_token = secrets.token_urlsafe(48)
    token_hash = _hash_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.auth_session_days)
    row = AuthSession(
        user_id=user.id,
        token_hash=token_hash,
        user_agent=(user_agent or "")[:512] or None,
        ip_address=(ip_address or "")[:64] or None,
        expires_at=expires_at,
    )
    db.add(row)
    db.flush()
    cookie_value = _serializer().dumps({"sid": row.id, "tok": raw_token})
    return row, cookie_value


def resolve_session(db: Session, cookie_value: str | None) -> Optional[AuthSession]:
    """Verify the cookie signature, look up the session row, refresh
    last_used_at, and return the row. Returns None for any validation
    failure — the caller treats that as "unauthenticated."

    Touch updates: last_used_at moves forward on every successful resolve,
    expires_at extends if it's within the rolling-window threshold (we
    never let an active user fall out of session — the browser's
    cookie expiry tracks the DB row).
    """
    if not cookie_value:
        return None
    try:
        bundle = _serializer().loads(cookie_value)
    except BadSignature:
        return None
    sid = bundle.get("sid") if isinstance(bundle, dict) else None
    raw_tok = bundle.get("tok") if isinstance(bundle, dict) else None
    if not isinstance(sid, str) or not isinstance(raw_tok, str):
        return None

    row = db.get(AuthSession, sid)
    if row is None:
        return None
    if row.revoked_at is not None:
        return None
    if row.expires_at < datetime.now(timezone.utc):
        return None
    if row.token_hash != _hash_token(raw_tok):
        return None

    # Roll the timestamps forward.
    now = datetime.now(timezone.utc)
    row.last_used_at = now
    # Extend expiry if we're within a refresh window so sessions stay
    # alive for active users.
    refresh_at = row.expires_at - timedelta(days=max(1, settings.auth_session_days // 2))
    if now > refresh_at:
        row.expires_at = now + timedelta(days=settings.auth_session_days)
    db.commit()
    return row


def revoke_session(db: Session, sid: str) -> None:
    row = db.get(AuthSession, sid)
    if row is None:
        return
    row.revoked_at = datetime.now(timezone.utc)
    db.commit()


def revoke_all_sessions_for_user(db: Session, user_id: str) -> int:
    rows = db.scalars(
        select(AuthSession).where(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
        )
    ).all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.revoked_at = now
    db.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# Self-signup helper — single source of truth for "create a new account"
# ---------------------------------------------------------------------------


class SignupError(Exception):
    """Raised by ``signup_new_user`` for human-presentable errors."""


def signup_new_user(
    db: Session,
    email: str,
    display_name: str,
    organization_name: str,
    password: str,
) -> User:
    """Create a User + their own Organization + admin Membership.

    Beta UX: every signup gets their own org. Inviting teammates to an
    existing org is a post-beta feature.
    """
    email_clean = email.strip().lower()
    if "@" not in email_clean or len(email_clean) < 5:
        raise SignupError("Enter a valid work email.")
    if len(password) < 10:
        raise SignupError("Password must be at least 10 characters.")
    if len(display_name.strip()) < 1:
        raise SignupError("Tell us your name.")

    existing = db.scalar(select(User).where(User.email == email_clean))
    if existing is not None:
        raise SignupError("An account with that email already exists.")

    org = Organization(
        name=(organization_name.strip() or display_name.strip()),
        slug=_slug_for(organization_name or display_name, email_clean),
    )
    db.add(org)
    db.flush()

    user = User(
        email=email_clean,
        display_name=display_name.strip(),
        password_hash=hash_password(password),
        is_active=True,
    )
    db.add(user)
    db.flush()

    # First user in a freshly-created org is the Owner. Subsequent
    # invitees default to Member (set by the invite flow in #146).
    from app.core.roles import ROLE_OWNER

    db.add(
        Membership(organization_id=org.id, user_id=user.id, role=ROLE_OWNER)
    )
    db.commit()
    db.refresh(user)
    return user


def _slug_for(label: str, email: str) -> str:
    """Generate a URL-safe org slug. Falls back to the email local-part
    if the label doesn't yield enough characters."""
    base = "".join(
        ch.lower() if ch.isalnum() else "-"
        for ch in (label or "")
    ).strip("-")
    while "--" in base:
        base = base.replace("--", "-")
    if len(base) < 3:
        base = email.split("@", 1)[0] or "user"
    # Append a short random suffix so collisions resolve themselves
    return f"{base[:40]}-{secrets.token_hex(3)}"
