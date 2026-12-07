"""Web routes for managing hotels, rooms, guests and bookings. All logic lives in hotel_db.py.

Registered from admin.py (admin_bp.register_blueprint), so app.py does not change.
"""
import logging
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

import hotel_db

log = logging.getLogger("chatbot")
HERE = Path(__file__).parent

crud_bp = Blueprint("crud", __name__)
hotel_db.init_db()


def _private(response):
    """Guest data: never cache it, and keep it out of search engines."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _json(payload, status=200):
    return _private(jsonify(payload)), status


def _guard(handler):
    """Turn DbError into a clean JSON error, and anything unexpected into a generic 500."""
    def wrapped(*args, **kwargs):
        try:
            return handler(*args, **kwargs)
        except hotel_db.DbError as e:
            return _json({"error": e.message}, e.status)
        except Exception:
            log.exception("[crud] unexpected error")
            return _json({"error": "Something went wrong. Please try again."}, 500)
    wrapped.__name__ = handler.__name__
    return wrapped


def _body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise hotel_db.DbError("The request was not understood.")
    return data


@crud_bp.get("/admin/manage")
def manage_page():
    return _private(send_file(HERE / "crud.html"))


def _register(entity: str) -> None:
    base = f"/admin/api/{entity}"

    @_guard
    def list_view():
        items = hotel_db.list_items(entity, request.args.get("q", ""), **{
            k: v for k, v in request.args.items() if k != "q"})
        return _json({"items": items})

    @_guard
    def create_view():
        return _json({"item": hotel_db.create_item(entity, _body())}, 201)

    @_guard
    def get_view(item_id):
        return _json({"item": hotel_db.get_item(entity, item_id)})

    @_guard
    def update_view(item_id):
        return _json({"item": hotel_db.update_item(entity, item_id, _body())})

    @_guard
    def delete_view(item_id):
        hotel_db.delete_item(entity, item_id)
        return _json({"ok": True})

    crud_bp.add_url_rule(base, f"list_{entity}", list_view, methods=["GET"])
    crud_bp.add_url_rule(base, f"create_{entity}", create_view, methods=["POST"])
    crud_bp.add_url_rule(f"{base}/<int:item_id>", f"get_{entity}", get_view, methods=["GET"])
    crud_bp.add_url_rule(f"{base}/<int:item_id>", f"update_{entity}", update_view, methods=["PUT"])
    crud_bp.add_url_rule(f"{base}/<int:item_id>", f"delete_{entity}", delete_view, methods=["DELETE"])


for _entity in hotel_db.ENTITIES:
    _register(_entity)


@crud_bp.get("/admin/api/available-rooms")
@_guard
def available_rooms_view():
    rooms = hotel_db.available_rooms(
        request.args.get("hotel_id"),
        request.args.get("check_in", ""),
        request.args.get("check_out", ""),
        request.args.get("guests", 0),
        request.args.get("exclude_booking_id"),
    )
    return _json({"items": rooms})