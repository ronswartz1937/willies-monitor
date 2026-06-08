"""Entry point — starts the APScheduler and Flask admin app."""

import os

from dotenv import load_dotenv
from flask import Flask

from admin import admin_bp, twilio_bp
from database import init_db
from scheduler_jobs import start_scheduler, stop_scheduler

load_dotenv()


def create_app() -> Flask:
    """Create and configure the Flask application."""
    init_db()

    app = Flask(__name__)
    app.secret_key = os.environ.get(
        "SECRET_KEY",
        os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-me"),
    )
    app.register_blueprint(admin_bp)
    app.register_blueprint(twilio_bp)
    return app


def main() -> None:
    """Initialize the database, start the scheduler, and run the Flask server."""
    start_scheduler()
    app = create_app()
    try:
        port = int(os.environ.get("PORT", "5000"))
        app.run(host="0.0.0.0", port=port)
    finally:
        stop_scheduler()


if __name__ == "__main__":
    main()
