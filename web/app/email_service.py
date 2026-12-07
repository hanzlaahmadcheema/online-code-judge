from email.message import EmailMessage
import smtplib
from typing import Callable

from sqlalchemy.orm import Session

from app.config import settings
from app.models import EmailLog


def smtp_transport(recipient: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.SMTP_FROM
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as server:
        if settings.SMTP_USER and settings.SMTP_PASSWORD:
            server.starttls()
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        server.send_message(msg)


def send_email_safe(
    db: Session,
    recipient: str,
    subject: str,
    body: str,
    transport: Callable[[str, str, str], None] = smtp_transport,
) -> bool:
    """Send an email and log outcome; never raises so failed email never blocks user actions."""
    try:
        transport(recipient, subject, body)
        db.add(EmailLog(recipient=recipient, subject=subject, body=body, status="sent", error=""))
        db.commit()
        return True
    except Exception as exc:
        db.add(EmailLog(recipient=recipient, subject=subject, body=body, status="failed", error=str(exc)[:500]))
        db.commit()
        return False


def send_verification_email(db: Session, recipient: str, full_name: str, token: str, transport=smtp_transport) -> bool:
    link = f"{settings.BASE_URL}/verify-email?token={token}"
    subject = f"[{settings.APP_NAME}] Verify your email address"
    body = (
        f"Hello {full_name},\n\n"
        f"Welcome to {settings.APP_NAME}. Please verify your email by opening:\n{link}\n\n"
        "If you did not create this account, ignore this email."
    )
    return send_email_safe(db, recipient, subject, body, transport=transport)


def send_invitation_email(db: Session, recipient: str, full_name: str, role: str, transport=smtp_transport) -> bool:
    subject = f"[{settings.APP_NAME}] Your {role} account is ready"
    body = (
        f"Hello {full_name},\n\n"
        f"An administrator created your {role} account on {settings.APP_NAME}.\n"
        f"Sign in at: {settings.BASE_URL}/login\n"
    )
    return send_email_safe(db, recipient, subject, body, transport=transport)


def send_password_reset_email(db: Session, recipient: str, full_name: str, token: str, transport=smtp_transport) -> bool:
    link = f"{settings.BASE_URL}/reset-password?token={token}"
    subject = f"[{settings.APP_NAME}] Password reset request"
    body = (
        f"Hello {full_name},\n\n"
        f"Use this link to reset your password (valid for 1 hour):\n{link}\n\n"
        "If you did not request a reset, ignore this email."
    )
    return send_email_safe(db, recipient, subject, body, transport=transport)


def send_results_released_email(db: Session, recipient: str, full_name: str, test_title: str, transport=smtp_transport) -> bool:
    subject = f"[{settings.APP_NAME}] Results released: {test_title}"
    body = (
        f"Hello {full_name},\n\n"
        f"Results for '{test_title}' have been released by your instructor.\n"
        f"View your score and feedback at: {settings.BASE_URL}/student\n"
    )
    return send_email_safe(db, recipient, subject, body, transport=transport)
