"""State management for tracking processed items.

Manages a local history.json file to prevent duplicate posts of news
articles and GitHub repositories.
"""

import json
import logging
import os
import threading
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

_DATA_DIR = os.environ.get("BOT_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
HISTORY_FILE = os.path.join(_DATA_DIR, "history.json")
MAX_HISTORY_SIZE = 5000

_lock = threading.Lock()


def _load_history() -> dict:
    """Load history from disk.

    Returns:
        Dict with 'articles' and 'repos' sets stored as lists,
        plus 'last_run' timestamp.
    """
    if not os.path.exists(HISTORY_FILE):
        return {"articles": [], "repos": [], "last_run": None}

    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                logger.warning("Invalid history file format, resetting")
                return {"articles": [], "repos": [], "last_run": None}
            return data
    except (json.JSONDecodeError, OSError):
        logger.exception("Failed to load history file, resetting")
        return {"articles": [], "repos": [], "last_run": None}


def _save_history(history: dict) -> None:
    """Save history to disk atomically.

    Args:
        history: History dict to persist.
    """
    tmp_path = HISTORY_FILE + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, HISTORY_FILE)
        logger.debug(
            "History saved: %d articles, %d repos",
            len(history.get("articles", [])),
            len(history.get("repos", [])),
        )
    except OSError:
        logger.exception("Failed to save history file")


def _trim_list(items: list, max_size: int = MAX_HISTORY_SIZE) -> list:
    """Trim a list to the most recent max_size entries.

    Args:
        items: List to trim.
        max_size: Maximum number of items to keep.

    Returns:
        Trimmed list.
    """
    if len(items) > max_size:
        return items[-max_size:]
    return items


def is_article_processed(article_id: str) -> bool:
    """Check if an article has already been processed.

    Args:
        article_id: Unique identifier for the article.

    Returns:
        True if the article was already processed.
    """
    with _lock:
        history = _load_history()
        return article_id in history.get("articles", [])


def is_repo_processed(repo_id: int) -> bool:
    """Check if a repository has already been processed.

    Args:
        repo_id: GitHub repository ID.

    Returns:
        True if the repository was already processed.
    """
    with _lock:
        history = _load_history()
        return repo_id in history.get("repos", [])


def mark_articles_processed(article_ids: list[str]) -> None:
    """Mark a list of article IDs as processed.

    Args:
        article_ids: List of article identifiers to mark.
    """
    if not article_ids:
        return

    with _lock:
        history = _load_history()
        existing = set(history.get("articles", []))
        existing.update(article_ids)
        history["articles"] = _trim_list(list(existing))
        _save_history(history)

    logger.info("Marked %d articles as processed", len(article_ids))


def mark_repos_processed(repo_ids: list[int]) -> None:
    """Mark a list of repository IDs as processed.

    Args:
        repo_ids: List of GitHub repository IDs to mark.
    """
    if not repo_ids:
        return

    with _lock:
        history = _load_history()
        existing = set(history.get("repos", []))
        existing.update(repo_ids)
        history["repos"] = _trim_list(list(existing))
        _save_history(history)

    logger.info("Marked %d repos as processed", len(repo_ids))


def update_last_run() -> None:
    """Update the last pipeline run timestamp."""
    with _lock:
        history = _load_history()
        history["last_run"] = datetime.now(tz=timezone.utc).isoformat()
        _save_history(history)


def get_last_run() -> str | None:
    """Get the timestamp of the last pipeline run.

    Returns:
        ISO format timestamp string or None if never run.
    """
    with _lock:
        history = _load_history()
        return history.get("last_run")
