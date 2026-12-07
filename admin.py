import csv
import io
import logging
import uuid
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, jsonify, request, send_file

import database
from chat import GENERIC_CHAT_ERROR, create_chat, send_with_fallback
from crud_routes import crud_bp

log = logging.getLogger("chatbot")

admin_bp = Blueprint("admin", __name__)
admin_bp.register_blueprint(crud_bp)   # hotels, rooms, guests and bookings pages and API (crud_routes.py)
HERE = Path(__file__).parent

CSV_COLUMNS = [
    ("id", "Reference"),
    ("enquiry_type", "Type"),
    ("full_name", "Guest name"),
    ("email", "Email"),
    ("phone", "Phone"),
    ("destination", "Destination / Hotel"),
    ("check_in", "Check-in / Event date"),
    ("check_out", "Check-out"),
    ("adults", "Adults / Guests"),
    ("children", "Children"),
    ("rooms", "Rooms"),
    ("event_type", "Event type"),
    ("special_requests", "Special requests"),
    ("status", "Status"),
    ("created_at", "Enquired at (UTC)"),    
]

FREE_TEXT_COLUMNS = {"full_name", "email", "destination", "event_type", "special_requests"}


def _private(response: Response) -> Response:
    """Personal data: never cache it, and keep it out of search engines."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@admin_bp.get("/admin/appointments")
def appointments_page():
    return _private(send_file(HERE / "admin.html"))


@admin_bp.get("/admin/api/appointments")
def appointments_api():
    try:
        items = database.list_appointments(request.args.get("q", ""), request.args.get("status", ""))
        counts = database.status_counts()
    except Exception:
        log.exception("[admin] could not load enquiries")
        return _private(jsonify(error="Could not load enquiries.")), 500
    return _private(jsonify(appointments=items, counts=counts))


@admin_bp.post("/admin/api/appointments/<int:booking_id>/status")
def appointment_status(booking_id: int):
    data = request.get_json(silent=True) or {}
    status = str(data.get("status") or "").strip().lower()
    if status not in database.VALID_STATUSES:
        return _private(jsonify(error="Invalid status.")), 400
    try:
        found = database.set_status(booking_id, status)
    except Exception:
        log.exception("[admin] could not update status")
        return _private(jsonify(error="Could not update the status.")), 500
    if not found:
        return _private(jsonify(error="Enquiry not found.")), 404
    return _private(jsonify(ok=True, id=booking_id, status=status))


def _csv_safe(value) -> str:
    """Stop spreadsheet formulas: a cell starting with = + - @ would otherwise run as a formula in Excel."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@admin_bp.get("/admin/appointments.csv")
def appointments_csv():
    try:
        items = database.list_appointments(request.args.get("q", ""), request.args.get("status", ""))
    except Exception:
        log.exception("[admin] could not export enquiries")
        return _private(Response("Could not export enquiries.", status=500, mimetype="text/plain"))

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([label for _, label in CSV_COLUMNS])
    for item in items:
        # Only free text typed by users needs formula protection. Phone, dates, numbers and status are
        # validated (digits and punctuation only), so they stay exactly as stored and readable.
        writer.writerow([_csv_safe(item.get(key)) if key in FREE_TEXT_COLUMNS else item.get(key) for key, _ in CSV_COLUMNS])

    filename = f"booking-enquiries-{datetime.now():%Y-%m-%d}.csv"
    response = Response(
        "﻿" + buffer.getvalue(),  # BOM so Excel shows Hindi and other non-English names correctly
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
    return _private(response)


# ---------------------------------------------------------------------------
# Staff assistant: answers questions from the LIVE enquiries database.
# The public chat in app.py always uses mode="guest", which has no way to read enquiries.
# ---------------------------------------------------------------------------
MAX_STAFF_SESSIONS = 100
MAX_STAFF_MESSAGE = 2000
_staff_sessions = {}          # session_id -> {"chat": ..., "model": ...}; in memory, cleared on restart


@admin_bp.post("/admin/api/chat")
def staff_chat():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    session_id = str(data.get("session_id") or uuid.uuid4())

    if not message or len(message) > MAX_STAFF_MESSAGE:
        return _private(jsonify(error=GENERIC_CHAT_ERROR, session_id=session_id)), 400

    try:
        session = _staff_sessions.get(session_id)
        if session is None:
            if len(_staff_sessions) >= MAX_STAFF_SESSIONS:       # drop the oldest conversation
                _staff_sessions.pop(next(iter(_staff_sessions)))
            session = _staff_sessions[session_id] = {"chat": create_chat(mode="staff"), "model": None}

        response, chat, active_model = send_with_fallback(
            session["chat"], message, session["model"], mode="staff"
        )
        session["chat"] = chat
        session["model"] = active_model
        return _private(jsonify(reply=response.text or "(no response)", session_id=session_id))
    except Exception:
        log.exception("[admin] staff chat failed")
        return _private(jsonify(error=GENERIC_CHAT_ERROR, session_id=session_id)), 500


@admin_bp.post("/admin/api/chat/reset")
def staff_chat_reset():
    data = request.get_json(silent=True) or {}
    _staff_sessions.pop(str(data.get("session_id") or ""), None)
    return _private(jsonify(ok=True))