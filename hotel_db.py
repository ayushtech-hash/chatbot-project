"""Hotels, rooms, guests and bookings: tables, validation, CRUD and room availability.

Lives in the same SQLite file as the booking enquiries (database.DB_PATH). Prices are whole rupees (INR).
Every error the UI should show is raised as DbError(message, http_status).
"""
import logging
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import database
from database import EMAIL_RE, PHONE_CHARS_RE, _clean, _like, _parse_date, _to_int, now_local

log = logging.getLogger("chatbot")

ENTITIES = ("hotels", "rooms", "guests", "bookings")

ROOM_STATUSES = ("available", "maintenance", "out_of_service")
BOOKING_STATUSES = ("confirmed", "checked_in", "checked_out", "cancelled")
BLOCKING_STATUSES = ("confirmed", "checked_in")      # these hold the room for the dates
MAX_NIGHTS = database.MAX_NIGHTS
MAX_LIST_ROWS = 500


class DbError(Exception):
    """A problem the person using the UI can understand. `status` is the HTTP status to return."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------
# Connection. Foreign keys are switched on for every connection (SQLite has them off by default).
# Writes run inside BEGIN IMMEDIATE, so two people booking the same room at once cannot both succeed.
# ---------------------------------------------------------------------------
@contextmanager
def _conn(write: bool = False):
    conn = sqlite3.connect(database.DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.execute("COMMIT")
    except BaseException:
        if write:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create the tables if they do not exist yet. Safe to call repeatedly."""
    with _conn(write=True) as conn:
        for statement in _SCHEMA:
            conn.execute(statement)


_SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS hotels (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL,
        city        TEXT NOT NULL,
        country     TEXT NOT NULL DEFAULT 'India',
        address     TEXT NOT NULL DEFAULT '',
        phone       TEXT NOT NULL DEFAULT '',
        email       TEXT NOT NULL DEFAULT '',
        star_rating INTEGER CHECK (star_rating IS NULL OR star_rating BETWEEN 1 AND 5),
        active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        created_at  TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_hotels_name_city ON hotels (lower(name), lower(city))",
    """
    CREATE TABLE IF NOT EXISTS rooms (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        hotel_id        INTEGER NOT NULL REFERENCES hotels(id) ON DELETE RESTRICT,
        room_number     TEXT NOT NULL,
        room_type       TEXT NOT NULL,
        capacity        INTEGER NOT NULL CHECK (capacity BETWEEN 1 AND 20),
        price_per_night INTEGER NOT NULL CHECK (price_per_night > 0),   -- whole rupees (INR)
        status          TEXT NOT NULL DEFAULT 'available'
                        CHECK (status IN ('available', 'maintenance', 'out_of_service')),
        notes           TEXT NOT NULL DEFAULT '',
        created_at      TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_rooms_hotel_number ON rooms (hotel_id, lower(room_number))",
    """
    CREATE TABLE IF NOT EXISTS guests (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name  TEXT NOT NULL,
        email      TEXT NOT NULL,
        phone      TEXT NOT NULL,
        notes      TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_guests_email ON guests (lower(email))",
    """
    CREATE TABLE IF NOT EXISTS bookings (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guest_id    INTEGER NOT NULL REFERENCES guests(id) ON DELETE RESTRICT,
        room_id     INTEGER NOT NULL REFERENCES rooms(id)  ON DELETE RESTRICT,
        check_in    TEXT NOT NULL,                 -- YYYY-MM-DD
        check_out   TEXT NOT NULL,                 -- YYYY-MM-DD (the guest leaves this morning, so the night is free)
        adults      INTEGER NOT NULL CHECK (adults >= 1),
        children    INTEGER NOT NULL DEFAULT 0 CHECK (children >= 0),
        status      TEXT NOT NULL DEFAULT 'confirmed'
                    CHECK (status IN ('confirmed', 'checked_in', 'checked_out', 'cancelled')),
        total_price INTEGER NOT NULL CHECK (total_price >= 0),   -- nights x the room price when booked (INR)
        notes       TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL,
        CHECK (check_out > check_in)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_bookings_room_dates ON bookings (room_id, check_in, check_out)",
    "CREATE INDEX IF NOT EXISTS idx_bookings_guest ON bookings (guest_id)",
]


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _entity(name: str) -> str:
    if name not in ENTITIES:
        raise DbError("Unknown item type.", 404)
    return name


def _text(data, key, label, minimum, maximum, required=True) -> str:
    value = _clean(data.get(key))
    if not value:
        if required:
            raise DbError(f"{label} is required.")
        return ""
    if not (minimum <= len(value) <= maximum):
        raise DbError(f"{label} must be between {minimum} and {maximum} characters.")
    return value


def _number(data, key, label, minimum, maximum, default=None) -> int:
    n = _to_int(data.get(key), default)
    if n is None or not (minimum <= n <= maximum):
        raise DbError(f"{label} must be a whole number between {minimum} and {maximum}.")
    return n


def _phone(value, label="Phone", required=True) -> str:
    tel = _clean(value)
    if not tel:
        if required:
            raise DbError(f"{label} is required.")
        return ""
    digits = re.sub(r"\D", "", tel)
    if not PHONE_CHARS_RE.match(tel) or not (7 <= len(digits) <= 15):
        raise DbError(f"{label} does not look valid (7 to 15 digits, ideally with the country code).")
    return tel


def _email(value, required=True) -> str:
    mail = _clean(value).lower()
    if not mail:
        if required:
            raise DbError("Email is required.")
        return ""
    if len(mail) > 254 or not EMAIL_RE.match(mail):
        raise DbError("The email address does not look valid.")
    return mail


def _choice(data, key, label, allowed, default):
    value = _clean(data.get(key)).lower() or default
    if value not in allowed:
        raise DbError(f"{label} must be one of: {', '.join(allowed)}.")
    return value


def _nights(check_in: str, check_out: str) -> int:
    return (_parse_date(check_out) - _parse_date(check_in)).days


def _dates(data) -> tuple:
    d_in, d_out = _parse_date(_clean(data.get("check_in"))), _parse_date(_clean(data.get("check_out")))
    if d_in is None:
        raise DbError("The check-in date could not be understood.")
    if d_out is None:
        raise DbError("The check-out date could not be understood.")
    if d_out <= d_in:
        raise DbError("The check-out date must be after the check-in date.")
    if (d_out - d_in).days > MAX_NIGHTS:
        raise DbError(f"A booking can be at most {MAX_NIGHTS} nights.")
    return d_in.isoformat(), d_out.isoformat()


# ---------------------------------------------------------------------------
# Validation per item type. Each returns the clean column values to store.
# ---------------------------------------------------------------------------
def _validate_hotel(data, conn, existing=None) -> dict:
    star = data.get("star_rating")
    return {
        "name": _text(data, "name", "Hotel name", 2, 100),
        "city": _text(data, "city", "City", 2, 80),
        "country": _text(data, "country", "Country", 2, 60, required=False) or "India",
        "address": _text(data, "address", "Address", 2, 200, required=False),
        "phone": _phone(data.get("phone"), required=False),
        "email": _email(data.get("email"), required=False),
        "star_rating": None if star in (None, "") else _number(data, "star_rating", "Star rating", 1, 5),
        "active": 0 if str(data.get("active", 1)).strip().lower() in ("0", "false", "no", "") else 1,
    }


def _validate_room(data, conn, existing=None) -> dict:
    hotel_id = _number(data, "hotel_id", "Hotel", 1, 10**9)
    if not conn.execute("SELECT 1 FROM hotels WHERE id = ?", (hotel_id,)).fetchone():
        raise DbError("The selected hotel does not exist.")
    return {
        "hotel_id": hotel_id,
        "room_number": _text(data, "room_number", "Room number", 1, 20),
        "room_type": _text(data, "room_type", "Room type", 2, 50),
        "capacity": _number(data, "capacity", "Capacity", 1, 20),
        "price_per_night": _number(data, "price_per_night", "Price per night (INR)", 1, 1_000_000),
        "status": _choice(data, "status", "Status", ROOM_STATUSES, "available"),
        "notes": _text(data, "notes", "Notes", 1, 300, required=False),
    }


def _validate_guest(data, conn, existing=None) -> dict:
    name = _text(data, "full_name", "Full name", 2, 100)
    if not re.search(r"[^\W\d_]", name):
        raise DbError("The full name looks incomplete.")
    return {
        "full_name": name,
        "email": _email(data.get("email")),
        "phone": _phone(data.get("phone")),
        "notes": _text(data, "notes", "Notes", 1, 500, required=False),
    }


def _validate_booking(data, conn, existing=None) -> dict:
    guest_id = _number(data, "guest_id", "Guest", 1, 10**9)
    if not conn.execute("SELECT 1 FROM guests WHERE id = ?", (guest_id,)).fetchone():
        raise DbError("The selected guest does not exist.")
    room_id = _number(data, "room_id", "Room", 1, 10**9)
    room = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    if not room:
        raise DbError("The selected room does not exist.")

    check_in, check_out = _dates(data)
    adults = _number(data, "adults", "Adults", 1, 20, default=1)
    children = _number(data, "children", "Children", 0, 20, default=0)
    status = _choice(data, "status", "Status", BOOKING_STATUSES, "confirmed")
    notes = _text(data, "notes", "Notes", 1, 300, required=False)

    if adults + children > room["capacity"]:
        raise DbError(f"Room {room['room_number']} sleeps {room['capacity']} guests, but {adults + children} were entered.", 409)

    if status in BLOCKING_STATUSES:
        booking_id = existing["id"] if existing else None
        moved = (existing is None or existing["room_id"] != room_id or existing["check_in"] != check_in
                 or existing["check_out"] != check_out or existing["status"] not in BLOCKING_STATUSES)
        if moved and room["status"] != "available":
            raise DbError(f"Room {room['room_number']} cannot be booked (status: {room['status'].replace('_', ' ')}).", 409)
        if existing is None and status == "confirmed" and check_in < now_local().date().isoformat():
            raise DbError("A new confirmed booking cannot start in the past.")
        clash = conn.execute(
            "SELECT id, check_in, check_out FROM bookings WHERE room_id = ? AND status IN ('confirmed', 'checked_in') "
            "AND check_in < ? AND check_out > ? AND (? IS NULL OR id != ?) LIMIT 1",
            (room_id, check_out, check_in, booking_id, booking_id),
        ).fetchone()
        if clash:
            raise DbError(f"Room {room['room_number']} is already booked from {clash['check_in']} to {clash['check_out']} "
                          f"(booking #{clash['id']}).", 409)

    # The total is fixed when the booking is made or when its room or dates change.
    if existing and (existing["room_id"], existing["check_in"], existing["check_out"]) == (room_id, check_in, check_out):
        total = existing["total_price"]
    else:
        total = _nights(check_in, check_out) * room["price_per_night"]

    return {"guest_id": guest_id, "room_id": room_id, "check_in": check_in, "check_out": check_out,
            "adults": adults, "children": children, "status": status, "total_price": total, "notes": notes}


_VALIDATORS = {"hotels": _validate_hotel, "rooms": _validate_room, "guests": _validate_guest, "bookings": _validate_booking}
_TABLE = {"hotels": "hotels", "rooms": "rooms", "guests": "guests", "bookings": "bookings"}
_DUPLICATE = {
    "hotels": "A hotel with this name already exists in that city.",
    "rooms": "This hotel already has a room with that number.",
    "guests": "A guest with this email already exists.",
    "bookings": "This booking conflicts with an existing record.",
}


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
_SELECT = {
    "hotels": """
        SELECT h.*, (SELECT COUNT(*) FROM rooms r WHERE r.hotel_id = h.id) AS room_count
        FROM hotels h""",
    "rooms": """
        SELECT r.*, h.name AS hotel_name, h.city AS hotel_city
        FROM rooms r JOIN hotels h ON h.id = r.hotel_id""",
    "guests": """
        SELECT g.*, (SELECT COUNT(*) FROM bookings b WHERE b.guest_id = g.id) AS booking_count
        FROM guests g""",
    "bookings": """
        SELECT b.*, g.full_name AS guest_name, g.email AS guest_email,
               r.room_number, r.room_type, r.hotel_id, h.name AS hotel_name,
               CAST(julianday(b.check_out) - julianday(b.check_in) AS INTEGER) AS nights
        FROM bookings b
        JOIN guests g ON g.id = b.guest_id
        JOIN rooms r  ON r.id = b.room_id
        JOIN hotels h ON h.id = r.hotel_id""",
}
_ALIAS = {"hotels": "h", "rooms": "r", "guests": "g", "bookings": "b"}
_ORDER = {
    "hotels": "h.name COLLATE NOCASE",
    "rooms": "h.name COLLATE NOCASE, r.room_number COLLATE NOCASE",
    "guests": "g.full_name COLLATE NOCASE",
    "bookings": "b.check_in DESC, b.id DESC",
}
_SEARCH = {
    "hotels": ["h.name", "h.city", "h.country", "h.address"],
    "rooms": ["r.room_number", "r.room_type", "h.name", "h.city", "r.notes"],
    "guests": ["g.full_name", "g.email", "g.phone", "g.notes"],
    "bookings": ["g.full_name", "g.email", "h.name", "r.room_number", "r.room_type", "b.notes"],
}


def _filters(entity: str, q: str, filters: dict):
    where, params = [], []
    q = _clean(q)
    if q:
        parts = [f"{col} LIKE ? ESCAPE '\\'" for col in _SEARCH[entity]]
        params += [_like(q)] * len(parts)
        if q.lstrip("#").isdigit():
            parts.append(f"{_ALIAS[entity]}.id = ?")
            params.append(int(q.lstrip("#")))
        where.append("(" + " OR ".join(parts) + ")")

    def eq(column, value):
        if value not in (None, ""):
            where.append(f"{column} = ?")
            params.append(value)

    if entity == "hotels":
        eq("h.active", {"1": 1, "true": 1, "0": 0, "false": 0}.get(str(filters.get("active", "")).lower()))
    elif entity == "rooms":
        eq("r.hotel_id", _to_int(filters.get("hotel_id"), None))
        status = _clean(filters.get("status")).lower()
        eq("r.status", status if status in ROOM_STATUSES else None)
    elif entity == "bookings":
        eq("r.hotel_id", _to_int(filters.get("hotel_id"), None))
        eq("b.guest_id", _to_int(filters.get("guest_id"), None))
        status = _clean(filters.get("status")).lower()
        eq("b.status", status if status in BOOKING_STATUSES else None)
    return where, params


def list_items(entity: str, q: str = "", limit: int = MAX_LIST_ROWS, **filters) -> list:
    entity = _entity(entity)
    where, params = _filters(entity, q, filters)
    sql = _SELECT[entity] + (" WHERE " + " AND ".join(where) if where else "")
    sql += f" ORDER BY {_ORDER[entity]} LIMIT ?"
    params.append(max(1, min(int(limit or MAX_LIST_ROWS), MAX_LIST_ROWS)))
    with _conn() as conn:
        return [dict(row) for row in conn.execute(sql, params)]



def get_item(entity: str, item_id: int) -> dict:
    entity = _entity(entity)
    with _conn() as conn:
        row = conn.execute(f"{_SELECT[entity]} WHERE {_ALIAS[entity]}.id = ?", (item_id,)).fetchone()
    if not row:
        raise DbError("Not found.", 404)
    return dict(row)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def create_item(entity: str, data: dict) -> dict:
    entity = _entity(entity)
    try:
        with _conn(write=True) as conn:
            clean = _VALIDATORS[entity](data, conn)
            clean["created_at"] = _now_utc()
            columns = ", ".join(clean)
            marks = ", ".join(f":{c}" for c in clean)
            new_id = conn.execute(f"INSERT INTO {_TABLE[entity]} ({columns}) VALUES ({marks})", clean).lastrowid
    except sqlite3.IntegrityError as e:
        raise DbError(_DUPLICATE[entity] if "UNIQUE" in str(e) else "That change is not allowed.", 409)
    log.warning("[%s] created #%s", entity, new_id)       # id only, never personal details
    return get_item(entity, new_id)


def update_item(entity: str, item_id: int, data: dict) -> dict:
    entity = _entity(entity)
    try:
        with _conn(write=True) as conn:
            existing = conn.execute(f"SELECT * FROM {_TABLE[entity]} WHERE id = ?", (item_id,)).fetchone()
            if not existing:
                raise DbError("Not found.", 404)
            existing = dict(existing)
            merged = {**{k: v for k, v in existing.items() if k not in ("id", "created_at")}, **data}
            clean = _VALIDATORS[entity](merged, conn, existing)
            assignments = ", ".join(f"{c} = :{c}" for c in clean)
            conn.execute(f"UPDATE {_TABLE[entity]} SET {assignments} WHERE id = :_id", {**clean, "_id": item_id})
    except sqlite3.IntegrityError as e:
        raise DbError(_DUPLICATE[entity] if "UNIQUE" in str(e) else "That change is not allowed.", 409)
    log.warning("[%s] updated #%s", entity, item_id)
    return get_item(entity, item_id)


def delete_item(entity: str, item_id: int) -> None:
    entity = _entity(entity)
    blockers = {
        "hotels": ("SELECT COUNT(*) FROM rooms WHERE hotel_id = ?",
                   "This hotel still has {n} room(s). Delete its rooms first, or mark the hotel inactive instead."),
        "rooms": ("SELECT COUNT(*) FROM bookings WHERE room_id = ?",
                  "This room has {n} booking(s) on record. Set the room to 'out of service' instead, or cancel its bookings."),
        "guests": ("SELECT COUNT(*) FROM bookings WHERE guest_id = ?",
                   "This guest has {n} booking(s) on record, so they cannot be deleted."),
    }
    try:
        with _conn(write=True) as conn:
            if not conn.execute(f"SELECT 1 FROM {_TABLE[entity]} WHERE id = ?", (item_id,)).fetchone():
                raise DbError("Not found.", 404)
            if entity in blockers:
                sql, message = blockers[entity]
                n = conn.execute(sql, (item_id,)).fetchone()[0]
                if n:
                    raise DbError(message.format(n=n), 409)
            conn.execute(f"DELETE FROM {_TABLE[entity]} WHERE id = ?", (item_id,))
    except sqlite3.IntegrityError:
        raise DbError("This record is still in use, so it cannot be deleted.", 409)
    log.warning("[%s] deleted #%s", entity, item_id)


# ---------------------------------------------------------------------------
# Availability: the one place that decides whether a room is free for a stay.
# A room is free when it can be sold (status 'available'), sleeps enough guests, and no confirmed or
# checked-in booking overlaps the dates. Check-out day is free: a stay 10 to 12 does not block 12 to 14.
# ---------------------------------------------------------------------------
def find_room_availability(hotel_id: int, status: str = "", check_in: str = "",
                           check_out: str = "", guests: int = 0,
                           exclude_booking_id: int = 0) -> dict:
    """List rooms for one hotel, optionally filtered by status and stay dates."""
    hotel_id = _to_int(hotel_id, None)
    if hotel_id is None:
        raise DbError("Please choose a hotel.")

    status = _clean(status).lower()
    if status and status not in ROOM_STATUSES:
        raise DbError("Room status must be one of: available, maintenance, out_of_service.")

    guests = max(0, _to_int(guests, 0) or 0)
    exclude = _to_int(exclude_booking_id, None)
    has_dates = bool(_clean(check_in) or _clean(check_out))
    d_in = d_out = None
    nights = 0

    if has_dates:
        d_in, d_out = _dates({"check_in": check_in, "check_out": check_out})
        nights = _nights(d_in, d_out)

    with _conn() as conn:
        hotel = conn.execute(
            "SELECT id, name, city, country, active FROM hotels WHERE id = ?",
            (hotel_id,),
        ).fetchone()
        if not hotel:
            raise DbError("The selected hotel does not exist.", 404)

        where = ["r.hotel_id = :hotel"]
        params = {"hotel": hotel_id}

        if status:
            where.append("r.status = :status")
            params["status"] = status

        if guests:
            where.append("r.capacity >= :guests")
            params["guests"] = guests

        if has_dates:
            where.extend([
                "r.status = 'available'",
                "NOT EXISTS ("
                "SELECT 1 FROM bookings b "
                "WHERE b.room_id = r.id AND b.status IN ('confirmed', 'checked_in') "
                "AND b.check_in < :out AND b.check_out > :in "
                "AND (:exclude IS NULL OR b.id != :exclude)"
                ")",
            ])
            params.update({"out": d_out, "in": d_in, "exclude": exclude})

        sql = (
            "SELECT r.* FROM rooms r WHERE " + " AND ".join(where)
            + " ORDER BY r.status, r.price_per_night, r.room_number COLLATE NOCASE"
        )
        rows = [dict(row) for row in conn.execute(sql, params).fetchall()]

    if has_dates:
        for room in rows:
            room["nights"] = nights
            room["total_price"] = nights * room["price_per_night"]

    return {
        "hotel": dict(hotel),
        "date_availability": has_dates,
        "check_in": d_in if d_in else "",
        "check_out": d_out if d_out else "",
        "status_filter": status,
        "total_matches": len(rows),
        "rooms": rows,
    }


def available_rooms(hotel_id, check_in: str, check_out: str, guests: int = 0, exclude_booking_id=None) -> list:
    hotel_id = _to_int(hotel_id, None)
    if hotel_id is None:
        raise DbError("Please choose a hotel.")
    d_in, d_out = _dates({"check_in": check_in, "check_out": check_out})
    guests = max(0, _to_int(guests, 0) or 0)
    exclude = _to_int(exclude_booking_id, None)
    nights = _nights(d_in, d_out)
    with _conn() as conn:
        rows = conn.execute(
            """
            SELECT r.* FROM rooms r
            WHERE r.hotel_id = :hotel AND r.status = 'available' AND r.capacity >= :guests
              AND NOT EXISTS (
                  SELECT 1 FROM bookings b
                  WHERE b.room_id = r.id AND b.status IN ('confirmed', 'checked_in')
                    AND b.check_in < :out AND b.check_out > :in
                    AND (:exclude IS NULL OR b.id != :exclude))
            ORDER BY r.price_per_night, r.room_number COLLATE NOCASE
            """,
            {"hotel": hotel_id, "guests": guests, "out": d_out, "in": d_in, "exclude": exclude},
        ).fetchall()
    return [{**dict(r), "nights": nights, "total_price": nights * r["price_per_night"]} for r in rows]