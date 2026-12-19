"""Google SMTP email delivery helper for contact form submissions."""
from __future__ import annotations

import asyncio
import smtplib
from email.headerregistry import Address
from email.message import EmailMessage
from typing import Awaitable, Protocol

from app.config import Settings


class MailNotConfiguredError(RuntimeError):
    """Raised when SMTP credentials required to deliver contact emails are missing."""


class ContactSender(Protocol):
    def __call__(
        self,
        settings: Settings,
        *,
        name: str,
        sender_email: str,
        message: str,
        client_ip: str,
    ) -> Awaitable[None]: ...


def _sanitize_header_value(value: str) -> str:
    """Strip CR/LF characters to prevent email header injection."""
    return value.replace("\r", " ").replace("\n", " ").strip()


def _build_contact_message(
    settings: Settings,
    *,
    name: str,
    sender_email: str,
    message: str,
    client_ip: str,
) -> EmailMessage:
    safe_name = _sanitize_header_value(name)
    safe_email = _sanitize_header_value(sender_email)
    from_addr = _sanitize_header_value(
        settings.contact_from_email or settings.smtp_user or settings.contact_to_email
    )

    msg = EmailMessage()
    msg["Subject"] = f"[Tigrinya Dictionary] Contact message from {safe_name}"
    msg["From"] = Address(display_name="Tigrinya Dictionary Contact", addr_spec=from_addr)
    msg["To"] = settings.contact_to_email
    msg["Reply-To"] = Address(display_name=safe_name, addr_spec=safe_email)
    msg.set_content(
        "\n".join(
            [
                f"Name: {safe_name}",
                f"Email: {safe_email}",
                f"IP: {client_ip}",
                "",
                "Message:",
                message.strip(),
            ]
        )
    )
    return msg


def _send_smtp_sync(settings: Settings, msg: EmailMessage) -> None:
    if not settings.smtp_user or not settings.smtp_password:
        raise MailNotConfiguredError("SMTP_USER and SMTP_PASSWORD must be configured")

    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        return

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)


async def send_contact_email(
    settings: Settings,
    *,
    name: str,
    sender_email: str,
    message: str,
    client_ip: str,
) -> None:
    """Build and send a contact form email through Google SMTP without blocking the event loop."""
    if not settings.smtp_user or not settings.smtp_password:
        raise MailNotConfiguredError("SMTP_USER and SMTP_PASSWORD must be configured")
    msg = _build_contact_message(
        settings,
        name=name,
        sender_email=sender_email,
        message=message,
        client_ip=client_ip,
    )
    await asyncio.to_thread(_send_smtp_sync, settings, msg)
