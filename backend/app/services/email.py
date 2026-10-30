"""Email delivery.

* ``email_mode=smtp`` — sends through the configured SMTP server (credentials from environment
  variables only). Failures are reported as failures.
* ``email_mode=dev``  — nothing is sent. The message is written to ``outbox_dir`` and the result
  says so explicitly, so a generated link is never mistaken for a delivered email.

Messages never contain passwords.
"""

from __future__ import annotations

import smtplib
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

from app.config import get_settings


@dataclass
class DeliveryResult:
    status: str  # "sent" | "failed" | "not_sent_dev"
    detail: str

    @property
    def delivered(self) -> bool:
        return self.status == "sent"


def _sender() -> str:
    s = get_settings()
    return s.smtp_from or s.smtp_username or "no-reply@mednexus.local"


def send(to: str, subject: str, text: str) -> DeliveryResult:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = _sender()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)

    if s.email_mode == "smtp":
        if not s.smtp_host:
            return DeliveryResult("failed", "SMTP is selected but MEDNEXUS_SMTP_HOST is not configured.")
        try:
            if s.smtp_ssl:
                server = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds,
                                          context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds)
            with server:
                if s.smtp_starttls and not s.smtp_ssl:
                    server.starttls(context=ssl.create_default_context())
                if s.smtp_username and s.smtp_password:
                    server.login(s.smtp_username, s.smtp_password)
                refused = server.send_message(msg)
            if refused:
                return DeliveryResult("failed", "The mail server refused the recipient.")
            return DeliveryResult("sent", f"Accepted by {s.smtp_host} for delivery.")
        except (smtplib.SMTPException, OSError) as e:
            return DeliveryResult("failed", f"Email could not be sent ({type(e).__name__}).")

    outbox = Path(s.outbox_dir)
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{uuid.uuid4().hex}.eml"
    path.write_bytes(bytes(msg))
    return DeliveryResult("not_sent_dev",
                          f"Development mode: email NOT sent; message written to outbox ({path.name}).")
