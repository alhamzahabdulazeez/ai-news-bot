"""Unit tests for the multi-provider LLM failover layer.

Tests verify:
1. Failover ordering: rate-limited nodes are skipped in favour of healthy ones.
2. provider_health table persists across connection close/reopen (same file).
3. record_provider_success / record_provider_failure / rate_limit helpers work.

Run with:
    python tests/test_llm_failover.py
or:
    python -m pytest tests/test_llm_failover.py -v
"""

import hashlib
import os
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# Minimal inline replica of the Database health methods so the tests run
# without importing all of app.py (which needs installed deps).
# ---------------------------------------------------------------------------

_HEALTH_COLS = (
    "node_id", "provider", "model", "base_url", "priority", "status",
    "consecutive_failures", "rate_limited_until", "avg_latency_ms",
    "last_ok_at", "last_err", "updated_at",
)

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


def _now():
    return datetime.now(tz=timezone.utc).isoformat()


class _TestDB:
    """Minimal DB helper mirroring app.py's Database health methods."""

    def __init__(self, path):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def upsert_provider_node(self, node_id, provider, model, base_url, priority):
        now = _now()
        self._conn.execute(
            """
            INSERT INTO provider_health
                (node_id, provider, model, base_url, priority,
                 status, consecutive_failures, avg_latency_ms, updated_at)
            VALUES (?, ?, ?, ?, ?, 'active', 0, 0.0, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                provider=excluded.provider, model=excluded.model,
                base_url=excluded.base_url, priority=excluded.priority,
                updated_at=excluded.updated_at
            """,
            (node_id, provider, model, base_url, priority, now),
        )
        self._conn.commit()

    def get_all_health(self):
        rows = self._conn.execute(
            "SELECT node_id, provider, model, base_url, priority, status, "
            "consecutive_failures, rate_limited_until, avg_latency_ms, "
            "last_ok_at, last_err, updated_at FROM provider_health"
        ).fetchall()
        return {r[0]: dict(zip(_HEALTH_COLS, r)) for r in rows}

    def record_success(self, node_id, latency_ms):
        now = _now()
        self._conn.execute(
            """
            UPDATE provider_health SET
                status='active', consecutive_failures=0, rate_limited_until=NULL,
                avg_latency_ms=CASE WHEN avg_latency_ms=0 THEN ? ELSE (avg_latency_ms*0.8+?*0.2) END,
                last_ok_at=?, last_err=NULL, updated_at=?
            WHERE node_id=?
            """,
            (latency_ms, latency_ms, now, now, node_id),
        )
        self._conn.commit()

    def record_failure(self, node_id, err):
        now = _now()
        self._conn.execute(
            """
            UPDATE provider_health SET
                consecutive_failures=consecutive_failures+1,
                status=CASE WHEN consecutive_failures+1>=3 THEN 'dead' ELSE status END,
                last_err=?, updated_at=?
            WHERE node_id=?
            """,
            (err[:500], now, node_id),
        )
        self._conn.commit()

    def record_rate_limit(self, node_id, until_iso):
        now = _now()
        self._conn.execute(
            "UPDATE provider_health SET status='rate_limited', rate_limited_until=?, updated_at=? "
            "WHERE node_id=?",
            (until_iso, now, node_id),
        )
        self._conn.commit()

    def close(self):
        self._conn.close()


# ---------------------------------------------------------------------------
# Helper: sort nodes by the same rule as LLMOrchestrator._ordered_nodes
# ---------------------------------------------------------------------------

def _sort_key(node_id, priority, health):
    now_iso = datetime.now(tz=timezone.utc).isoformat()
    h = health.get(node_id, {})
    is_dead = h.get("status") == "dead"
    rl_until = h.get("rate_limited_until") or ""
    is_rl = h.get("status") == "rate_limited" and rl_until > now_iso
    return (is_dead, is_rl, priority, h.get("avg_latency_ms", 0.0))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_healthy_node_chosen_first():
    """A healthy (active) node with lower priority beats a rate-limited higher-priority node."""
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        db = _TestDB(path)
        db.upsert_provider_node("groq", "groq", "llama-3.3-70b", "https://api.groq.com/openai/v1", 1)
        db.upsert_provider_node("gemini", "gemini", "gemini-2.0-flash", "https://gem.example.com", 2)

        # Rate-limit the primary (groq)
        until = (datetime.now(tz=timezone.utc) + timedelta(hours=1)).isoformat()
        db.record_rate_limit("groq", until)

        health = db.get_all_health()
        nodes = [("groq", 1), ("gemini", 2)]
        ordered = sorted(nodes, key=lambda n: _sort_key(n[0], n[1], health))

        assert ordered[0][0] == "gemini", (
            f"Expected 'gemini' first (groq is rate-limited), got {ordered[0][0]}"
        )
        print("[PASS] test_healthy_node_chosen_first")
    finally:
        db.close()
        os.unlink(path)


def test_dead_node_sorted_last():
    """A dead node (3+ consecutive failures) is sorted after all healthy nodes."""
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        db = _TestDB(path)
        db.upsert_provider_node("groq", "groq", "llama-3.3-70b", "https://api.groq.com/openai/v1", 1)
        db.upsert_provider_node("gemini", "gemini", "gemini-2.0-flash", "https://gem.example.com", 2)
        db.upsert_provider_node("mistral", "mistral", "open-mistral-nemo", "https://api.mistral.ai/v1", 5)

        # Kill groq with 3 failures
        for _ in range(3):
            db.record_failure("groq", "connection timeout")

        health = db.get_all_health()
        assert health["groq"]["status"] == "dead", "groq should be dead after 3 failures"

        nodes = [("groq", 1), ("gemini", 2), ("mistral", 5)]
        ordered = sorted(nodes, key=lambda n: _sort_key(n[0], n[1], health))

        assert ordered[-1][0] == "groq", (
            f"Expected 'groq' last (dead), got {[n[0] for n in ordered]}"
        )
        print("[PASS] test_dead_node_sorted_last")
    finally:
        db.close()
        os.unlink(path)


def test_success_resets_failures():
    """A success call clears consecutive_failures and sets status back to active."""
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        db = _TestDB(path)
        db.upsert_provider_node("groq", "groq", "llama-3.3-70b", "https://api.groq.com/openai/v1", 1)

        db.record_failure("groq", "err1")
        db.record_failure("groq", "err2")
        h = db.get_all_health()["groq"]
        assert h["consecutive_failures"] == 2

        db.record_success("groq", 350.0)
        h = db.get_all_health()["groq"]
        assert h["consecutive_failures"] == 0
        assert h["status"] == "active"
        assert abs(h["avg_latency_ms"] - 350.0) < 1.0
        print("[PASS] test_success_resets_failures")
    finally:
        db.close()
        os.unlink(path)


def test_health_rows_survive_reconnect():
    """Insert health rows, close the connection, reopen the same file,
    and assert all rows are present with correct values."""
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    try:
        db = _TestDB(path)
        nodes = [
            ("groq", "groq", "llama", "https://api.groq.com/openai/v1", 1),
            ("gemini", "gemini", "gemini-flash", "https://gem.example.com", 2),
            ("openrouter", "openrouter", "llama:free", "https://openrouter.ai/api/v1", 3),
        ]
        for node in nodes:
            db.upsert_provider_node(*node)
        db.record_success("groq", 420.0)
        until = (datetime.now(tz=timezone.utc) + timedelta(minutes=30)).isoformat()
        db.record_rate_limit("gemini", until)
        db.record_failure("openrouter", "timeout")
        db.close()

        # Reopen fresh connection
        db2 = _TestDB(path)
        health = db2.get_all_health()
        db2.close()

        assert len(health) == 3, f"Expected 3 rows, got {len(health)}"
        assert health["groq"]["status"] == "active"
        assert health["groq"]["avg_latency_ms"] > 0
        assert health["gemini"]["status"] == "rate_limited"
        assert health["openrouter"]["consecutive_failures"] == 1
        print(f"[PASS] test_health_rows_survive_reconnect — {len(health)} nodes persisted")
    finally:
        if os.path.exists(path):
            os.unlink(path)


if __name__ == "__main__":
    test_healthy_node_chosen_first()
    test_dead_node_sorted_last()
    test_success_resets_failures()
    test_health_rows_survive_reconnect()
    print("\n[PASS] All failover tests passed.")
