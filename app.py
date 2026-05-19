"""Main entry point for the Telegram AI News Bot.

Starts the HTTP health-check server (port 7860), the APScheduler
background pipeline, and the Telegram bot polling loop simultaneously.
"""

import logging
import os
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from scheduler import start_scheduler
from telegram_handlers import start_polling

HEALTH_PORT = int(os.environ.get("PORT", "7860"))

# Configure logging — flush every line immediately
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)

logger = logging.getLogger(__name__)


def _handle_shutdown(signum: int, _frame: object) -> None:
    """Handle graceful shutdown on SIGTERM/SIGINT.

    Args:
        signum: Signal number received.
        _frame: Current stack frame (unused).
    """
    sig_name = signal.Signals(signum).name
    logger.info("Received %s, shutting down...", sig_name)
    sys.exit(0)


class _HealthHandler(BaseHTTPRequestHandler):
    """Minimal HTTP handler for HF Spaces health checks."""

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Bot is Running")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass  # suppress access logs


def _start_health_server() -> None:
    """Start the HTTP health server in a daemon thread."""
    server = HTTPServer(("0.0.0.0", HEALTH_PORT), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health-check server listening on 0.0.0.0:%d", HEALTH_PORT)


def _log_config_status() -> None:
    """Log whether required environment variables are present."""
    required = ["TELEGRAM_TOKEN", "GEMINI_API_KEY", "CHAT_ID"]
    for var in required:
        val = os.environ.get(var, "")
        status = "SET" if val else "MISSING"
        logger.info("  %s: %s", var, status)


def main() -> None:
    """Start the bot application.

    1. Register signal handlers for graceful shutdown.
    2. Start the HTTP health-check server on port 7860.
    3. Start the APScheduler background scheduler.
    4. Start the Telegram bot polling loop (blocks main thread).
    """
    logger.info("=" * 50)
    logger.info("Telegram AI News Bot starting...")
    logger.info("=" * 50)
    _log_config_status()

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    # Start health-check server for HF Spaces (must be first)
    _start_health_server()
    logger.info("Health server started, proceeding to scheduler...")

    # Start the background scheduler (runs daily pipeline)
    scheduler = start_scheduler()
    logger.info("Scheduler started, proceeding to Telegram polling...")

    try:
        # Start Telegram polling (blocks main thread, auto-restarts)
        logger.info("Starting Telegram bot polling NOW")
        start_polling()
    except KeyboardInterrupt:
        logger.info("Bot stopped by keyboard interrupt")
    except Exception:
        logger.exception("Bot polling exited unexpectedly")
    finally:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler shut down. Goodbye.")


if __name__ == "__main__":
    main()
