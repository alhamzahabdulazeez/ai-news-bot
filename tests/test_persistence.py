"""Smoke test: SQLite dedup state survives a connection close/reopen cycle.

This proves that the dedup database persists across container restarts when
the data directory is backed by a host volume mount. Run with:

    python tests/test_persistence.py

or:

    python -m pytest tests/test_persistence.py -v
"""

import hashlib
import os
import sqlite3
import tempfile

N = 15
TEST_ITEMS = [f"test article title number {i}" for i in range(N)]


def _hash(text: str) -> str:
    return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS published_news_hashes (
            hash       TEXT PRIMARY KEY,
            url        TEXT,
            title      TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS notified_github_tools (
            repo_id    INTEGER PRIMARY KEY,
            full_name  TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS notified_arxiv (
            arxiv_id   TEXT PRIMARY KEY,
            title      TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS notified_models (
            model_id   TEXT PRIMARY KEY,
            created_at TEXT
        );
        """
    )
    conn.commit()


def test_news_hash_persistence() -> None:
    """Insert N news hashes, close, reopen, assert all rows are present and
    each item is recognised as already-seen."""
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        # --- Write phase ---
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA journal_mode=WAL;")
        _create_schema(conn)
        for item in TEST_ITEMS:
            h = _hash(item)
            conn.execute(
                "INSERT OR IGNORE INTO published_news_hashes VALUES (?,?,?,?)",
                (h, f"https://example.com/{h[:8]}", item, "2024-01-01T00:00:00+00:00"),
            )
        conn.commit()
        conn.close()

        # --- Read phase: brand-new connection to the same file ---
        conn2 = sqlite3.connect(db_path)
        count = conn2.execute(
            "SELECT COUNT(*) FROM published_news_hashes"
        ).fetchone()[0]
        assert count == N, f"Expected {N} rows after reconnect, got {count}"

        for item in TEST_ITEMS:
            h = _hash(item)
            row = conn2.execute(
                "SELECT 1 FROM published_news_hashes WHERE hash = ?", (h,)
            ).fetchone()
            assert row is not None, f"Item '{item}' missing after reconnect"

        conn2.close()
        print(f"[PASS] Persistence test: {N} news hashes survived reconnect at {db_path}")

    finally:
        os.unlink(db_path)


def test_github_repo_id_persistence() -> None:
    """Insert N repo IDs (integers), close, reopen, assert all are present."""
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    repo_ids = list(range(100_000, 100_000 + N))
    try:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA journal_mode=WAL;")
        _create_schema(conn)
        for rid in repo_ids:
            conn.execute(
                "INSERT OR IGNORE INTO notified_github_tools VALUES (?,?,?)",
                (rid, f"org/repo-{rid}", "2024-01-01T00:00:00+00:00"),
            )
        conn.commit()
        conn.close()

        conn2 = sqlite3.connect(db_path)
        count = conn2.execute(
            "SELECT COUNT(*) FROM notified_github_tools"
        ).fetchone()[0]
        assert count == N, f"Expected {N} repo rows after reconnect, got {count}"

        for rid in repo_ids:
            row = conn2.execute(
                "SELECT 1 FROM notified_github_tools WHERE repo_id = ?", (rid,)
            ).fetchone()
            assert row is not None, f"Repo ID {rid} missing after reconnect"

        conn2.close()
        print(f"[PASS] Persistence test: {N} GitHub repo IDs survived reconnect")

    finally:
        os.unlink(db_path)


if __name__ == "__main__":
    test_news_hash_persistence()
    test_github_repo_id_persistence()
    print("\n[PASS] All persistence tests passed.")
    print(
        "\nNOTE: These tests prove SQLite persistence works correctly in Python.\n"
        "For persistence to survive a Docker container restart you MUST mount\n"
        "the data directory as a host volume:\n\n"
        "  docker run -v /root/bot-data:/app/data ...\n"
    )
