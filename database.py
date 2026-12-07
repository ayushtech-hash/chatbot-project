import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("chatbot")

# Where the database file lives. Override with ENQUIRIES_DB (or the old APPOINTMENTS_DB) in .env.
DB_PATH = Path(
    os.environ.get("ENQUIRIES_DB")
    or os.environ.get("APPOINTMENTS_DB")
    or Path(__file__).parent / "enquiries.db"
)

# Time zone used to understand "today", "tomorrow" and to reject dates in the past.
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Kolkata")

MAX_DAYS_AHEAD = 365      # how far ahead a stay or event may be requested
MAX_NIGHTS = 90           # Radisson online bookings allow at most 90 nights
ENQUIRY_TYPES = ("stay", "event")


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(TIMEZONE)
    except Exception:  # tz database missing (e.g. some Windows setups): fall back to India time
        return timezone(timedelta(hours=5, minutes=30))


def now_local() -> datetime:
    """Current date and time in the configured time zone (naive, for easy comparison)."""
    return datetime.now(_tz()).replace(tzinfo=None)


@contextmanager
def _db():
    """Open the database, commit on success, roll back on error, and always close the connection."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    """Create the table (and the duplicate guard) if they do not exist yet. Safe to call repeatedly.

    This uses a NEW table (booking_enquiries), so an old `appointments` table in the same file is left
    untouched and there is nothing to migrate.
    """
    with _db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS booking_enquiries (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                enquiry_type     TEXT NOT NULL DEFAULT 'stay',   -- 'stay' or 'event'
                full_name        TEXT NOT NULL,
                email            TEXT NOT NULL,
                phone            TEXT NOT NULL,
                destination      TEXT NOT NULL,                  -- city or hotel name
                check_in         TEXT NOT NULL,                  -- YYYY-MM-DD (the event date for events)
                check_out        TEXT NOT NULL DEFAULT '',       -- YYYY-MM-DD (empty for most events)
                adults           INTEGER NOT NULL DEFAULT 1,     -- expected guests for events
                children         INTEGER NOT NULL DEFAULT 0,
                rooms            INTEGER,                        -- NULL for events
                event_type       TEXT NOT NULL DEFAULT '',       -- e.g. wedding, conference (events only)
                special_requests TEXT NOT NULL DEFAULT '',
                status           TEXT NOT NULL DEFAULT 'new',
                created_at       TEXT NOT NULL                   -- UTC, ISO format
            )
            """
        )
        # The same email cannot submit the same enquiry (hotel, dates, type) twice.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_enquiries_unique "
            "ON booking_enquiries (lower(email), lower(destination), check_in, check_out, enquiry_type)"
        )


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
PHONE_CHARS_RE = re.compile(r"^\+?[\d\s().-]+$")


def _clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _parse_date(text: str):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _to_int(value, default):
    """Whole number from a number or text. Empty -> default. Not a whole number -> None (invalid)."""
    if value is None or str(value).strip() == "":   # note: 0 is a real value, not "empty"
        return default
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        return None


def validate(full_name, email, phone, destination, check_in, check_out="",
             adults=1, children=0, rooms=1, special_requests="",
             enquiry_type="stay", event_type=""):
    """Return (clean_values, errors). `errors` is a list of plain-English problems for the user."""
    errors = []
    name = _clean(full_name)
    mail = _clean(email).lower()
    tel = _clean(phone)
    place = _clean(destination)
    notes = _clean(special_requests)
    kind = _clean(enquiry_type).lower() or "stay"
    ev_type = _clean(event_type)

    if kind not in ENQUIRY_TYPES:
        errors.append("The enquiry type must be either a stay or an event.")
        kind = "stay"
    is_event = kind == "event"

    # ---- contact details ----
    if not (2 <= len(name) <= 100) or not re.search(r"[^\W\d_]", name):
        errors.append("The full name looks incomplete.")
    if len(mail) > 254 or not EMAIL_RE.match(mail):
        errors.append("The email address does not look valid.")
    digits = re.sub(r"\D", "", tel)
    if not PHONE_CHARS_RE.match(tel) or not (7 <= len(digits) <= 15):
        errors.append("The phone number does not look valid (it should have 7 to 15 digits, ideally with the country code).")

    # ---- where ----
    if not (2 <= len(place) <= 150):
        errors.append("Please give the destination or hotel name.")
    if len(notes) > 500:
        errors.append("The special requests are too long. Please keep them under 500 characters.")

    # ---- dates ----
    today = now_local().date()
    in_text, out_text = _clean(check_in), _clean(check_out)
    d_in = _parse_date(in_text)
    d_out = _parse_date(out_text) if out_text else None
    in_label = "event date" if is_event else "check-in date"

    if d_in is None:
        errors.append(f"The {in_label} could not be understood.")
    elif d_in < today:
        errors.append(f"The {in_label} must be today or in the future.")
    elif d_in > today + timedelta(days=MAX_DAYS_AHEAD):
        errors.append(f"The {in_label} is too far ahead. Please choose a date within the next year.")
    elif is_event:
        if out_text and d_out is None:
            errors.append("The event end date could not be understood.")
        elif d_out is not None and d_out < d_in:
            errors.append("The event end date cannot be before the event date.")
    else:
        if not out_text:
            errors.append("Please give a check-out date.")
        elif d_out is None:
            errors.append("The check-out date could not be understood.")
        elif d_out <= d_in:
            errors.append("The check-out date must be after the check-in date.")
        elif (d_out - d_in).days > MAX_NIGHTS:
            errors.append(f"Online bookings allow a maximum of {MAX_NIGHTS} nights. For a longer stay, please call customer care.")

    # ---- guests and rooms ----
    n_adults = _to_int(adults, 1)
    n_children = _to_int(children, 0)
    n_rooms = _to_int(rooms, 1)

    if is_event:
        if n_adults is None or not (1 <= n_adults <= 5000):
            errors.append("The expected number of guests should be between 1 and 5000.")
        if not (2 <= len(ev_type) <= 100):
            errors.append("Please say what type of event it is (for example wedding or conference).")
        n_children, n_rooms = 0, None
    else:
        if n_adults is None or not (1 <= n_adults <= 50):
            errors.append("The number of adults should be between 1 and 50.")
        if n_children is None or not (0 <= n_children <= 50):
            errors.append("The number of children should be between 0 and 50.")
        if n_rooms is None or not (1 <= n_rooms <= 30):
            errors.append("The number of rooms should be between 1 and 30.")
        ev_type = ""

    clean = dict(
        enquiry_type=kind, full_name=name, email=mail, phone=tel, destination=place,
        check_in=in_text, check_out=out_text, adults=n_adults, children=n_children, rooms=n_rooms,
        event_type=ev_type, special_requests=notes,
    )
    return clean, errors


def save_booking_enquiry(full_name, email, phone, destination, check_in, check_out="",
                         adults=1, children=0, rooms=1, special_requests="",
                         enquiry_type="stay", event_type=""):
    """Validate and store one booking enquiry. Returns a small dict the chatbot can read back to the user."""
    clean, errors = validate(full_name, email, phone, destination, check_in, check_out,
                             adults, children, rooms, special_requests, enquiry_type, event_type)
    if errors:
        return {"status": "error", "message": " ".join(errors)}

    try:
        with _db() as conn:
            cur = conn.execute(
                "INSERT INTO booking_enquiries "
                "(enquiry_type, full_name, email, phone, destination, check_in, check_out, "
                " adults, children, rooms, event_type, special_requests, created_at) "
                "VALUES (:enquiry_type, :full_name, :email, :phone, :destination, :check_in, :check_out, "
                " :adults, :children, :rooms, :event_type, :special_requests, :created_at)",
                {**clean, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
            )
            booking_id = cur.lastrowid
    except sqlite3.IntegrityError:
        return {"status": "error", "message": "An enquiry with this email for the same hotel and dates already exists."}
    except sqlite3.Error:
        log.exception("[enquiry] database error")  # no personal details in the log
        return {"status": "error", "message": "The enquiry could not be saved right now. Please try again later."}

    log.warning("[enquiry] saved enquiry #%s", booking_id)  # id only, never personal details
    return {"status": "saved", "booking_id": booking_id}


# ---------------------------------------------------------------------------
# Reading and managing enquiries (used by the admin page in admin.py).
# The function names are unchanged on purpose, so admin.py keeps working.
# ---------------------------------------------------------------------------
VALID_STATUSES = ("new", "contacted", "done", "cancelled")


def _like(text: str) -> str:
    """Turn user text into a safe LIKE pattern (so % and _ are searched literally)."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _status_key(status: str) -> str:
    """Accept the label staff use ("completed") as well as the stored value ("done")."""
    status = (status or "").strip().lower()
    return "done" if status == "completed" else status


def _where(q: str = "", status: str = "", upcoming_days: int = 0):
    """Build the WHERE clauses shared by the admin page and the staff assistant."""
    where, params = [], []

    status = _status_key(status)
    if status in VALID_STATUSES:
        where.append("status = ?")
        params.append(status)

    q = _clean(q)
    if q:
        columns = ("full_name", "email", "phone", "destination", "event_type", "special_requests")
        parts = [f"{c} LIKE ? ESCAPE '\\'" for c in columns]
        values = [_like(q)] * len(columns)
        compact = re.sub(r"[\s().-]", "", q)
        if re.fullmatch(r"\+?\d{3,}", compact):  # phone typed without spaces still matches "+91 98765 43210"
            parts.append("replace(replace(replace(replace(replace(phone,' ',''),'-',''),'(',''),')',''),'.','') LIKE ? ESCAPE '\\'")
            values.append(_like(compact))
        ref = q.lstrip("#")
        if ref.isdigit():
            parts.append("id = ?")
            values.append(int(ref))
        where.append("(" + " OR ".join(parts) + ")")
        params += values

    try:
        days = int(upcoming_days or 0)
    except (TypeError, ValueError):
        days = 0
    if days > 0:  # check-ins (or events) starting from today up to `days` days ahead
        today = now_local().date()
        where.append("check_in >= ? AND check_in <= ?")
        params += [today.isoformat(), (today + timedelta(days=days)).isoformat()]
        if status not in VALID_STATUSES:
            where.append("status != 'cancelled'")
    return where, params


def list_appointments(q: str = "", status: str = "", limit: int = 1000, upcoming_days: int = 0) -> list:
    """Enquiries, newest first. `q` searches name, email, phone, hotel, event type, requests and reference."""
    where, params = _where(q, status, upcoming_days)
    sql = "SELECT * FROM booking_enquiries"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY check_in ASC, id ASC LIMIT ?" if upcoming_days else " ORDER BY id DESC LIMIT ?"   
    params.append(int(limit))

    with _db() as conn:
        return [dict(row) for row in conn.execute(sql, params)]


def status_counts() -> dict:
    """How many enquiries there are in total and per status."""
    counts = {s: 0 for s in VALID_STATUSES}
    with _db() as conn:
        for row in conn.execute("SELECT status, COUNT(*) AS n FROM booking_enquiries GROUP BY status"):
            counts[row["status"]] = row["n"]
    counts["all"] = sum(counts[s] for s in VALID_STATUSES)
    return counts


def set_status(booking_id: int, status: str) -> bool:
    """Change an enquiry's status. Returns False if the status is invalid or the enquiry does not exist."""
    if status not in VALID_STATUSES:
        return False
    with _db() as conn:
        cur = conn.execute("UPDATE booking_enquiries SET status = ? WHERE id = ?", (status, int(booking_id)))
        return cur.rowcount == 1



# ---------------------------------------------------------------------------
# Read-only lookups for the STAFF assistant (see chat.py). Never expose these to the public chat.
# ---------------------------------------------------------------------------
MAX_BOT_ROWS = 10                    # keeps one answer small, however broad the question
STATUS_LABELS = {"new": "new", "contacted": "contacted", "done": "completed", "cancelled": "cancelled"}


def _local_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(_tz()).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


def _bot_row(row: dict) -> dict:
    """The fields the assistant is allowed to see, with the status in the words staff use."""
    return {
        "reference": row["id"],
        "type": row["enquiry_type"],
        "guest_name": row["full_name"],
        "email": row["email"],
        "phone": row["phone"],
        "destination": row["destination"],
        "check_in": row["check_in"],            # the event date for events
        "check_out": row["check_out"] or None,
        "adults": row["adults"],                 # expected guests for events
        "children": row["children"],
        "rooms": row["rooms"],  
        "event_type": row["event_type"] or None,
        "special_requests": row["special_requests"] or None,
        "status": STATUS_LABELS.get(row["status"], row["status"]),
        "enquired_at": _local_time(row["created_at"]),
    }


def get_enquiry(booking_id) -> dict | None:
    """One enquiry by reference number, or None."""
    try:
        booking_id = int(str(booking_id).lstrip("#").strip())
    except ValueError:
        return None
    with _db() as conn:
        row = conn.execute("SELECT * FROM booking_enquiries WHERE id = ?", (booking_id,)).fetchone()
    return _bot_row(dict(row)) if row else None


def find_enquiries(q: str = "", status: str = "", upcoming_days: int = 0, limit: int = MAX_BOT_ROWS) -> dict:
    """Matching enquiries (at most MAX_BOT_ROWS) plus the total number of matches."""
    limit = max(1, min(int(limit or MAX_BOT_ROWS), MAX_BOT_ROWS))
    where, params = _where(q, status, upcoming_days)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    order = "check_in ASC, id ASC" if upcoming_days else "id DESC"
    with _db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM booking_enquiries" + clause, params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM booking_enquiries{clause} ORDER BY {order} LIMIT ?", params + [limit]
        ).fetchall()
    return {"total_matches": total, "shown": len(rows), "enquiries": [_bot_row(dict(r)) for r in rows]}


def enquiry_stats() -> dict:
    """Totals per status, enquiries received today, and check-ins in the next 7 days."""
    counts = status_counts()
    today = now_local().date()
    start_utc = (datetime.combine(today, dtime.min, tzinfo=_tz())
                 .astimezone(timezone.utc).isoformat(timespec="seconds"))
    with _db() as conn:
        received_today = conn.execute(
            "SELECT COUNT(*) FROM booking_enquiries WHERE created_at >= ?", (start_utc,)
        ).fetchone()[0]
        upcoming = conn.execute(
            "SELECT COUNT(*) FROM booking_enquiries WHERE check_in >= ? AND check_in <= ? AND status != 'cancelled'",
            (today.isoformat(), (today + timedelta(days=7)).isoformat()),
        ).fetchone()[0]
    return {
        "total": counts["all"],
        "new": counts["new"],
        "contacted": counts["contacted"],
        "completed": counts["done"],
        "cancelled": counts["cancelled"],
        "received_today": received_today,
        "check_ins_next_7_days": upcoming,
        "as_of": now_local().strftime("%Y-%m-%d %H:%M") + f" ({TIMEZONE})",
    }