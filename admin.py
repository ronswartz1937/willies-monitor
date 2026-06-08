"""Flask admin panel blueprint."""

from __future__ import annotations

import sqlite3
from functools import wraps
from typing import Any, Callable
from xml.sax.saxutils import escape

from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from database import (
    add_recipient,
    get_all_recipients,
    get_recipient_by_id,
    get_recent_logs,
    get_setting,
    remove_recipient,
    update_recipient_status,
    update_setting,
)
from sms import handle_inbound_sms, normalize_phone, send_opt_in_invite

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")
twilio_bp = Blueprint("twilio", __name__)


def _is_authenticated() -> bool:
    return bool(session.get("admin_authenticated"))


def login_required(view: Callable) -> Callable:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any):
        if not _is_authenticated():
            flash("Please log in to continue.", "error")
            return redirect(url_for("admin.index"))
        return view(*args, **kwargs)

    return wrapped


def _dashboard_context() -> dict[str, Any]:
    notifications_enabled = get_setting("notifications_enabled") != "false"
    recipients = [
        row for row in get_all_recipients() if row.get("status") != "removed"
    ]
    logs = get_recent_logs(10)
    return {
        "authenticated": True,
        "notifications_enabled": notifications_enabled,
        "recipients": recipients,
        "logs": logs,
    }


@admin_bp.route("/")
def index():
    """Login page when unauthenticated; otherwise redirect to dashboard."""
    if _is_authenticated():
        return redirect(url_for("admin.dashboard"))
    return render_template("admin.html", authenticated=False)


@admin_bp.route("/login", methods=["POST"])
def login():
    password = request.form.get("password", "")
    stored = get_setting("admin_password") or ""

    if password and password == stored:
        session["admin_authenticated"] = True
        flash("Logged in.", "success")
        return redirect(url_for("admin.dashboard"))

    flash("Invalid password.", "error")
    return redirect(url_for("admin.index"))


@admin_bp.route("/logout")
def logout():
    session.clear()
    flash("Logged out.", "success")
    return redirect(url_for("admin.index"))


@admin_bp.route("/dashboard")
@login_required
def dashboard():
    return render_template("admin.html", **_dashboard_context())


@admin_bp.route("/toggle", methods=["POST"])
@login_required
def toggle_notifications():
    enabled = get_setting("notifications_enabled") != "false"
    update_setting("notifications_enabled", "false" if enabled else "true")
    state = "disabled" if enabled else "enabled"
    flash(f"Notifications {state}.", "success")
    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/add-number", methods=["POST"])
@login_required
def add_number():
    phone_raw = request.form.get("phone", "").strip()
    nickname = request.form.get("nickname", "").strip() or None

    if not phone_raw:
        flash("Phone number is required.", "error")
        return redirect(url_for("admin.dashboard"))

    phone = normalize_phone(phone_raw)

    try:
        add_recipient(phone, nickname)
    except sqlite3.IntegrityError:
        flash("That phone number is already registered.", "error")
        return redirect(url_for("admin.dashboard"))

    if send_opt_in_invite(phone, nickname):
        flash(f"Added {phone} and sent opt-in SMS.", "success")
    else:
        flash(
            f"Added {phone} but opt-in SMS failed to send. Check Twilio config.",
            "error",
        )

    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/remove/<int:recipient_id>", methods=["POST"])
@login_required
def remove_recipient_route(recipient_id: int):
    recipient = get_recipient_by_id(recipient_id)
    if recipient is None:
        flash("Recipient not found.", "error")
        return redirect(url_for("admin.dashboard"))

    remove_recipient(recipient["phone_number"])
    flash(f"Removed {recipient['phone_number']}.", "success")
    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/resend-optin/<int:recipient_id>", methods=["POST"])
@login_required
def resend_optin(recipient_id: int):
    recipient = get_recipient_by_id(recipient_id)
    if recipient is None:
        flash("Recipient not found.", "error")
        return redirect(url_for("admin.dashboard"))

    if recipient["status"] != "pending":
        flash("Opt-in can only be resent to pending recipients.", "error")
        return redirect(url_for("admin.dashboard"))

    phone = recipient["phone_number"]
    nickname = recipient.get("nickname")

    if send_opt_in_invite(phone, nickname):
        flash(f"Opt-in SMS resent to {phone}.", "success")
    else:
        flash(f"Failed to resend opt-in SMS to {phone}.", "error")

    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/pause/<int:recipient_id>", methods=["POST"])
@login_required
def pause_recipient(recipient_id: int):
    recipient = get_recipient_by_id(recipient_id)
    if recipient is None:
        flash("Recipient not found.", "error")
        return redirect(url_for("admin.dashboard"))

    phone = recipient["phone_number"]
    status = recipient["status"]

    if status == "active":
        update_recipient_status(phone, "paused")
        flash(f"Paused alerts for {phone}.", "success")
    elif status == "paused":
        update_recipient_status(phone, "active")
        flash(f"Resumed alerts for {phone}.", "success")
    else:
        flash("Only active or paused recipients can be toggled.", "error")

    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/logs")
@login_required
def logs_json():
    return jsonify(get_recent_logs(20))


@admin_bp.route("/change-password", methods=["POST"])
@login_required
def change_password():
    current = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirm = request.form.get("confirm_password", "")

    stored = get_setting("admin_password") or ""

    if current != stored:
        flash("Current password is incorrect.", "error")
        return redirect(url_for("admin.dashboard"))

    if not new_password:
        flash("New password cannot be empty.", "error")
        return redirect(url_for("admin.dashboard"))

    if new_password != confirm:
        flash("New passwords do not match.", "error")
        return redirect(url_for("admin.dashboard"))

    update_setting("admin_password", new_password)
    flash("Password updated.", "success")
    return redirect(url_for("admin.dashboard"))


@twilio_bp.route("/twilio/inbound", methods=["POST"])
def twilio_inbound():
    """Twilio webhook for inbound SMS (no auth)."""
    from_number = request.form.get("From", "")
    body = request.form.get("Body", "")
    reply = handle_inbound_sms(from_number, body)
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Message>{escape(reply)}</Message></Response>"
    )
    return Response(twiml, mimetype="application/xml")
