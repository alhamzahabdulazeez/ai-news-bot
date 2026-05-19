"""Main entry point for the Telegram AI News Bot.

Starts both the APScheduler background pipeline and the Telegram bot
polling loop simultaneously.
"""

import logging
import signal
import sys

from scheduler import start_scheduler
from telegram_handlers import start_polling

# Configure logging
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


def main() -> None:
    """Start the bot application.

    1. Register signal handlers for graceful shutdown.
    2. Start the APScheduler background scheduler.
    3. Start the Telegram bot polling loop (blocks main thread).
    """
    logger.info("=" * 50)
    logger.info("Telegram AI News Bot starting...")
    logger.info("=" * 50)

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    # Start the background scheduler (runs daily pipeline)
    scheduler = start_scheduler()

    try:
        # Start Telegram polling (blocks main thread)
        start_polling()
    except KeyboardInterrupt:
        logger.info("Bot stopped by keyboard interrupt")
    except Exception:
        logger.exception("Bot crashed unexpectedly")
    finally:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler shut down. Goodbye.")


if __name__ == "__main__":
    main()
