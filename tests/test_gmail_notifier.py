"""Tests for the Gmail notifier — uses smtp_send injection so no real SMTP runs."""

from __future__ import annotations

import smtplib
from email.message import Message

import pytest

from minions.models.decision import (
    Decision,
    DecisionStatus,
    DecisionType,
    DevilsAdvocateCritique,
)
from minions.notify.gmail import (
    GmailNotifier,
    _render_approval_html,
    _render_approval_text,
)


def _decision(**overrides) -> Decision:
    base = dict(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="Add a CHANGELOG file to the repo root",
        rationale="Track release notes from now on.",
        diff_or_plan="Create CHANGELOG.md with the v0.1 entry.",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        proposer_display_name="Marcus",
    )
    base.update(overrides)
    return Decision(**base)


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[Message] = []

    def __call__(self, msg: Message) -> None:
        self.sent.append(msg)


def _notifier(recorder: _Recorder | None = None) -> GmailNotifier:
    rec = recorder or _Recorder()
    return GmailNotifier(
        smtp_user="ops@example.com",
        smtp_password="ignored-in-tests",
        smtp_send=rec,
    )


# ---------- Composition ----------


def test_approval_email_subject_and_recipients():
    recorder = _Recorder()
    notifier = _notifier(recorder)
    notifier.notify_approval_request(_decision())

    assert len(recorder.sent) == 1
    msg = recorder.sent[0]
    assert msg["From"] == "minions <ops@example.com>"
    assert msg["To"] == "ops@example.com"
    assert msg["Subject"].startswith("[minions/Demo/feature]")
    assert "CHANGELOG" in msg["Subject"]


def test_approval_email_has_text_and_html_parts():
    recorder = _Recorder()
    _notifier(recorder).notify_approval_request(_decision())
    msg = recorder.sent[0]
    assert msg.is_multipart()
    parts = msg.get_payload()
    types = sorted(p.get_content_type() for p in parts)
    assert types == ["text/html", "text/plain"]


def test_text_body_contains_decision_fields_and_cli_command():
    body = _render_approval_text(
        _decision(),
        proposer="Marcus",
        approve_token="aaa.bbb",
        reject_token="ccc.ddd",
    )
    assert "Demo" in body
    assert "feature" in body
    assert "Marcus" in body
    assert "minions decisions approve" in body
    assert "minions decisions reject" in body
    assert "aaa.bbb" in body
    assert "ccc.ddd" in body


def test_html_body_escapes_user_content():
    decision = _decision(summary="<script>alert(1)</script>", rationale="A & B < C")
    html = _render_approval_html(decision, proposer="Marcus", approve_token="x", reject_token="y")
    # User-controlled values must be escaped
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "A &amp; B &lt; C" in html


def test_critique_renders_when_present():
    critique = DevilsAdvocateCritique(
        counter_argument="Scope is too broad for one PR",
        failure_modes=["test coverage gap", "user-facing breakage"],
        alternative_considered="Split into two PRs",
    )
    decision = _decision(critique=critique)

    text = _render_approval_text(decision, proposer="Marcus", approve_token="x", reject_token="y")
    assert "Devil's Advocate" in text
    assert "Scope is too broad" in text
    assert "test coverage gap" in text
    assert "Split into two PRs" in text

    html = _render_approval_html(decision, proposer="Marcus", approve_token="x", reject_token="y")
    assert "Devil&#x27;s Advocate" in html or "Devil's Advocate" in html
    assert "Scope is too broad" in html


def test_critique_omitted_when_absent():
    body = _render_approval_text(
        _decision(),
        proposer="Marcus",
        approve_token="x",
        reject_token="y",
    )
    assert "Devil's Advocate" not in body


# ---------- Resolution emails ----------


def test_resolution_email_subject_includes_verdict():
    recorder = _Recorder()
    decision = _decision(status=DecisionStatus.APPROVED, resolved_reason="LGTM")
    _notifier(recorder).notify_decision_resolved(decision)
    msg = recorder.sent[0]
    assert "APPROVED" in msg["Subject"]
    assert "Demo" in msg["Subject"]


def test_resolution_email_body_includes_pr_and_reason():
    recorder = _Recorder()
    decision = _decision(
        status=DecisionStatus.APPROVED,
        resolved_reason="LGTM",
        pr_url="https://github.com/x/y/pull/1",
    )
    _notifier(recorder).notify_decision_resolved(decision)
    body_text = recorder.sent[0].get_payload()[0].get_payload()
    assert "approved" in body_text.lower()
    assert "LGTM" in body_text
    assert "https://github.com/x/y/pull/1" in body_text


# ---------- Custom recipient ----------


def test_recipient_defaults_to_smtp_user():
    notifier = GmailNotifier(
        smtp_user="ops@example.com",
        smtp_password="x",
        smtp_send=_Recorder(),
    )
    assert notifier.recipient == "ops@example.com"


def test_recipient_can_be_overridden():
    recorder = _Recorder()
    notifier = GmailNotifier(
        smtp_user="ops@example.com",
        smtp_password="x",
        recipient="boss@example.com",
        smtp_send=recorder,
    )
    notifier.notify_approval_request(_decision())
    assert recorder.sent[0]["To"] == "boss@example.com"


# ---------- Token signing happens once per call ----------


def test_each_approval_request_has_fresh_tokens(monkeypatch):
    """Two calls produce two emails, each with its own approve/reject token pair."""
    monkeypatch.setenv("MINIONS_TOKEN_SECRET", "test-key")
    recorder = _Recorder()
    notifier = _notifier(recorder)
    notifier.notify_approval_request(_decision())
    notifier.notify_approval_request(_decision())
    assert len(recorder.sent) == 2
    # Both emails should mention magic-link tokens (text part)
    for msg in recorder.sent:
        text_part = msg.get_payload()[0].get_payload()
        assert "approve:" in text_part
        assert "reject:" in text_part


class _FakeSMTP:
    """SMTP stand-in that drops the connection at one step.

    Stands in for both ``smtplib.SMTP_SSL`` (port 465) and ``smtplib.SMTP``
    (port 587): records whether STARTTLS ran and what was sent.
    """

    fail_at: str | None = "login"
    instances: list[_FakeSMTP] = []

    def __init__(self, *_a: object, **_k: object) -> None:
        self.started_tls = False
        self.sent: list[object] = []
        type(self).instances.append(self)
        if self.fail_at == "connect":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    def __enter__(self) -> _FakeSMTP:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    esmtp_features: dict[str, str] = {}

    def starttls(self) -> None:
        self.started_tls = True

    def ehlo_or_helo_if_needed(self) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def login(self, *_a: object) -> None:
        if self.fail_at == "login":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    def send_message(self, msg: object) -> None:
        if self.fail_at == "send":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        self.sent.append(msg)


@pytest.fixture(autouse=True)
def _reset_fake_smtp() -> None:
    _FakeSMTP.instances = []
    _FakeSMTP.fail_at = "login"
    _DropOn465.instances = []
    _Working587.instances = []


@pytest.mark.parametrize("stage", ["connect", "login", "send"])
def test_a_dropped_connection_names_the_step(monkeypatch, stage):
    monkeypatch.setattr(_FakeSMTP, "fail_at", stage)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    n = GmailNotifier(smtp_user="owner@acme-labs.dev", smtp_password="s3cret-app-pw")
    with pytest.raises(RuntimeError) as err:
        n.notify_text(subject="s", body="b")
    msg = str(err.value)
    assert f"failed at {stage}" in msg
    assert "SMTPServerDisconnected" in msg
    assert "s3cret-app-pw" not in msg
    assert ("App Password" in msg) == (stage == "login")


# ---------- #312: a port dropped pre-acceptance falls back to the other port ----------


class _DropOn465(_FakeSMTP):
    """Port 465 fake: always drops at ``fail_at``."""

    instances: list[_FakeSMTP] = []


class _Working587(_FakeSMTP):
    """Port 587 fake: never drops."""

    fail_at = None
    instances: list[_FakeSMTP] = []


@pytest.mark.parametrize("stage", ["connect", "login"])
def test_a_drop_on_465_falls_back_to_587_and_delivers(monkeypatch, stage):
    monkeypatch.setattr(_DropOn465, "fail_at", stage)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _DropOn465)
    monkeypatch.setattr(smtplib, "SMTP", _Working587)
    n = GmailNotifier(smtp_user="owner@acme-labs.dev", smtp_password="s3cret-app-pw")
    n.notify_text(subject="s", body="b")  # must not raise
    delivered = [m for inst in _Working587.instances for m in inst.sent]
    assert len(delivered) == 1
    assert all(inst.started_tls for inst in _Working587.instances)


def test_a_drop_at_send_on_465_does_not_fall_back(monkeypatch):
    # At send the server may already have accepted the message; a retry on
    # the other port could deliver it twice, so the failure stays loud.
    monkeypatch.setattr(_DropOn465, "fail_at", "send")
    monkeypatch.setattr(smtplib, "SMTP_SSL", _DropOn465)
    monkeypatch.setattr(smtplib, "SMTP", _Working587)
    n = GmailNotifier(smtp_user="owner@acme-labs.dev", smtp_password="s3cret-app-pw")
    with pytest.raises(RuntimeError) as err:
        n.notify_text(subject="s", body="b")
    assert "failed at send" in str(err.value)
    assert _Working587.instances == []


def test_an_auth_failure_on_465_does_not_fall_back(monkeypatch):
    # Wrong credentials get the same answer on both ports; the dedicated
    # auth error must surface immediately.
    class _AuthRefused(_FakeSMTP):
        def login(self, *_a: object) -> None:
            raise smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")

    monkeypatch.setattr(smtplib, "SMTP_SSL", _AuthRefused)
    monkeypatch.setattr(smtplib, "SMTP", _Working587)
    n = GmailNotifier(smtp_user="owner@acme-labs.dev", smtp_password="s3cret-app-pw")
    with pytest.raises(RuntimeError) as err:
        n.notify_text(subject="s", body="b")
    assert "auth failed" in str(err.value)
    assert "535 Username and Password not accepted" in str(err.value)
    assert "s3cret-app-pw" not in str(err.value)
    assert _Working587.instances == []


def test_both_ports_dropped_names_both_attempts(monkeypatch):
    monkeypatch.setattr(_FakeSMTP, "fail_at", "login")
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    n = GmailNotifier(smtp_user="owner@acme-labs.dev", smtp_password="s3cret-app-pw")
    with pytest.raises(RuntimeError) as err:
        n.notify_text(subject="s", body="b")
    msg = str(err.value)
    assert "failed at login" in msg
    assert "port 587" in msg
    assert "s3cret-app-pw" not in msg


# ---------- #312: Gmail's 535-then-close must read as an auth failure ----------


class _GmailLikeServer:
    """A real socket SMTP server that answers AUTH the way Gmail does: a 535
    reply, then it closes the connection. smtplib's multi-mechanism
    ``login()`` used to turn this into ``SMTPServerDisconnected``."""

    def __init__(self) -> None:
        import socket
        import threading

        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.auth_lines: list[str] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        import contextlib

        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with contextlib.suppress(OSError), conn, conn.makefile("rb") as rf:
                conn.sendall(b"220 smtp.test ready\r\n")
                for raw in rf:
                    line = raw.decode().strip()
                    verb = line.split(" ", 1)[0].upper()
                    if verb in ("EHLO", "HELO"):
                        conn.sendall(
                            b"250-smtp.test\r\n250-AUTH LOGIN PLAIN XOAUTH2\r\n250 SMTPUTF8\r\n"
                        )
                    elif verb == "AUTH":
                        self.auth_lines.append(line)
                        conn.sendall(
                            b"535-5.7.8 Username and Password not accepted. For more "
                            b"information, go to\r\n535 5.7.8  https://support.example/"
                            b"BadCredentials - gsmtp\r\n"
                        )
                        break  # ...and hang up, like Gmail
                    elif verb == "QUIT":
                        conn.sendall(b"221 bye\r\n")
                        break
                    else:
                        conn.sendall(b"250 ok\r\n")

    def close(self) -> None:
        self.sock.close()


def test_gmails_535_then_close_reads_as_bad_credentials(monkeypatch):
    server = _GmailLikeServer()
    try:
        # Plain SMTP to the local server on both "ports" (no TLS in tests).
        monkeypatch.setattr(smtplib, "SMTP_SSL", smtplib.SMTP)
        monkeypatch.setattr(GmailNotifier, "SMTP_HOST", "127.0.0.1")
        monkeypatch.setattr(GmailNotifier, "SMTP_PORT", server.port)
        monkeypatch.setattr(GmailNotifier, "SMTP_SUBMISSION_PORT", server.port)
        monkeypatch.setattr(smtplib.SMTP, "starttls", lambda self, *a, **k: (220, b"ok"))
        n = GmailNotifier(smtp_user="owner@acme-labs.dev", smtp_password="s3cret-app-pw")
        with pytest.raises(RuntimeError) as err:
            n.notify_text(subject="s", body="b")
    finally:
        server.close()
    msg = str(err.value)
    assert "auth failed" in msg
    assert "535 5.7.8 Username and Password not accepted" in msg
    assert "Connection unexpectedly closed" not in msg
    assert "s3cret-app-pw" not in msg
    # One mechanism, one attempt: no retry on the other port either.
    assert len(server.auth_lines) == 1
    assert server.auth_lines[0].startswith("AUTH PLAIN")


def test_stock_smtplib_login_masks_the_535(monkeypatch):
    """Pins the smtplib behaviour the fix works around: if this ever starts
    failing, smtplib stopped masking and ``_login`` can be simplified."""
    server = _GmailLikeServer()
    try:
        with (
            smtplib.SMTP("127.0.0.1", server.port, timeout=5) as s,
            pytest.raises(smtplib.SMTPServerDisconnected),
        ):
            s.login("owner@acme-labs.dev", "s3cret-app-pw")
    finally:
        server.close()
