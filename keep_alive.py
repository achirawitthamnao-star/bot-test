import os
from threading import Thread

from flask import Flask, jsonify

app = Flask(__name__)
_readiness_check = None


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


def run():
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


def keep_alive():
    thread = Thread(target=run, daemon=True, name="keep-alive-http")
    thread.start()
