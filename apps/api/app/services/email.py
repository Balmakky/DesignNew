"""Transactional email service.

Single abstraction over Resend so call sites don't depend on the
provider. Drop in Postmark / SendGrid / SES later by swapping the
``_send_via_resend`` implementation; nothing else has to change.

Behavior:
  - ``RESEND_API_KEY`` set     → real send via Resend's HTTP API
  - ``RESEND_API_KEY`` empty   → "log only" mode. Email body + recipient
                                 written to the api logs at INFO level.
                                 Sufficient for local dev so contributors
                                 don't need a Resend account; explicitly
                                 unsafe in production (set the key).

All templates take a small structured context dict and render plain
text + HTML in one place. Plain text body is required; HTML is the
fallback for clients that prefer it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    text: str
    html: str | None = None


class EmailService:
    """Transactional email surface — call sites use this, not Resend
    directly. Construct with ``EmailService()`` and call ``send`` /
    ``send_invite`` / ``send_verification`` / ``send_password_reset``.
    """

    def __init__(self) -> None:
        self.api_key = settings.resend_api_key
        self.from_address = settings.email_from_address
        self.reply_to = settings.email_reply_to or None

    @property
    def is_live(self) -> bool:
        """True when we have a Resend key — i.e. emails actually go
        over the wire. False in dev / when not configured."""
        return bool(self.api_key)

    # ──────────────────── Core send ────────────────────

    def send(self, msg: EmailMessage) -> None:
        if not self.is_live:
            # Log-only mode. Write the full body so dev contributors
            # can copy the link out of the api logs.
            logger.info(
                "[email:log-only] to=%s subject=%s\n--- text ---\n%s\n",
                msg.to,
                msg.subject,
                msg.text,
            )
            return
        try:
            self._send_via_resend(msg)
        except Exception:
            logger.exception(
                "Failed to send email via Resend (to=%s subject=%s); "
                "the underlying flow continues — caller treats email "
                "send failures as non-fatal.",
                msg.to,
                msg.subject,
            )

    def _send_via_resend(self, msg: EmailMessage) -> None:
        payload: dict[str, Any] = {
            "from": self.from_address,
            "to": [msg.to],
            "subject": msg.subject,
            "text": msg.text,
        }
        if msg.html:
            payload["html"] = msg.html
        if self.reply_to:
            payload["reply_to"] = self.reply_to
        with httpx.Client(timeout=10.0) as client:
            r = client.post(
                "https://api.resend.com/emails",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            r.raise_for_status()

    # ──────────────────── Templates ────────────────────

    def send_verification(self, *, to: str, name: str, link: str) -> None:
        text = (
            f"Hi {name},\n\n"
            "Welcome to WhiteHelmet AI Design Analysis.\n\n"
            "Click the link below to verify your email and finish setting up "
            "your account:\n\n"
            f"  {link}\n\n"
            "This link expires in 24 hours. If you didn't create this "
            "account, you can ignore this email.\n\n"
            "— The WhiteHelmet team"
        )
        html = _basic_html(
            heading="Verify your email",
            body=(
                f"Hi {name},<br><br>"
                "Welcome to <b>WhiteHelmet AI Design Analysis</b>.<br><br>"
                "Click the button below to verify your email and finish "
                "setting up your account."
            ),
            cta_label="Verify email",
            cta_url=link,
            footer=(
                "This link expires in 24 hours. If you didn't create "
                "this account, you can ignore this email."
            ),
        )
        self.send(
            EmailMessage(
                to=to,
                subject="Verify your WhiteHelmet AI account",
                text=text,
                html=html,
            )
        )

    def send_password_reset(self, *, to: str, name: str, link: str) -> None:
        text = (
            f"Hi {name},\n\n"
            "Someone (hopefully you) asked to reset the password on your "
            "WhiteHelmet AI account. Click the link below to choose a new "
            "password:\n\n"
            f"  {link}\n\n"
            "This link expires in 1 hour. If you didn't request this, you "
            "can ignore this email — your password won't change.\n\n"
            "— The WhiteHelmet team"
        )
        html = _basic_html(
            heading="Reset your password",
            body=(
                f"Hi {name},<br><br>"
                "Someone (hopefully you) asked to reset the password on "
                "your WhiteHelmet AI account."
            ),
            cta_label="Choose a new password",
            cta_url=link,
            footer=(
                "This link expires in 1 hour. If you didn't request "
                "this, you can ignore this email — your password "
                "won't change."
            ),
        )
        self.send(
            EmailMessage(
                to=to,
                subject="Reset your WhiteHelmet AI password",
                text=text,
                html=html,
            )
        )

    def send_invite(
        self,
        *,
        to: str,
        inviter_name: str,
        org_name: str,
        link: str,
    ) -> None:
        text = (
            f"Hi,\n\n"
            f"{inviter_name} invited you to join {org_name} on WhiteHelmet AI "
            "Design Analysis — an AI-led code review platform.\n\n"
            "Click the link below to accept the invite and set up your "
            "account:\n\n"
            f"  {link}\n\n"
            "This invite expires in 7 days.\n\n"
            "— The WhiteHelmet team"
        )
        html = _basic_html(
            heading=f"Join {org_name} on WhiteHelmet AI",
            body=(
                f"<b>{inviter_name}</b> invited you to join "
                f"<b>{org_name}</b> on WhiteHelmet AI Design Analysis — "
                "an AI-led code review platform."
            ),
            cta_label="Accept invite",
            cta_url=link,
            footer="This invite expires in 7 days.",
        )
        self.send(
            EmailMessage(
                to=to,
                subject=f"You're invited to join {org_name} on WhiteHelmet AI",
                text=text,
                html=html,
            )
        )


def _basic_html(
    *,
    heading: str,
    body: str,
    cta_label: str,
    cta_url: str,
    footer: str,
) -> str:
    """Minimal email-safe HTML. Inline styles only — most email
    clients strip or downgrade <style> tags. Tested visually against
    Gmail web, Apple Mail, Outlook 365."""
    return f"""<!DOCTYPE html>
<html><body style="margin:0;padding:0;background:#f7f7f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Inter,Roboto,sans-serif;color:#0c0c0e;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f7f7f9;padding:32px 16px;">
    <tr><td align="center">
      <table role="presentation" width="560" cellpadding="0" cellspacing="0" style="background:#ffffff;border:1px solid #e6ebec;border-radius:12px;padding:32px;max-width:560px;">
        <tr><td>
          <h1 style="margin:0 0 16px;font-size:20px;font-weight:600;line-height:1.3;color:#0c0c0e;">{heading}</h1>
          <p style="margin:0 0 24px;font-size:14px;line-height:1.6;color:#0c0c0e;">{body}</p>
          <p style="margin:0 0 24px;">
            <a href="{cta_url}" style="display:inline-block;background:#5234bc;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;padding:10px 18px;border-radius:6px;">{cta_label}</a>
          </p>
          <p style="margin:0 0 16px;font-size:12px;line-height:1.6;color:#666;">If the button doesn't work, copy and paste this URL into your browser:<br><a href="{cta_url}" style="color:#5234bc;word-break:break-all;">{cta_url}</a></p>
          <hr style="border:none;border-top:1px solid #eef1f2;margin:24px 0;"/>
          <p style="margin:0;font-size:12px;color:#888;">{footer}</p>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body></html>"""


def get_email_service() -> EmailService:
    """Module-level convenience — call sites use this."""
    return EmailService()
