import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from datetime import timedelta
from threading import Lock, Thread

from flask import Flask, jsonify, request, send_from_directory, session

app = Flask(__name__)
app.secret_key = os.environ.get("DASHBOARD_SESSION_SECRET") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_SECURE=os.environ.get("DASHBOARD_COOKIE_SECURE", "true").lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)
_readiness_check = None
_dashboard_data_provider = None
_login_attempts = defaultdict(deque)
_login_lock = Lock()
DASHBOARD_DIR = Path(__file__).resolve().parent / "dashboard"


@app.route("/")
def home():
    return "I am alive!", 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.route("/bot")
@app.route("/bot/")
@app.route("/health")
@app.route("/healthz")
def bot_health():
    return "I am alive!", 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.route("/bot/ready")
@app.route("/bot/ready/")
def discord_readiness():
    connected = bool(_readiness_check and _readiness_check())
    response = {
        "discord_connected": connected,
        "status": "ready" if connected else "not_ready",
    }
    return jsonify(response), 200 if connected else 503


def set_readiness_check(check):
    global _readiness_check
    _readiness_check = check


def set_dashboard_data_provider(provider):
    """Register a read-only callback that returns safe bot metrics."""
    global _dashboard_data_provider
    _dashboard_data_provider = provider


def _dashboard_enabled():
    return bool(os.environ.get("DASHBOARD_PASSWORD") and os.environ.get("DASHBOARD_SESSION_SECRET"))


def _csrf_valid():
    supplied = request.headers.get("X-CSRF-Token", "")
    expected = session.get("csrf_token", "")
    return bool(supplied and expected and hmac.compare_digest(supplied, expected))


def _authenticated():
    return bool(session.get("dashboard_authenticated"))


def _login_rate_limited(ip):
    now = time.time()
    with _login_lock:
        attempts = _login_attempts[ip]
        while attempts and now - attempts[0] > 900:
            attempts.popleft()
        return len(attempts) >= 5


@app.route("/dashboard")
def dashboard():
    if not _dashboard_enabled():
        return "Dashboard is disabled. Configure DASHBOARD_PASSWORD and DASHBOARD_SESSION_SECRET.", 404
    return send_from_directory(DASHBOARD_DIR, "index.html")


@app.route("/dashboard/<path:asset>")
def dashboard_asset(asset):
    if not _dashboard_enabled():
        return "Not found", 404
    return send_from_directory(DASHBOARD_DIR, asset)


@app.route("/api/dashboard/csrf")
def dashboard_csrf():
    if not _dashboard_enabled():
        return jsonify({"error": "dashboard_disabled"}), 404
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return jsonify({"csrf_token": token})


@app.route("/api/dashboard/login", methods=["POST"])
def dashboard_login():
    if not _dashboard_enabled():
        return jsonify({"error": "dashboard_disabled"}), 404
    ip = request.remote_addr or "unknown"
    if _login_rate_limited(ip):
        return jsonify({"error": "too_many_attempts"}), 429
    if not _csrf_valid():
        return jsonify({"error": "csrf_failed"}), 403

    supplied = request.get_json(silent=True) or {}
    password = str(supplied.get("password") or "")
    expected = os.environ.get("DASHBOARD_PASSWORD", "")
    if not hmac.compare_digest(password, expected):
        with _login_lock:
            _login_attempts[ip].append(time.time())
        return jsonify({"error": "invalid_credentials"}), 401

    with _login_lock:
        _login_attempts.pop(ip, None)
    session.clear()
    session["dashboard_authenticated"] = True
    session["csrf_token"] = secrets.token_urlsafe(32)
    session.permanent = True
    return jsonify({"ok": True, "csrf_token": session["csrf_token"]})


@app.route("/api/dashboard/logout", methods=["POST"])
def dashboard_logout():
    if not _authenticated():
        return jsonify({"error": "unauthorized"}), 401
    if not _csrf_valid():
        return jsonify({"error": "csrf_failed"}), 403
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/dashboard/status")
def dashboard_status():
    if not _dashboard_enabled():
        return jsonify({"error": "dashboard_disabled"}), 404
    if not _authenticated():
        return jsonify({"error": "unauthorized"}), 401
    if not _dashboard_data_provider:
        return jsonify({"error": "bot_metrics_unavailable"}), 503
    try:
        return jsonify(_dashboard_data_provider())
    except Exception:
        app.logger.exception("Dashboard metrics provider failed")
        return jsonify({"error": "metrics_unavailable"}), 503


def run():
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


def keep_alive():
    thread = Thread(target=run, daemon=True, name="keep-alive-http")
    thread.start()
