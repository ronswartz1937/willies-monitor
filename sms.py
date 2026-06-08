"""Twilio SMS sending and subscriber opt-in flow (REST API via requests)."""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from typing import Optional

import requests

from database import get_active_recipients, get_all_recipients, update_recipient_status

logger = logging.getLogger(__name__)

TWILIO_API_BASE = "https://api.twilio.com/2010-04-01"


def _log_error(message: str, exc: Optional[BaseException] = None) -> None:
    timestamp = datetime.now(timezone.utc).isoformat()
    if exc is not None:
        logger.error("[%s] %s: %s", timestamp, message, exc, exc_info=exc)
    else:
        logger.error("[%s] %s", timestamp, message)


def _get_twilio_config() -> tuple[str, str, str]:
    account_sid = os.environ.get("TWILIO_ACCOUNT_SID", "")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    from_number = os.environ.get("TWILIO_PHONE_NUMBER", "")
    return account_sid, auth_token, from_number


def _get_admin_phone() -> str:
    return os.environ.get("ADMIN_PHONE_NUMBER", "")


def normalize_phone(number: str) -> str:
    """Normalize a phone number to E.164 format."""
    stripped = number.strip()
    digits = re.sub(r"\D", "", stripped)
    if not digits:
        return stripped

    if stripped.startswith("+"):
        return f"+{digits}"

    if len(digits) == 10:
        return f"+1{digits}"

    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"

    return f"+{digits}"


def _send_sms(to_number: str, body: str) -> bool:
    """Send an SMS via the Twilio REST API. Returns True on success."""
    try:
        account_sid, auth_token, from_number = _get_twilio_config()
        if not account_sid or not auth_token or not from_number:
            _log_error("Twilio credentials or TWILIO_PHONE_NUMBER not configured")
            return False

        url = f"{TWILIO_API_BASE}/Accounts/{account_sid}/Messages.json"
        response = requests.post(
            url,
            auth=(account_sid, auth_token),
            data={
                "To": normalize_phone(to_number),
                "From": from_number,
                "Body": body,
            },
            timeout=30,
        )

        if response.status_code in (200, 201):
            return True

        _log_error(
            f"Twilio API error {response.status_code} for {normalize_phone(to_number)}: "
            f"{response.text}"
        )
        return False
    except Exception as exc:
        _log_error(f"Failed to send SMS to {to_number}", exc)
        return False


def _find_recipient(phone: str) -> Optional[dict]:
    normalized = normalize_phone(phone)
    for recipient in get_all_recipients():
        if normalize_phone(recipient["phone_number"]) == normalized:
            return recipient
    return None


def send_opt_in_invite(phone_number: str, nickname: Optional[str] = None) -> bool:
    name_part = f" {nickname}" if nickname else ""
    body = (
        f"Hi{name_part}! You've been added to the Willie's Remedy stock alert. "
        "This service texts you when Willie's Remedy 5mg THC Seltzer (Black Cherry Lime) "
        "comes back in stock at drinkwillies.com. Reply Y to activate alerts. "
        "Reply STOP anytime to opt out."
    )
    try:
        return _send_sms(phone_number, body)
    except Exception as exc:
        _log_error(f"send_opt_in_invite failed for {phone_number}", exc)
        return False


def send_stock_alert(phone_number: str) -> bool:
    body = (
        "STOCK ALERT: Willie's Remedy + 5mg THC Infused Seltzer (Black Cherry Lime) "
        "appears to be IN STOCK at drinkwillies.com — check now! "
        "Reply STOP to opt out of future alerts."
    )
    try:
        return _send_sms(phone_number, body)
    except Exception as exc:
        _log_error(f"send_stock_alert failed for {phone_number}", exc)
        return False


def send_disagreement_alert(fast_detail: str, slow_detail: str) -> bool:
    admin_phone = _get_admin_phone()
    if not admin_phone:
        _log_error("ADMIN_PHONE_NUMBER not configured")
        return False

    body = (
        "Willie's Monitor ALERT: Detection paths disagree — manual check needed.\n"
        f"Fast path: {fast_detail}\n"
        f"Slow path: {slow_detail}\n"
        "Check drinkwillies.com manually."
    )
    try:
        return _send_sms(admin_phone, body)
    except Exception as exc:
        _log_error("send_disagreement_alert failed", exc)
        return False


def send_weekly_reminder() -> bool:
    admin_phone = _get_admin_phone()
    if not admin_phone:
        _log_error("ADMIN_PHONE_NUMBER not configured")
        return False

    body = (
        "Willie's Monitor reminder: App is running on Railway. "
        "Still want to keep it running? Reply KEEP to continue or "
        "STOP-RAILWAY to get shutdown instructions."
    )
    try:
        return _send_sms(admin_phone, body)
    except Exception as exc:
        _log_error("send_weekly_reminder failed", exc)
        return False


def handle_inbound_sms(from_number: str, body: str) -> str:
    try:
        phone = normalize_phone(from_number)
        command = body.strip().upper()

        if command in {"Y", "YES"}:
            recipient = _find_recipient(phone)
            if recipient is None:
                return (
                    "This number is not registered for Willie's Remedy alerts. "
                    "Ask the admin to add you first."
                )
            if recipient["status"] == "active":
                return (
                    "You're already subscribed to Willie's Remedy stock alerts. "
                    "Reply STOP to opt out."
                )
            if recipient["status"] != "pending":
                return (
                    "Your alerts are not active. Ask the admin to re-add your number "
                    "to start the opt-in process again."
                )
            update_recipient_status(recipient["phone_number"], "active")
            return (
                "You're subscribed to Willie's Remedy stock alerts. "
                "We'll text you when Black Cherry Lime seltzer is back in stock. "
                "Reply STOP anytime to opt out."
            )

        if command == "STOP":
            recipient = _find_recipient(phone)
            if recipient is None:
                return (
                    "This number is not registered for Willie's Remedy alerts."
                )
            update_recipient_status(recipient["phone_number"], "paused")
            return (
                "You've been unsubscribed from Willie's Remedy stock alerts. "
                "Reply Y to re-activate if you're added again."
            )

        if command == "KEEP":
            timestamp = datetime.now(timezone.utc).isoformat()
            logger.info(
                "[%s] Admin confirmed KEEP via SMS from %s",
                timestamp,
                phone,
            )
            return "Got it — Willie's Monitor keeps running."

        if command == "STOP-RAILWAY":
            return (
                "To shut down Willie's Monitor on Railway:\n"
                "1. Log in to railway.app\n"
                "2. Open your willies-monitor project\n"
                "3. Select the service and open Settings\n"
                "4. Choose Remove Service or pause deployments\n"
                "5. Confirm deletion to stop billing and SMS alerts"
            )

        return (
            "Sorry, I didn't recognize that reply. "
            "Reply Y to activate alerts, STOP to opt out, "
            "KEEP to confirm the app should keep running, "
            "or STOP-RAILWAY for shutdown instructions."
        )
    except Exception as exc:
        _log_error(f"handle_inbound_sms failed for {from_number}", exc)
        return (
            "Something went wrong processing your message. "
            "Please try again or contact the admin."
        )


def notify_all_active(fast_detail: str, slow_detail: str, final: str) -> int:
    """
    Send stock alerts to all active recipients.

    fast_detail, slow_detail, and final are accepted for caller context/logging;
    all active recipients receive the standard stock alert message.
    """
    try:
        recipients = get_active_recipients()
        if not recipients:
            logger.info(
                "[%s] notify_all_active: no active recipients (final=%s)",
                datetime.now(timezone.utc).isoformat(),
                final,
            )
            return 0

        sent = 0
        for recipient in recipients:
            phone = recipient["phone_number"]
            if send_stock_alert(phone):
                sent += 1
            else:
                _log_error(f"notify_all_active: failed to send stock alert to {phone}")

        logger.info(
            "[%s] notify_all_active: sent %d/%d (final=%s, fast=%s, slow=%s)",
            datetime.now(timezone.utc).isoformat(),
            sent,
            len(recipients),
            final,
            fast_detail,
            slow_detail,
        )
        return sent
    except Exception as exc:
        _log_error("notify_all_active failed", exc)
        return 0


def initiate_opt_in(phone_number: str, nickname: Optional[str] = None) -> bool:
    """Send an opt-in invite SMS (alias used by the admin panel)."""
    return send_opt_in_invite(phone_number, nickname)
