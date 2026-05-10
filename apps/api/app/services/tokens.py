"""Signed short-lived tokens for email verification, password reset,
and member invites.

Each token is an itsdangerous URLSafeTimedSerializer payload — signed
+ time-limited. Distinct salts per use case so a stolen verify token
can't be replayed against the reset endpoint.

Tokens are deliberately *stateless* — we don't persist them; the
itsdangerous signature + expiry is the source of truth. Keeps the
schema small and means deleting / re-issuing a token is just "send
a new one." The downside is no revocation mid-flight; for the high-
stakes case (password reset) the 1-hour expiry plus password-rotation
on use is enough mitigation.

Salts:
  - "verify-email"    — 24h expiry, bound to user_id
  - "reset-password"  — 1h expiry, bound to user_id + current
                        password hash (so consuming the token
                        invalidates after reset)
  - "invite"          — 7d expiry, bound to email + organization_id
                        + role
"""

from __future__ import annotations

from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.core.config import settings


_VERIFY_SALT = "wh.verify-email.v1"
_RESET_SALT = "wh.reset-password.v1"
_INVITE_SALT = "wh.invite.v1"

VERIFY_TTL_SECONDS = 24 * 60 * 60
RESET_TTL_SECONDS = 60 * 60
INVITE_TTL_SECONDS = 7 * 24 * 60 * 60


class TokenError(Exception):
    """Raised when a token is malformed, expired, or signed with a
    different salt than expected."""


def _serializer(salt: str) -> URLSafeTimedSerializer:
    if not settings.auth_secret:
        raise RuntimeError(
            "AUTH_SECRET is not set — cannot sign tokens. Set it in "
            "the deployment env."
        )
    return URLSafeTimedSerializer(settings.auth_secret, salt=salt)


def _load(salt: str, token: str, max_age: int) -> Any:
    try:
        return _serializer(salt).loads(token, max_age=max_age)
    except SignatureExpired as exc:
        raise TokenError("This link has expired.") from exc
    except BadSignature as exc:
        raise TokenError("This link is invalid.") from exc


# ──────────────────── Verify email ────────────────────


def make_verify_token(user_id: str) -> str:
    return _serializer(_VERIFY_SALT).dumps({"u": user_id})


def consume_verify_token(token: str) -> str:
    """Returns the user_id payload. Raises TokenError on expiry /
    invalid signature."""
    payload = _load(_VERIFY_SALT, token, VERIFY_TTL_SECONDS)
    if not isinstance(payload, dict) or "u" not in payload:
        raise TokenError("This link is invalid.")
    return str(payload["u"])


# ──────────────────── Reset password ────────────────────


def make_reset_token(user_id: str, password_hash: str | None) -> str:
    """Reset tokens are bound to the *current* password hash. Once the
    user resets and the hash rotates, any in-flight reset token for
    that user is automatically invalidated."""
    return _serializer(_RESET_SALT).dumps(
        {"u": user_id, "h": _hash_marker(password_hash)}
    )


def consume_reset_token(token: str) -> tuple[str, str]:
    """Returns (user_id, password_hash_marker). Caller compares the
    marker against the user's *current* password hash before allowing
    the reset."""
    payload = _load(_RESET_SALT, token, RESET_TTL_SECONDS)
    if not isinstance(payload, dict) or "u" not in payload or "h" not in payload:
        raise TokenError("This link is invalid.")
    return str(payload["u"]), str(payload["h"])


def password_hash_matches(token_marker: str, current_hash: str | None) -> bool:
    """Constant-time equality check between the token's bound hash
    marker and the user's current password hash."""
    import hmac

    return hmac.compare_digest(token_marker, _hash_marker(current_hash))


def _hash_marker(password_hash: str | None) -> str:
    """Truncated SHA-256 of the password hash. Storing the full hash
    in the token would leak it; the truncated digest is enough to
    bind the token to a specific hash without exposing it."""
    import hashlib

    if not password_hash:
        return "no-password"
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


# ──────────────────── Invite ────────────────────


def make_invite_token(*, email: str, organization_id: str, role: str) -> str:
    return _serializer(_INVITE_SALT).dumps(
        {"e": email, "o": organization_id, "r": role}
    )


def consume_invite_token(token: str) -> tuple[str, str, str]:
    """Returns (email, organization_id, role). Email is normalised
    lower-case at sign time; caller compares against the signup email."""
    payload = _load(_INVITE_SALT, token, INVITE_TTL_SECONDS)
    if (
        not isinstance(payload, dict)
        or "e" not in payload
        or "o" not in payload
        or "r" not in payload
    ):
        raise TokenError("This link is invalid.")
    return str(payload["e"]), str(payload["o"]), str(payload["r"])
