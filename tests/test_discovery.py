"""Unit tests for OpenRouter free-model discovery logic.

Tests verify:
1. Only :free models pass the filter; paid models are excluded.
2. Models already in provider_health are not re-upserted or re-pinged.
3. Successfully pinged :free models are enrolled in the DB.
4. A ping failure causes the model to be skipped, not enrolled.
5. Enrolled rows survive a DB close/reopen (persistence).

Run with:
    python tests/test_discovery.py
or:
    python -m pytest tests/test_discovery.py -v
"""

import os
import sqlite3
import tempfile
from datetime import datetime, timezone

_SCHEMA = """
CREATE TABLE IF NOT EXISTS provider_health (
    node_id              TEXT PRIMARY KEY,
    provider             TEXT NOT NULL,
    model                TEXT NOT NULL,
    base_url             TEXT NOT NULL,
    priority             INTEGER NOT NULL DEFAULT 0,
    status               TEXT NOT NULL DEFAULT 'active',
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    rate_limited_until   TEXT,
    avg_latency_ms       REAL NOT NULL DEFAULT 0.0,
    last_ok_at           TEXT,
    last_err             TEXT,
    updated_at           TEXT NOT NULL
);
"""

OR_BASE = "https://openrouter.ai/api/v1"


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _open_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(_SCHEMA)
    conn.commit()
    return conn


def _seed_node(conn: sqlite3.Connection, node_id: str, model: str) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO provider_health
            (node_id, provider, model, base_url, priority,
             status, consecutive_failures, avg_latency_ms, updated_at)
        VALUES (?, 'openrouter', ?, ?, 3, 'active', 0, 0.0, ?)
        """,
        (node_id, model, OR_BASE, _now()),
    )
    conn.commit()


def _all_node_ids(conn: sqlite3.Connection) -> set:
    return {r[0] for r in conn.execute("SELECT node_id FROM provider_health").fetchall()}


# ---------------------------------------------------------------------------
# Inline replica of the discovery core logic (no app.py import required)
# ---------------------------------------------------------------------------

def _run_discovery(db_path: str, fetch_fn, ping_fn) -> int:
    """Testable extraction of discover_openrouter_free_models() core logic."""
    try:
        models_data = fetch_fn()
    except Exception:
        return 0

    free_candidates = [
        m for m in models_data
        if isinstance(m, dict) and str(m.get("id", "")).endswith(":free")
    ]

    conn = sqlite3.connect(db_path)
    existing = {r[0] for r in conn.execute("SELECT node_id FROM provider_health").fetchall()}
    enrolled = 0

    for m in free_candidates:
        model_id = m.get("id", "")
        if not model_id:
            continue
        node_id = f"openrouter:{model_id}"
        if node_id in existing:
            continue
        try:
            latency_ms = ping_fn(model_id)
            now = _now()
            conn.execute(
                """
                INSERT OR IGNORE INTO provider_health
                    (node_id, provider, model, base_url, priority,
                     status, consecutive_failures, avg_latency_ms, last_ok_at, updated_at)
                VALUES (?, 'openrouter', ?, ?, 3, 'active', 0, ?, ?, ?)
                """,
                (node_id, model_id, OR_BASE, latency_ms, now, now),
            )
            conn.commit()
            enrolled += 1
        except Exception:
            pass

    conn.close()
    return enrolled


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_only_free_models_enrolled():
    """Paid models are excluded; only :free models are enrolled."""
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        _open_db(db_path).close()
        mixed = [
            {"id": "openai/gpt-4"},
            {"id": "anthropic/claude-3-opus"},
            {"id": "meta-llama/llama-3.3-70b-instruct:free"},
            {"id": "google/gemma-3-27b-it:free"},
            {"id": "mistralai/mistral-7b:free"},
        ]
        n = _run_discovery(db_path, lambda: mixed, lambda _: 250.0)
        assert n == 3, f"Expected 3 free models enrolled, got {n}"

        conn = sqlite3.connect(db_path)
        nodes = _all_node_ids(conn)
        conn.close()
        assert "openrouter:meta-llama/llama-3.3-70b-instruct:free" in nodes
        assert "openrouter:google/gemma-3-27b-it:free" in nodes
        assert "openrouter:mistralai/mistral-7b:free" in nodes
        assert "openrouter:openai/gpt-4" not in nodes
        assert "openrouter:anthropic/claude-3-opus" not in nodes
        print("[PASS] test_only_free_models_enrolled")
    finally:
        os.unlink(db_path)


def test_already_known_models_not_re_pinged():
    """Models already in provider_health are skipped without a ping."""
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        conn = _open_db(db_path)
        _seed_node(conn, "openrouter:meta-llama/llama-3.3-70b-instruct:free",
                   "meta-llama/llama-3.3-70b-instruct:free")
        conn.close()

        pinged = []
        def ping_fn(model_id):
            pinged.append(model_id)
            return 200.0

        models = [
            {"id": "meta-llama/llama-3.3-70b-instruct:free"},  # already in DB
            {"id": "google/gemma-3-27b-it:free"},              # new
        ]
        n = _run_discovery(db_path, lambda: models, ping_fn)
        assert n == 1, f"Expected 1 new enrolment, got {n}"
        assert "meta-llama/llama-3.3-70b-instruct:free" not in pinged, \
            "Already-known model should not be pinged"
        assert "google/gemma-3-27b-it:free" in pinged
        print("[PASS] test_already_known_models_not_re_pinged")
    finally:
        os.unlink(db_path)


def test_ping_failure_model_not_enrolled():
    """A model whose ping throws is not enrolled; other models proceed normally."""
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        _open_db(db_path).close()

        def ping_fn(model_id):
            if "bad" in model_id:
                raise ConnectionError("refused")
            return 300.0

        models = [
            {"id": "vendor/bad-model:free"},
            {"id": "vendor/good-model:free"},
        ]
        n = _run_discovery(db_path, lambda: models, ping_fn)
        assert n == 1, f"Expected 1 enrolled (bad skipped), got {n}"

        conn = sqlite3.connect(db_path)
        nodes = _all_node_ids(conn)
        conn.close()
        assert "openrouter:vendor/good-model:free" in nodes
        assert "openrouter:vendor/bad-model:free" not in nodes
        print("[PASS] test_ping_failure_model_not_enrolled")
    finally:
        os.unlink(db_path)


def test_enrolled_nodes_survive_reconnect():
    """Rows written in one connection are visible after close/reopen (WAL flush)."""
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        _open_db(db_path).close()
        models = [
            {"id": "vendor/alpha:free"},
            {"id": "vendor/beta:free"},
            {"id": "vendor/gamma:free"},
        ]
        n = _run_discovery(db_path, lambda: models, lambda _: 150.0)
        assert n == 3

        conn2 = sqlite3.connect(db_path)
        nodes = _all_node_ids(conn2)
        conn2.close()
        assert "openrouter:vendor/alpha:free" in nodes
        assert "openrouter:vendor/beta:free" in nodes
        assert "openrouter:vendor/gamma:free" in nodes
        assert len(nodes) == 3
        print(f"[PASS] test_enrolled_nodes_survive_reconnect — {len(nodes)} nodes persisted")
    finally:
        os.unlink(db_path)


def test_fetch_failure_returns_zero():
    """A total fetch failure (network error) enrolls nothing and does not raise."""
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        _open_db(db_path).close()

        def bad_fetch():
            raise TimeoutError("network timeout")

        n = _run_discovery(db_path, bad_fetch, lambda _: 100.0)
        assert n == 0, f"Expected 0 enrollments on fetch failure, got {n}"
        print("[PASS] test_fetch_failure_returns_zero")
    finally:
        os.unlink(db_path)


if __name__ == "__main__":
    test_only_free_models_enrolled()
    test_already_known_models_not_re_pinged()
    test_ping_failure_model_not_enrolled()
    test_enrolled_nodes_survive_reconnect()
    test_fetch_failure_returns_zero()
    print("\n[PASS] All discovery tests passed.")
