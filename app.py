"""Web server only. All chatbot logic lives in chat.py."""
import uuid

from flask import Flask, jsonify, request, send_file
from admin import admin_bp
from chat import GENERIC_CHAT_ERROR, create_chat, get_client, send_with_fallback

try:
    get_client()  # fail fast at startup if GEMINI_API_KEY is missing
except RuntimeError as e:
    raise SystemExit(str(e))

app = Flask(__name__)
app.register_blueprint(admin_bp)  


# One chat object per browser session, kept in memory.
# (Restarting the server clears all conversations.)
sessions = {}


def get_session(session_id: str):
    if session_id not in sessions:
        sessions[session_id] = {"chat": create_chat(), "model": None}
    return sessions[session_id]


@app.get("/")
def index():
    return send_file("index.html")


@app.post("/api/chat")
def chat_api():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    session_id = data.get("session_id") or str(uuid.uuid4())

    if not message:
        return jsonify(error=GENERIC_CHAT_ERROR, session_id=session_id), 400

    try:
        session = get_session(session_id)
        print(session)
        response, chat, active_model = send_with_fallback(
            session["chat"], message, session["model"]
        )
        session["chat"] = chat
        session["model"] = active_model
        return jsonify(reply=response.text or "(no response)", session_id=session_id)
    except Exception:
        return jsonify(error=GENERIC_CHAT_ERROR, session_id=session_id), 500


@app.post("/api/reset")
def reset():
    data = request.get_json(silent=True) or {}
    sessions.pop(data.get("session_id"), None)
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(debug=True)