"""Gmail notifier — sends approval emails via Gmail SMTP using an App Password.

## Operator setup (5 min)

1. Enable 2-Step Verification on the Google account that owns ``portfolio.yaml.owner``.
2. Generate a Gmail App Password at https://myaccount.google.com/apppasswords
   (label it "minions").
3. Store the 16-char password in either:
     - ``MINIONS_SECRET_GMAIL_APP_PASSWORD`` env var (local dev), or
     - AWS Secrets Manager: ``minions/gmail-app-password`` (production)
4. Switch the notifier on: ``export MINIONS_NOTIFIER=gmail``
5. Verify: ``minions notify-test`` — sends a test email to the owner.

App Passwords work even when 2FA is on, and they don't require a GCP
project / OAuth consent screen / token refresh dance. We can swap in OAuth
later by replacing this class — the ``Notifier`` Protocol surface stays
identical.

Magic-link approval URLs are documented in the email body but not yet
clickable — they'd need a webhook receiver (Phase 1.7 runtime). For now the
email shows the exact CLI command to copy/paste.
"""

from __future__ import annotations

import logging
import os
import smtplib
from collections.abc import Callable
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from urllib.parse import urlencode

from minions.approval.tokens import sign
from minions.models.decision import Decision

logger = logging.getLogger(__name__)

_HINTS = {
    "login": (
        ". Check the App Password was generated for the sending address "
        "(MINIONS_OWNER_EMAIL or the portfolio owner)."
    ),
}


def _auth_reply(e: smtplib.SMTPAuthenticationError) -> str:
    """Gmail's reply code and first line, e.g. ``535 5.7.8 Username and
    Password not accepted``. It never contains the credentials."""
    raw = e.smtp_error
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    first = text.splitlines()[0].strip() if text.strip() else ""
    first = first.removesuffix(". For more information, go to").rstrip(" .,")
    return f"{e.smtp_code} {first}".strip()


class _DroppedConnectionError(Exception):
    """The SMTP connection dropped before the server accepted the message.

    Carries the step that was in flight (``connect`` or ``login``). Only
    raised for drops at those steps: the server provably never took the
    message, so retrying on the other submission port cannot send a
    duplicate. A drop at ``send`` is NOT wrapped — the server may have
    accepted the message before the connection died.
    """

    def __init__(self, stage: str, error: BaseException) -> None:
        super().__init__(stage, error)
        self.stage = stage
        self.error = error


class NoTenantRecipientError(RuntimeError):
    """A tenant's mail has no address to go to; it is never sent elsewhere."""


def _is_founder(tenant_id: str) -> bool:
    from minions.tenants import founder_tenant_id

    founder = founder_tenant_id()
    return founder is not None and founder == tenant_id


class GmailNotifier:
    """Sends approval and resolution emails via Gmail SMTP."""

    SMTP_HOST = "smtp.gmail.com"
    SMTP_PORT = 465  # implicit TLS
    SMTP_SUBMISSION_PORT = 587  # STARTTLS — tried when 465 drops pre-acceptance

    def __init__(
        self,
        *,
        smtp_user: str,
        smtp_password: str,
        recipient: str | None = None,
        smtp_send: Callable[[MIMEMultipart], None] | None = None,
    ) -> None:
        """``smtp_send`` is a test-only injection point that bypasses real SMTP."""
        self.smtp_user = smtp_user
        self.smtp_password = smtp_password
        self.recipient = recipient or smtp_user
        self._smtp_send = smtp_send

    def _recipient_for(self, decision: Decision) -> str:
        """Tenant decisions notify the real customer; founder decisions keep
        the fixed ``self.recipient``.

        Beta design rule 4: a tenant's mail never goes to the operator. When
        the tenant's address can't be looked up (missing CLERK_SECRET_KEY,
        Clerk error, DB unreachable), the send fails with
        :class:`NoTenantRecipientError` instead of redirecting a customer's
        proposal to the operator's inbox. The approval service records the
        failure on the Decision, so HQ says the owner wasn't told.
        """
        if decision.tenant_id is not None and not _is_founder(str(decision.tenant_id)):
            from minions.notify.clerk_users import get_tenant_email

            try:
                email = get_tenant_email(decision.tenant_id)
            except Exception as e:  # noqa: BLE001 — reported as the send's failure
                raise NoTenantRecipientError(
                    f"no address for tenant {decision.tenant_id}: {type(e).__name__}"
                ) from e
            if not email:
                raise NoTenantRecipientError(f"no address for tenant {decision.tenant_id}")
            return email
        return self.recipient

    # ---- Notifier Protocol ----

    def notify_approval_request(self, decision: Decision) -> None:
        approve_token = sign(decision.id, "approve")
        reject_token = sign(decision.id, "reject")
        msg = self._compose_approval(decision, approve_token, reject_token)
        self._send(msg)

    def notify_decision_resolved(self, decision: Decision) -> None:
        msg = self._compose_resolution(decision)
        self._send(msg)

    def notify_text(self, *, subject: str, body: str) -> None:
        msg = MIMEMultipart("alternative")
        msg["From"] = f"minions <{self.smtp_user}>"
        msg["To"] = self.recipient
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))
        self._send(msg)

    # ---- Internals ----

    def _send(self, msg: MIMEMultipart) -> None:
        if self._smtp_send is not None:
            self._smtp_send(msg)
            return
        try:
            self._deliver(msg, implicit_tls=True)
        except _DroppedConnectionError as first:
            # A real drop before acceptance (network, middlebox): the other
            # Gmail submission port is a different path, so retry there once.
            # It cannot deliver twice. (The #312 drops "at login" on both
            # ports were Gmail's 535 masked by smtplib; see ``_login``.)
            try:
                self._deliver(msg, implicit_tls=False)
            except _DroppedConnectionError as second:
                raise RuntimeError(
                    f"Gmail SMTP failed at {first.stage} "
                    f"({type(first.error).__name__}: {first.error}) — and the retry "
                    f"on port {self.SMTP_SUBMISSION_PORT} was also dropped at "
                    f"{second.stage} ({type(second.error).__name__}: {second.error})"
                    f"{_HINTS.get(first.stage, '')}"
                ) from first.error

    def _deliver(self, msg: MIMEMultipart, *, implicit_tls: bool) -> None:
        """One delivery attempt on one submission port.

        Raises ``_DroppedConnectionError`` when the connection dies at connect or
        login (message provably not accepted); every other failure is a
        ``RuntimeError`` naming the step, as before.
        """
        stage = "connect"
        session: smtplib.SMTP  # SMTP_SSL is a subclass
        try:
            if implicit_tls:
                session = smtplib.SMTP_SSL(self.SMTP_HOST, self.SMTP_PORT, timeout=30)
            else:
                session = smtplib.SMTP(self.SMTP_HOST, self.SMTP_SUBMISSION_PORT, timeout=30)
            with session as server:
                if not implicit_tls:
                    server.starttls()
                    server.ehlo()
                stage = "login"
                self._login(server)
                stage = "send"
                server.send_message(msg)
        except smtplib.SMTPAuthenticationError as e:
            raise RuntimeError(
                f"Gmail SMTP auth failed: Gmail rejected the sign-in ({_auth_reply(e)}). "
                "The App Password in MINIONS_SECRET_GMAIL_APP_PASSWORD must belong to the "
                "sending address (MINIONS_OWNER_EMAIL or the portfolio owner), with "
                "2-Step Verification on. Generate a new one for that account at "
                "https://myaccount.google.com/apppasswords."
            ) from e
        except smtplib.SMTPServerDisconnected as e:
            if stage in ("connect", "login"):
                raise _DroppedConnectionError(stage, e) from e
            raise RuntimeError(
                f"Gmail SMTP failed at {stage} ({type(e).__name__}: {e}){_HINTS.get(stage, '')}"
            ) from e
        except (smtplib.SMTPException, OSError) as e:
            # A socket-level failure (reset, TLS handshake killed by a
            # middlebox) before acceptance is the same dropped-connection
            # family as SMTPServerDisconnected. An SMTP reply (a refusal with
            # a code) is not — the other port would get the same answer.
            if isinstance(e, OSError) and stage in ("connect", "login"):
                raise _DroppedConnectionError(stage, e) from e
            # Name the step, so a dropped connection says whether Gmail refused
            # the account (login) or the message (send). Never the password.
            raise RuntimeError(
                f"Gmail SMTP failed at {stage} ({type(e).__name__}: {e}){_HINTS.get(stage, '')}"
            ) from e

    def _login(self, server: smtplib.SMTP) -> None:
        """Sign in with one auth mechanism, so a refusal is reported as one.

        #312: Gmail answers bad credentials with ``535 5.7.8 Username and
        Password not accepted`` and then closes the connection. ``smtplib``'s
        ``login()`` takes a 535 as "try the next mechanism" (PLAIN, then
        LOGIN), sends it down the closed socket and raises
        ``SMTPServerDisconnected`` — so a wrong App Password read as a
        network drop on both ports. Offering only one mechanism lets the 535
        surface as ``SMTPAuthenticationError``.
        """
        server.ehlo_or_helo_if_needed()
        features = getattr(server, "esmtp_features", None)
        if isinstance(features, dict):
            advertised = str(features.get("auth", "")).upper().split()
            for mechanism in ("PLAIN", "LOGIN"):
                if mechanism in advertised:
                    features["auth"] = mechanism
                    break
        server.login(self.smtp_user, self.smtp_password)

    def _compose_approval(
        self, decision: Decision, approve_token: str, reject_token: str
    ) -> MIMEMultipart:
        proposer = decision.proposer_display_name or decision.proposer_agent_id
        subject = f"[minions/{decision.project}/{decision.type.value}] {decision.summary[:80]}"

        text_body = _render_approval_text(decision, proposer, approve_token, reject_token)
        html_body = _render_approval_html(decision, proposer, approve_token, reject_token)

        msg = MIMEMultipart("alternative")
        msg["From"] = f"minions <{self.smtp_user}>"
        msg["To"] = self._recipient_for(decision)
        msg["Subject"] = subject
        msg.attach(MIMEText(text_body, "plain"))
        msg.attach(MIMEText(html_body, "html"))
        return msg

    def _compose_resolution(self, decision: Decision) -> MIMEMultipart:
        verdict = decision.status.value
        subject = (
            f"[minions/{decision.project}/{decision.type.value}] "
            f"{verdict.upper()}: {decision.summary[:60]}"
        )
        text = (
            f"Decision {decision.id} was {verdict}.\n"
            f"Reason: {decision.resolved_reason or '(none)'}\n"
            f"PR: {decision.pr_url or '(none)'}\n"
            f"Resolved at: {decision.resolved_at}\n"
        )
        msg = MIMEMultipart("alternative")
        msg["From"] = f"minions <{self.smtp_user}>"
        msg["To"] = self._recipient_for(decision)
        msg["Subject"] = subject
        msg.attach(MIMEText(text, "plain"))
        return msg


# ---- Body rendering (module-level so they're easy to unit-test) ----


def _webhook_base_url() -> str | None:
    """Resolve the deployed webhook base URL (e.g. ``https://minions-webhook.fly.dev``).

    Returns ``None`` when unset, in which case the email falls back to
    showing CLI commands + raw tokens (the pre-webhook behavior).
    """
    url = os.environ.get("MINIONS_WEBHOOK_BASE_URL", "").strip()
    return url.rstrip("/") or None


def _magic_link(base_url: str, action: str, token: str) -> str:
    return f"{base_url}/{action}?{urlencode({'token': token})}"


def _render_approval_text(
    decision: Decision, proposer: str, approve_token: str, reject_token: str
) -> str:
    lines = [
        "A new Decision is awaiting your approval.",
        "",
        f"Project:   {decision.project}",
        f"Type:      {decision.type.value}",
        f"Risk:      {decision.risk}",
        f"Proposer:  {proposer} ({decision.proposer_role})",
        f"ID:        {decision.id}",
        "",
        "## Rationale",
        decision.rationale,
        "",
        "## Plan",
        decision.diff_or_plan or "(none)",
        "",
    ]
    if decision.critique is not None:
        lines.extend(
            [
                "## Devil's Advocate critique",
                f"Counter-argument: {decision.critique.counter_argument}",
                f"Failure modes: {', '.join(decision.critique.failure_modes)}",
                *(
                    [f"Alternative considered: {decision.critique.alternative_considered}"]
                    if decision.critique.alternative_considered
                    else []
                ),
                "",
            ]
        )
    base_url = _webhook_base_url()
    if base_url:
        lines.extend(
            [
                "## Approve or reject (one click)",
                f"  approve: {_magic_link(base_url, 'approve', approve_token)}",
                f"  reject:  {_magic_link(base_url, 'reject', reject_token)}",
                "",
                "Or from the CLI:",
                f"  minions decisions approve {decision.id}",
                f"  minions decisions reject  {decision.id}",
            ]
        )
    else:
        lines.extend(
            [
                "## Approve or reject",
                f"  minions decisions approve {decision.id}",
                f"  minions decisions reject  {decision.id}",
                "",
                "Magic-link tokens (set MINIONS_WEBHOOK_BASE_URL to make these clickable):",
                f"  approve: {approve_token}",
                f"  reject:  {reject_token}",
            ]
        )
    return "\n".join(lines)


def _render_approval_html(
    decision: Decision, proposer: str, approve_token: str, reject_token: str
) -> str:
    def e(s: str | None) -> str:
        return escape(s or "")

    critique_html = ""
    if decision.critique is not None:
        crit = decision.critique
        alt = (
            f"<p><strong>Alternative considered:</strong> {e(crit.alternative_considered)}</p>"
            if crit.alternative_considered
            else ""
        )
        critique_html = (
            "<h3>Devil's Advocate critique</h3>"
            f"<p><strong>Counter-argument:</strong> {e(crit.counter_argument)}</p>"
            f"<p><strong>Failure modes:</strong> {e(', '.join(crit.failure_modes))}</p>"
            f"{alt}"
        )

    base_url = _webhook_base_url()
    if base_url:
        approve_url = _magic_link(base_url, "approve", approve_token)
        reject_url = _magic_link(base_url, "reject", reject_token)
        buttons_html = (
            "<h3>Approve or reject</h3>"
            "<p style='margin:16px 0;'>"
            f"<a href='{e(approve_url)}' "
            "style='display:inline-block;padding:10px 20px;margin-right:8px;"
            "background:#1f883d;color:#fff;text-decoration:none;border-radius:6px;"
            "font-weight:600;'>Approve</a>"
            f"<a href='{e(reject_url)}' "
            "style='display:inline-block;padding:10px 20px;"
            "background:#cf222e;color:#fff;text-decoration:none;border-radius:6px;"
            "font-weight:600;'>Reject</a>"
            "</p>"
            "<p style='color:#888;font-size:12px;'>Links expire in 72 hours. "
            f"Or from the CLI: <code>minions decisions approve {e(str(decision.id))}</code></p>"
        )
    else:
        buttons_html = (
            "<h3>Approve or reject</h3>"
            '<pre style="background:#f6f8fa;padding:12px;border-radius:6px;font-size:13px;">'
            f"minions decisions approve {e(str(decision.id))}\n"
            f"minions decisions reject  {e(str(decision.id))}</pre>"
            '<p style="color:#888;font-size:12px;margin-top:24px;">'
            "Magic-link tokens (HMAC-signed, 72h TTL — set "
            "<code>MINIONS_WEBHOOK_BASE_URL</code> to make these clickable):<br>"
            f"approve: <code>{e(approve_token[:32])}…</code><br>"
            f"reject:&nbsp;&nbsp;<code>{e(reject_token[:32])}…</code></p>"
        )

    return f"""<html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:720px;color:#222;">
<h2 style="margin-bottom:4px;">{e(decision.summary)}</h2>
<p style="color:#666;margin-top:0;">Project <strong>{e(decision.project)}</strong> · type <strong>{e(decision.type.value)}</strong> · risk <strong>{e(decision.risk)}</strong></p>
<table style="border-collapse:collapse;font-size:14px;">
  <tr><td style="padding:4px 12px 4px 0;color:#666;">Proposer</td><td>{e(proposer)} <span style="color:#999;">({e(decision.proposer_role)})</span></td></tr>
  <tr><td style="padding:4px 12px 4px 0;color:#666;">ID</td><td><code>{e(str(decision.id))}</code></td></tr>
</table>
<h3>Rationale</h3>
<p>{e(decision.rationale)}</p>
<h3>Plan</h3>
<pre style="background:#f6f8fa;padding:12px;border-radius:6px;overflow:auto;font-size:13px;">{e(decision.diff_or_plan or "(none)")}</pre>
{critique_html}
{buttons_html}
</body></html>"""
