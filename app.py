"""
Telegram AI OS â€” Refactored monolith.

Single-file architecture, organised into clearly separated layers:
    1. CONFIG / ENV
    2. DATABASE LAYER        (thread-safe SQLite, idempotency)
    3. LLM ORCHESTRATOR      (Groq + multi-model failover, transcription)
    4. SOURCES / SCRAPERS    (RSS, GitHub, Reddit, ArXiv, HuggingFace)
    5. LOCALIZATION PROMPTS  (Iraqi Arabic system prompts)
    6. PUBLISHERS / JOBS     (scheduled + on-demand broadcasts)
    7. TELEGRAM HANDLERS     (commands + conversational orchestrator)
    8. BOOTSTRAP             (main entry point)

All LLM-generated, user-facing text is produced in Iraqi Arabic dialect.
Heavy initialisation (clients, scheduler, polling) happens inside main(),
so the module is import-safe and unit-testable.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import random
import re
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlsplit, urlunsplit

import feedparser
import requests
import telebot
from apscheduler.schedulers.background import BackgroundScheduler
from telebot.types import BotCommand

# Optional 3rd-party modules â€” degrade gracefully if absent.
try:
    from downloader import UniversalDownloader
except Exception:  # pragma: no cover - optional dependency
    UniversalDownloader = None

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    yt_dlp = None

try:
    import PyPDF2
except ImportError:  # pragma: no cover
    PyPDF2 = None


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 1. CONFIG / ENV
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("ai-os")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
BOT_DATA_DIR = os.environ.get("BOT_DATA_DIR", "/app/data")

DB_PATH = os.path.join(BOT_DATA_DIR, "ai_os.sqlite3")

# ── Multi-provider failover registry ────────────────────────────────────────
# Tuple layout: (node_id, provider, base_url, model, priority, key_env_var, audio)
# audio=True means this node's base_url also serves /audio/transcriptions (Whisper).
# A node activates ONLY when its key_env_var is present in the environment.
#
# Verified base URLs and free-tier model IDs (knowledge cutoff August 2025):
#   groq:       api.groq.com/openai/v1                 VERIFIED; llama-3.3-70b-versatile is free
#   gemini:     generativelanguage.googleapis.com/...   VERIFIED; gemini-2.0-flash free via AI Studio
#   openrouter: openrouter.ai/api/v1                   VERIFIED; ":free" suffix = zero-cost
#   cerebras:   api.cerebras.ai/v1                     VERIFIED; model ID is "llama3.3-70b" (no hyphen in "llama3")
#   mistral:    api.mistral.ai/v1                      VERIFIED; open-mistral-nemo is genuinely free
_PROVIDER_NODES_CONFIG = [
    (
        "groq", "groq",
        "https://api.groq.com/openai/v1",
        "llama-3.3-70b-versatile",
        1, "GROQ_API_KEY", True,
    ),
    (
        "gemini", "gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "gemini-2.0-flash",
        2, "GEMINI_API_KEY", False,
    ),
    (
        "openrouter", "openrouter",
        "https://openrouter.ai/api/v1",
        "meta-llama/llama-3.3-70b-instruct:free",
        3, "OPENROUTER_API_KEY", False,
    ),
    (
        "cerebras", "cerebras",
        "https://api.cerebras.ai/v1",
        "llama3.3-70b",
        4, "CEREBRAS_API_KEY", False,
    ),
    (
        "mistral", "mistral",
        "https://api.mistral.ai/v1",
        "open-mistral-nemo",
        5, "MISTRAL_API_KEY", False,
    ),
]

# Maps each known base URL to the env var that holds its key. Used by
# revalidate_providers() and _ordered_nodes() to resolve keys for all nodes,
# including dynamically discovered ones that share a base URL.
_BASE_URL_TO_KEY_ENV: dict[str, str] = {
    cfg[2].rstrip("/"): cfg[5]
    for cfg in _PROVIDER_NODES_CONFIG
}

WHISPER_MODEL = "whisper-large-v3"  # Groq-hosted; only audio-capable nodes transcribe.

# Curated AI/ML news feeds. Dead feeds are skipped automatically by feedparser.
RSS_FEEDS = [
    "https://openai.com/blog/rss.xml",
    "https://deepmind.google/blog/rss.xml",
    "https://blog.google/technology/ai/rss/",
    "https://news.mit.edu/topic/artificial-intelligence2/feed",
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://www.marktechpost.com/feed/",
    "https://huggingface.co/blog/feed.xml",
    "https://bair.berkeley.edu/blog/feed.xml",
]

# Rotating subreddits for the free-AI-deals hunter.
DEAL_SUBREDDITS = ["MachineLearning", "artificial", "aitools", "softwaredeals", "freebies"]

# Hyper-specific niches for the /breaking bulletin.
BREAKING_KEYWORDS = [
    "autonomous ai coding agent", "ai coding agent", "autonomous coding agent",
    "fully autonomous agent", "autonomous agent", "ai agent", "ai agents",
    "agentic", "llm agent", "llms", "llm",
]
# Subreddits richest in these topics.
BREAKING_SUBREDDITS = ["LocalLLaMA", "MachineLearning", "AI_Agents", "singularity", "artificial"]
# GitHub queries used by the breaking fetcher.
BREAKING_GH_QUERIES = [
    "autonomous ai coding agent", "autonomous ai agent",
    "llm agent framework", "ai agents",
]

ARXIV_API = "http://export.arxiv.org/api/query"
ARXIV_QUERY = "cat:cs.AI+OR+cat:cs.CL+OR+cat:cs.LG"

HF_MODELS_API = "https://huggingface.co/api/models"

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
]

HTTP_TIMEOUT = 20
TELEGRAM_MSG_LIMIT = 4000

# In-memory per-user conversational state (volatile by design).
USER_MEMORY: dict[int, list[dict]] = {}
USER_STATE: dict[int, str] = {}
USER_LIBRARY: dict[int, list[str]] = {}

# Module-level singletons, populated in main().
DB: "Database"
LLM: "LLMOrchestrator"
BOT: telebot.TeleBot


# ════════════════════════════════════════════════════════════════════════
# 1b. PROVIDER INFRASTRUCTURE  (shared HTTP primitives)
# ════════════════════════════════════════════════════════════════════════

class _RateLimitedError(Exception):
    """Raised when a provider returns HTTP 429."""
    def __init__(self, retry_after_secs: Optional[int] = None) -> None:
        self.retry_after_secs = retry_after_secs
        super().__init__(f"Rate limited; retry after {retry_after_secs}s")


@dataclass
class _ProviderNode:
    node_id: str
    provider: str
    base_url: str
    model: str
    priority: int
    api_key: str
    supports_audio: bool = False


def _call_openai_compat(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    temperature: float,
    max_tokens: int,
    timeout: int = 30,
) -> str:
    """Single OpenAI-compatible chat completion via requests.

    Raises _RateLimitedError on HTTP 429, requests.HTTPError on other 4xx/5xx.
    Uses requests (already a dep) so no provider-specific SDK is needed.
    """
    url = f"{base_url.rstrip('/')}/chat/completions"
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        },
        timeout=timeout,
    )
    if resp.status_code == 429:
        raw = resp.headers.get("Retry-After", "")
        retry_secs = int(raw) if raw.isdigit() else None
        raise _RateLimitedError(retry_secs)
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"].strip()


def _transcribe_whisper(base_url: str, api_key: str, audio_bytes: bytes) -> str:
    """OpenAI-compatible Whisper transcription via multipart POST."""
    url = f"{base_url.rstrip('/')}/audio/transcriptions"
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": ("voice.ogg", audio_bytes, "audio/ogg")},
        data={"model": WHISPER_MODEL, "response_format": "text", "language": "ar"},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.text.strip()

# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 2. DATABASE LAYER  (thread-safe SQLite)
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

class Database:
    """Thread-safe SQLite wrapper guaranteeing idempotent broadcasts.

    A single connection (``check_same_thread=False``) is shared across the
    APScheduler worker threads and the Telegram polling thread; every access
    is serialised by ``self._lock`` to eliminate race conditions.
    """

    def __init__(self, path: str) -> None:
        Path(os.path.dirname(path) or ".").mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()
        counts = self.stats()
        log.info(
            "SQLite ready at %s â€” news:%d  github:%d  arxiv:%d  models:%d",
            path,
            counts["published_news_hashes"],
            counts["notified_github_tools"],
            counts["notified_arxiv"],
            counts["notified_models"],
        )

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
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
            )
            self._conn.commit()

    @staticmethod
    def _now() -> str:
        return datetime.now(tz=timezone.utc).isoformat()

    @staticmethod
    def hash_text(text: str) -> str:
        return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()

    # ---- news ----------------------------------------------------------
    def news_is_new(self, key: str) -> bool:
        h = self.hash_text(key)
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM published_news_hashes WHERE hash = ?", (h,)
            ).fetchone()
        return row is None

    def news_mark(self, key: str, url: str, title: str) -> None:
        h = self.hash_text(key)
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO published_news_hashes VALUES (?,?,?,?)",
                (h, url, title, self._now()),
            )
            self._conn.commit()

    # ---- github --------------------------------------------------------
    def repo_is_new(self, repo_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM notified_github_tools WHERE repo_id = ?", (repo_id,)
            ).fetchone()
        return row is None

    def repo_mark(self, repo_id: int, full_name: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO notified_github_tools VALUES (?,?,?)",
                (repo_id, full_name, self._now()),
            )
            self._conn.commit()

    # ---- arxiv ---------------------------------------------------------
    def arxiv_is_new(self, arxiv_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM notified_arxiv WHERE arxiv_id = ?", (arxiv_id,)
            ).fetchone()
        return row is None

    def arxiv_mark(self, arxiv_id: str, title: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO notified_arxiv VALUES (?,?,?)",
                (arxiv_id, title, self._now()),
            )
            self._conn.commit()

    # ---- models --------------------------------------------------------
    def model_is_new(self, model_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM notified_models WHERE model_id = ?", (model_id,)
            ).fetchone()
        return row is None

    def model_mark(self, model_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO notified_models VALUES (?,?)",
                (model_id, self._now()),
            )
            self._conn.commit()

    def stats(self) -> dict:
        """Return row counts for all dedup tables (for diagnostics)."""
        tables = [
            "published_news_hashes",
            "notified_github_tools",
            "notified_arxiv",
            "notified_models",
        ]
        with self._lock:
            return {
                t: self._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in tables
            }

    # ── provider_health helpers ──────────────────────────────────────────
    _HEALTH_COLS = (
        "node_id", "provider", "model", "base_url", "priority", "status",
        "consecutive_failures", "rate_limited_until", "avg_latency_ms",
        "last_ok_at", "last_err", "updated_at",
    )

    def upsert_provider_node(
        self, node_id: str, provider: str, model: str, base_url: str, priority: int
    ) -> None:
        """Insert the node if absent; update metadata but preserve health counters."""
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO provider_health
                    (node_id, provider, model, base_url, priority,
                     status, consecutive_failures, avg_latency_ms, updated_at)
                VALUES (?, ?, ?, ?, ?, 'active', 0, 0.0, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    provider=excluded.provider,
                    model=excluded.model,
                    base_url=excluded.base_url,
                    priority=excluded.priority,
                    updated_at=excluded.updated_at
                """,
                (node_id, provider, model, base_url, priority, now),
            )
            self._conn.commit()

    def get_all_provider_health(self) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id, provider, model, base_url, priority, status, "
                "consecutive_failures, rate_limited_until, avg_latency_ms, "
                "last_ok_at, last_err, updated_at FROM provider_health"
            ).fetchall()
        return {r[0]: dict(zip(self._HEALTH_COLS, r)) for r in rows}

    def record_provider_success(self, node_id: str, latency_ms: float) -> None:
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE provider_health SET
                    status='active',
                    consecutive_failures=0,
                    rate_limited_until=NULL,
                    avg_latency_ms=CASE
                        WHEN avg_latency_ms=0 THEN ?
                        ELSE (avg_latency_ms * 0.8 + ? * 0.2)
                    END,
                    last_ok_at=?,
                    last_err=NULL,
                    updated_at=?
                WHERE node_id=?
                """,
                (latency_ms, latency_ms, now, now, node_id),
            )
            self._conn.commit()

    def record_provider_failure(self, node_id: str, err: str) -> None:
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE provider_health SET
                    consecutive_failures=consecutive_failures+1,
                    status=CASE
                        WHEN consecutive_failures+1 >= 3 THEN 'dead'
                        ELSE status
                    END,
                    last_err=?,
                    updated_at=?
                WHERE node_id=?
                """,
                (err[:500], now, node_id),
            )
            self._conn.commit()

    def record_provider_rate_limit(self, node_id: str, until_iso: str) -> None:
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE provider_health SET
                    status='rate_limited',
                    rate_limited_until=?,
                    updated_at=?
                WHERE node_id=?
                """,
                (until_iso, now, node_id),
            )
            self._conn.commit()

    def revive_provider(self, node_id: str) -> None:
        """Reset a dead/rate-limited node so the next validation cycle retries it."""
        now = self._now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE provider_health SET
                    status='active',
                    consecutive_failures=0,
                    rate_limited_until=NULL,
                    updated_at=?
                WHERE node_id=?
                """,
                (now, node_id),
            )
            self._conn.commit()

# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 3. LLM ORCHESTRATOR  (Groq + multi-model failover)
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

class LLMOrchestrator:
    """Multi-provider LLM client with SQLite-backed health tracking and failover.

    Providers activate only when their key env var is present (owner's own keys).
    Ordered by: not-rate-limited, then priority, then lowest avg latency.
    Public interface (chat / chat_history / transcribe) is unchanged.
    """

    def __init__(self) -> None:
        self._nodes: list[_ProviderNode] = self._build_active_nodes()
        for n in self._nodes:
            DB.upsert_provider_node(n.node_id, n.provider, n.model, n.base_url, n.priority)
        log.info(
            "LLM failover chain (%d nodes): %s",
            len(self._nodes),
            [n.node_id for n in self._nodes],
        )

    def _build_active_nodes(self) -> list[_ProviderNode]:
        nodes = []
        for (nid, provider, base_url, model, priority, key_env, audio) in _PROVIDER_NODES_CONFIG:
            key = os.environ.get(key_env, "").strip()
            if key:
                nodes.append(_ProviderNode(
                    node_id=nid, provider=provider, base_url=base_url,
                    model=model, priority=priority, api_key=key, supports_audio=audio,
                ))
        if not nodes:
            log.warning("No LLM provider keys found in environment — LLM calls will fail")
        return nodes

    @property
    def active_provider_ids(self) -> list[str]:
        return [n.node_id for n in self._nodes]

    def _ordered_nodes(self) -> list[_ProviderNode]:
        """Sort: non-dead first, non-rate-limited next, then priority, then latency.

        Includes statically configured nodes AND any discovered nodes that were
        enrolled into provider_health by discover_openrouter_free_models().
        """
        now_iso = datetime.now(tz=timezone.utc).isoformat()
        health = DB.get_all_provider_health()
        static_ids = {n.node_id for n in self._nodes}

        # Augment with dynamically discovered nodes (e.g. openrouter:model:free).
        all_nodes: list[_ProviderNode] = list(self._nodes)
        for node_id, h in health.items():
            if node_id in static_ids:
                continue
            base_url = h.get("base_url", "").rstrip("/")
            key_env = _BASE_URL_TO_KEY_ENV.get(base_url)
            if not key_env:
                continue
            api_key = os.environ.get(key_env, "").strip()
            if not api_key:
                continue
            all_nodes.append(_ProviderNode(
                node_id=node_id,
                provider=h.get("provider", "openrouter"),
                base_url=h["base_url"],
                model=h["model"],
                priority=h.get("priority", 3),
                api_key=api_key,
                supports_audio=False,
            ))

        def _key(n: _ProviderNode) -> tuple:
            h = health.get(n.node_id, {})
            is_dead = h.get("status") == "dead"
            rl_until = h.get("rate_limited_until") or ""
            is_rl = h.get("status") == "rate_limited" and rl_until > now_iso
            return (is_dead, is_rl, n.priority, h.get("avg_latency_ms", 0.0))

        return sorted(all_nodes, key=_key)

    def _try_node(
        self, node: _ProviderNode, messages: list[dict], temperature: float, max_tokens: int
    ) -> str:
        t0 = time.time()
        try:
            text = _call_openai_compat(
                node.base_url, node.api_key, node.model,
                messages, temperature, max_tokens,
            )
            DB.record_provider_success(node.node_id, (time.time() - t0) * 1000)
            return text
        except _RateLimitedError as exc:
            retry_secs = exc.retry_after_secs or 60
            until = (datetime.now(tz=timezone.utc) + timedelta(seconds=retry_secs)).isoformat()
            DB.record_provider_rate_limit(node.node_id, until)
            log.warning("Node %s: 429 rate-limited until %s", node.node_id, until)
            raise
        except Exception as exc:
            DB.record_provider_failure(node.node_id, str(exc))
            log.warning("Node %s: failed (%s)", node.node_id, exc)
            raise

    def _do_chat(self, messages: list[dict], temperature: float, max_tokens: int) -> str:
        for node in self._ordered_nodes():
            try:
                return self._try_node(node, messages, temperature, max_tokens)
            except Exception:
                continue
        log.error("All LLM nodes exhausted")
        return "⚠️ كل محركات الذكاء مشغولة هسه. جرب بعد دقيقة لو سمحت."

    def chat(self, system: str, user: str, temperature: float = 0.5,
             max_tokens: int = 2500) -> str:
        return self._do_chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature, max_tokens,
        )

    def chat_history(self, messages: list[dict], temperature: float = 0.7,
                     max_tokens: int = 2500) -> str:
        return self._do_chat(messages, temperature, max_tokens)

    def transcribe(self, audio_bytes: bytes) -> Optional[str]:
        """Transcribe via Whisper. Only Groq-hosted nodes support audio transcription."""
        audio_nodes = [n for n in self._nodes if n.supports_audio]
        if not audio_nodes:
            log.warning("No audio-capable provider configured; set GROQ_API_KEY for Whisper")
            return None
        for node in audio_nodes:
            try:
                return _transcribe_whisper(node.base_url, node.api_key, audio_bytes)
            except Exception as exc:
                DB.record_provider_failure(node.node_id, str(exc))
                log.error("Transcription on node %s failed: %s", node.node_id, exc)
        return None



def validate_providers() -> None:
    """Ping each active LLM node to update the provider_health table.

    This validates the OWNER'S OWN API keys against their configured providers —
    it never contacts any service with keys that do not belong to the bot owner.
    Dead nodes are reset before the ping so they get a clean retry chance.
    Nodes still within their rate-limit window are skipped.
    """
    if not (LLM and DB):
        return
    health = DB.get_all_provider_health()
    now_iso = datetime.now(tz=timezone.utc).isoformat()

    for node in LLM._nodes:
        h = health.get(node.node_id, {})

        if h.get("status") == "dead":
            DB.revive_provider(node.node_id)
            log.info("Provider %s: revived for health-check retry", node.node_id)

        rl_until = h.get("rate_limited_until") or ""
        if h.get("status") == "rate_limited" and rl_until > now_iso:
            log.info("Provider %s: still rate-limited until %s — skipping ping",
                     node.node_id, rl_until)
            continue

        try:
            t0 = time.time()
            _call_openai_compat(
                node.base_url, node.api_key, node.model,
                [{"role": "user", "content": "1"}],
                temperature=0.0, max_tokens=1, timeout=15,
            )
            latency_ms = (time.time() - t0) * 1000
            DB.record_provider_success(node.node_id, latency_ms)
            log.info("Provider %s: OK (%.0fms)", node.node_id, latency_ms)
        except _RateLimitedError as exc:
            retry_secs = exc.retry_after_secs or 120
            until = (datetime.now(tz=timezone.utc) + timedelta(seconds=retry_secs)).isoformat()
            DB.record_provider_rate_limit(node.node_id, until)
            log.warning("Provider %s: rate-limited until %s", node.node_id, until)
        except Exception as exc:
            DB.record_provider_failure(node.node_id, str(exc))
            log.warning("Provider %s: FAIL — %s", node.node_id, exc)


def revalidate_providers() -> None:
    """Ping ALL nodes in provider_health — static and discovered — and update status.

    Unlike validate_providers() (which covers only LLM._nodes), this reaches
    every row in the DB, including models enrolled by discover_openrouter_free_models().
    Dead nodes are revived for a retry; rate-limited nodes that haven't expired
    are skipped. Resolves API keys via _BASE_URL_TO_KEY_ENV from the owner's env.
    """
    if not DB:
        return
    all_health = DB.get_all_provider_health()
    now_iso = datetime.now(tz=timezone.utc).isoformat()

    for node_id, h in all_health.items():
        base_url = h.get("base_url", "").rstrip("/")
        key_env = _BASE_URL_TO_KEY_ENV.get(base_url)
        if not key_env:
            log.debug("revalidate: unknown base_url for %s — skipping", node_id)
            continue
        api_key = os.environ.get(key_env, "").strip()
        if not api_key:
            log.debug("revalidate: %s key %s not in env — skipping", node_id, key_env)
            continue

        rl_until = h.get("rate_limited_until") or ""
        if h.get("status") == "rate_limited" and rl_until > now_iso:
            log.info("revalidate: %s rate-limited until %s — skipping", node_id, rl_until)
            continue

        if h.get("status") == "dead":
            DB.revive_provider(node_id)
            log.info("revalidate: %s revived for retry", node_id)

        try:
            t0 = time.time()
            _call_openai_compat(
                h["base_url"], api_key, h["model"],
                [{"role": "user", "content": "1"}],
                temperature=0.0, max_tokens=1, timeout=15,
            )
            latency_ms = (time.time() - t0) * 1000
            DB.record_provider_success(node_id, latency_ms)
            log.info("revalidate: %s OK (%.0fms)", node_id, latency_ms)
        except _RateLimitedError as exc:
            retry_secs = exc.retry_after_secs or 120
            until = (datetime.now(tz=timezone.utc) + timedelta(seconds=retry_secs)).isoformat()
            DB.record_provider_rate_limit(node_id, until)
            log.warning("revalidate: %s rate-limited until %s", node_id, until)
        except Exception as exc:
            DB.record_provider_failure(node_id, str(exc))
            log.warning("revalidate: %s FAIL — %s", node_id, exc)


def discover_openrouter_free_models() -> None:
    """Auto-enrol newly-listed OpenRouter :free models into provider_health.

    Uses ONLY the owner's OPENROUTER_API_KEY — never fetches keys from third
    parties. Each :free candidate that isn't already in the DB is pinged once;
    only models returning HTTP 200 are persisted. New nodes slot into the
    existing failover ordering via _ordered_nodes() with no caller changes.
    """
    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not or_key:
        return

    OR_BASE = "https://openrouter.ai/api/v1"
    OR_PRIORITY = 3  # same priority tier as the static OpenRouter node

    models_data: list[dict] = []
    delay = 2.0
    for attempt in range(1, 4):
        try:
            resp = requests.get(
                f"{OR_BASE}/models",
                headers={
                    "Authorization": f"Bearer {or_key}",
                    "User-Agent": "TelegramAINewsBot/2.0",
                },
                timeout=15,
            )
            if resp.status_code in (429, 500, 502, 503):
                log.warning(
                    "discover_openrouter_free_models: models list -> %d (attempt %d), backing off %.0fs",
                    resp.status_code, attempt, delay,
                )
                time.sleep(delay)
                delay *= 2
                continue
            resp.raise_for_status()
            models_data = resp.json().get("data", [])
            break
        except Exception as exc:
            log.warning("discover_openrouter_free_models: fetch attempt %d failed: %s", attempt, exc)
            time.sleep(delay)
            delay *= 2

    if not models_data:
        log.warning("discover_openrouter_free_models: no models returned — skipping")
        return

    free_candidates = [
        m for m in models_data
        if isinstance(m, dict) and str(m.get("id", "")).endswith(":free")
    ]
    log.info("discover_openrouter_free_models: %d :free candidates", len(free_candidates))

    existing = DB.get_all_provider_health()
    enrolled = 0

    for m in free_candidates:
        model_id = m.get("id", "")
        if not model_id:
            continue
        node_id = f"openrouter:{model_id}"
        if node_id in existing:
            continue  # already known; revalidate_providers() keeps its health current

        try:
            t0 = time.time()
            _call_openai_compat(
                OR_BASE, or_key, model_id,
                [{"role": "user", "content": "1"}],
                temperature=0.0, max_tokens=1, timeout=15,
            )
            latency_ms = (time.time() - t0) * 1000
            DB.upsert_provider_node(node_id, "openrouter", model_id, OR_BASE, OR_PRIORITY)
            DB.record_provider_success(node_id, latency_ms)
            enrolled += 1
            log.info("discover_openrouter_free_models: enrolled %s (%.0fms)", model_id, latency_ms)
        except _RateLimitedError as exc:
            retry_secs = exc.retry_after_secs or 60
            log.warning(
                "discover_openrouter_free_models: %s rate-limited (retry in %ds) — skipping",
                model_id, retry_secs,
            )
        except Exception as exc:
            log.debug(
                "discover_openrouter_free_models: %s ping failed (%s) — not enrolled",
                model_id, exc,
            )

    log.info("discover_openrouter_free_models: enrolled %d new :free model(s)", enrolled)


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def normalize_url(url: str) -> str:
    """Strip query string + fragment so tracking params (utm_*, ?id=, etc.)
    don't defeat deduplication. Lower-cases scheme/host, trims trailing slash."""
    if not url:
        return ""
    try:
        p = urlsplit(url.strip())
        scheme = (p.scheme or "https").lower()
        netloc = p.netloc.lower()
        path = p.path.rstrip("/")
        return urlunsplit((scheme, netloc, path, "", ""))
    except Exception:
        return url.strip().lower()


def normalize_title(title: str) -> str:
    """Collapse whitespace, drop punctuation, lower-case. Titles stay static
    even when URLs carry rotating query params, so this is the primary dedup
    signal for articles."""
    if not title:
        return ""
    t = re.sub(r"[^\w\s]", " ", title.lower(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip()


def dedup_key(title: str, url: str) -> str:
    """Stable dedup key: normalized title when present, else normalized URL."""
    return normalize_title(title) or normalize_url(url)


# Word-boundary matcher for the /breaking niche keywords (longest-first so
# multi-word phrases win over their substrings).
_BREAKING_RE = re.compile(
    r"(?<!\w)("
    + "|".join(re.escape(k) for k in sorted(BREAKING_KEYWORDS, key=len, reverse=True))
    + r")(?!\w)",
    re.IGNORECASE,
)


def matches_breaking(*texts: str) -> bool:
    """True if any breaking keyword appears in the given texts (punctuation
    insensitive: 'AI-coding agent' matches 'ai coding agent')."""
    blob = re.sub(r"[^\w\s]", " ", " ".join(t for t in texts if t).lower())
    blob = re.sub(r"\s+", " ", blob)
    return bool(_BREAKING_RE.search(blob))


def fetch_rss_articles(max_per_feed: int = 6) -> list[dict]:
    """Aggregate recent entries across all configured AI feeds."""
    articles: list[dict] = []
    for url in RSS_FEEDS:
        try:
            parsed = feedparser.parse(url)
            if parsed.bozo and not parsed.entries:
                log.warning("Skipping bad feed %s: %s", url, parsed.bozo_exception)
                continue
            source = parsed.feed.get("title", url)
            for entry in parsed.entries[:max_per_feed]:
                link = entry.get("link", "")
                title = entry.get("title", "").strip()
                if not (link or title):
                    continue
                summary = _strip_html(entry.get("summary", entry.get("description", "")))[:500]
                articles.append(
                    {"title": title, "link": link, "summary": summary, "source": source}
                )
        except Exception:
            log.exception("RSS parse failed for %s", url)
    log.info("Fetched %d RSS articles across %d feeds", len(articles), len(RSS_FEEDS))
    return articles


def _github_headers() -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "TelegramAINewsBot/2.0",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


def search_recent_github_tools(hours: int = 48, limit: int = 15) -> list[dict]:
    """Search GitHub for AI repos created within the last `hours`."""
    since = (datetime.now(tz=timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d")
    query = f"topic:ai created:>={since}"
    url = (
        f"https://api.github.com/search/repositories?q={quote(query)}"
        f"&sort=stars&order=desc&per_page={min(limit, 100)}"
    )
    try:
        resp = requests.get(url, headers=_github_headers(), timeout=HTTP_TIMEOUT)
        resp.raise_for_status()
        items = resp.json().get("items", [])
        return [
            {
                "id": it["id"],
                "name": it["name"],
                "full_name": it["full_name"],
                "description": it.get("description") or "No description",
                "url": it["html_url"],
                "stars": it.get("stargazers_count", 0),
                "language": it.get("language") or "Unknown",
            }
            for it in items
        ]
    except Exception:
        log.exception("GitHub recent-tools search failed")
        return []


def fetch_github_readme(full_name: str, limit_chars: int = 1500) -> str:
    """Best-effort fetch of a repo README abstract (raw text)."""
    try:
        headers = dict(_github_headers())
        headers["Accept"] = "application/vnd.github.raw"
        resp = requests.get(
            f"https://api.github.com/repos/{full_name}/readme",
            headers=headers, timeout=HTTP_TIMEOUT,
        )
        if resp.status_code == 200:
            return _strip_html(resp.text)[:limit_chars]
    except Exception:
        log.debug("README fetch failed for %s", full_name)
    return ""


def fetch_reddit_posts(subreddit: str, limit: int = 25, max_retries: int = 4) -> list[dict]:
    """Query the official Reddit JSON endpoint with UA rotation + backoff.

    Returns a validated list of post dicts; empty list on persistent failure.
    """
    url = f"https://www.reddit.com/r/{subreddit}/new.json?limit={limit}"
    delay = 2.0
    for attempt in range(1, max_retries + 1):
        headers = {"User-Agent": random.choice(USER_AGENTS), "Accept": "application/json"}
        try:
            resp = requests.get(url, headers=headers, timeout=HTTP_TIMEOUT)
            if resp.status_code in (429, 500, 502, 503):
                log.warning("Reddit %s -> %d (attempt %d), backing off %.0fs",
                            subreddit, resp.status_code, attempt, delay)
                time.sleep(delay)
                delay *= 2
                continue
            resp.raise_for_status()
            data = resp.json()
            # Strict structural validation.
            children = data.get("data", {}).get("children", [])
            posts = [
                c["data"] for c in children
                if isinstance(c, dict) and c.get("kind") == "t3"
                and isinstance(c.get("data"), dict) and c["data"].get("title")
            ]
            return posts
        except (requests.RequestException, ValueError) as exc:
            log.warning("Reddit %s attempt %d failed: %s", subreddit, attempt, exc)
            time.sleep(delay)
            delay *= 2
    log.error("Reddit fetch for r/%s exhausted retries", subreddit)
    return []

def search_reddit(query: str, limit: int = 15, max_retries: int = 3) -> list[dict]:
    """Query Reddit's search JSON endpoint (last week), with UA rotation and
    exponential backoff. Returns validated t3 posts; empty list on failure."""
    url = (
        f"https://www.reddit.com/search.json?q={quote(query)}"
        f"&sort=new&limit={limit}&t=week"
    )
    delay = 2.0
    for attempt in range(1, max_retries + 1):
        headers = {"User-Agent": random.choice(USER_AGENTS), "Accept": "application/json"}
        try:
            resp = requests.get(url, headers=headers, timeout=HTTP_TIMEOUT)
            if resp.status_code in (429, 500, 502, 503):
                log.warning("Reddit search '%s' -> %d (attempt %d), backing off %.0fs",
                            query, resp.status_code, attempt, delay)
                time.sleep(delay)
                delay *= 2
                continue
            resp.raise_for_status()
            children = resp.json().get("data", {}).get("children", [])
            return [
                c["data"] for c in children
                if isinstance(c, dict) and c.get("kind") == "t3"
                and isinstance(c.get("data"), dict) and c["data"].get("title")
            ]
        except (requests.RequestException, ValueError) as exc:
            log.warning("Reddit search '%s' attempt %d failed: %s", query, attempt, exc)
            time.sleep(delay)
            delay *= 2
    return []


def fetch_arxiv_papers(max_results: int = 8) -> list[dict]:
    """Pull the most recent CS.AI / CS.CL / CS.LG submissions from ArXiv."""
    url = (
        f"{ARXIV_API}?search_query={ARXIV_QUERY}"
        f"&sortBy=submittedDate&sortOrder=descending&max_results={max_results}"
    )
    try:
        resp = requests.get(url, headers={"User-Agent": random.choice(USER_AGENTS)},
                            timeout=HTTP_TIMEOUT)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        papers = []
        for entry in parsed.entries:
            raw_id = entry.get("id", "")
            arxiv_id = re.sub(r"v\d+$", "", raw_id.rsplit("/", 1)[-1])
            papers.append(
                {
                    "arxiv_id": arxiv_id,
                    "title": _strip_html(entry.get("title", "")),
                    "abstract": _strip_html(entry.get("summary", ""))[:1200],
                    "link": entry.get("link", raw_id),
                }
            )
        return papers
    except Exception:
        log.exception("ArXiv fetch failed")
        return []


def fetch_trending_models(limit: int = 20) -> list[dict]:
    """Fetch trending text-generation models from the HuggingFace Hub API."""
    params = {"sort": "trending", "limit": limit, "filter": "text-generation"}
    try:
        resp = requests.get(
            HF_MODELS_API, params=params,
            headers={"User-Agent": random.choice(USER_AGENTS)}, timeout=HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        models = []
        for m in data:
            mid = m.get("id") or m.get("modelId")
            if mid:
                models.append(
                    {"id": mid, "likes": m.get("likes", 0), "downloads": m.get("downloads", 0)}
                )
        return models
    except Exception:
        log.exception("HuggingFace trending fetch failed")
        return []


def search_github_breaking(limit_per_query: int = 8) -> list[dict]:
    """Search GitHub for repos matching the breaking niches (recently updated)."""
    out: list[dict] = []
    seen: set[int] = set()
    for q in BREAKING_GH_QUERIES:
        url = (
            f"https://api.github.com/search/repositories?q={quote(q)}"
            f"&sort=updated&order=desc&per_page={min(limit_per_query, 50)}"
        )
        try:
            resp = requests.get(url, headers=_github_headers(), timeout=HTTP_TIMEOUT)
            if resp.status_code != 200:
                continue
            for it in resp.json().get("items", []):
                if it["id"] in seen:
                    continue
                seen.add(it["id"])
                out.append({
                    "id": it["id"],
                    "full_name": it["full_name"],
                    "description": it.get("description") or "No description",
                    "url": it["html_url"],
                    "stars": it.get("stargazers_count", 0),
                    "language": it.get("language") or "Unknown",
                })
        except Exception:
            log.warning("GitHub breaking query failed: %s", q)
    return out


def fetch_breaking_items() -> list[dict]:
    """Aggregate niche-matching items from RSS, GitHub, and Reddit into a
    unified list of {title, url, summary, source} dicts."""
    items: list[dict] = []

    # RSS articles filtered to the niche keywords.
    for a in fetch_rss_articles():
        if matches_breaking(a["title"], a["summary"]):
            items.append({
                "title": a["title"], "url": a["link"],
                "summary": a["summary"], "source": f"RSS Â· {a['source']}",
            })

    # GitHub niche search (already topical; no extra keyword filter needed).
    for r in search_github_breaking():
        items.append({
            "title": r["full_name"], "url": r["url"],
            "summary": f"{r['description']} | â­ {r['stars']} | {r['language']}",
            "source": "GitHub",
        })

    # Reddit niche search across the configured subreddits and free-text queries.
    reddit_queries = ["autonomous AI agents", "AI coding agent", "LLM agents"]
    for q in reddit_queries:
        for p in search_reddit(q, limit=10):
            title = p.get("title", "")
            if matches_breaking(title, p.get("selftext", "")):
                permalink = p.get("permalink", "")
                url = p.get("url") or (f"https://www.reddit.com{permalink}" if permalink else "")
                items.append({
                    "title": title, "url": url,
                    "summary": (p.get("selftext", "") or "")[:300],
                    "source": f"Reddit Â· r/{p.get('subreddit', '')}",
                })
    return items

# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 5. LOCALIZATION PROMPTS  (Iraqi Arabic)
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

# Shared style guard appended to every broadcast prompt.
_IRAQI_STYLE = (
    "Ø§ÙƒØªØ¨ Ø¨Ø§Ù„Ù„Ù‡Ø¬Ø© Ø§Ù„Ø¹Ø±Ø§Ù‚ÙŠØ© Ø§Ù„ØªÙ‚Ù†ÙŠØ© Ø§Ù„Ø­Ù…Ø§Ø³ÙŠØ©. Ø®Ù„ÙŠ Ø§Ù„Ù…ØµØ·Ù„Ø­Ø§Øª Ø§Ù„ØªÙ‚Ù†ÙŠØ© Ø¨Ø§Ù„Ø¥Ù†ÙƒÙ„ÙŠØ²ÙŠØ© "
    "(AI, Machine Learning, GitHub, API...). Ø§Ø³ØªØ®Ø¯Ù… Ø±Ù…ÙˆØ² ØªØ¹Ø¨ÙŠØ±ÙŠØ© Ù…Ù†Ø§Ø³Ø¨Ø©. "
    "âš ï¸ Ù…Ù…Ù†ÙˆØ¹ Ø§Ø³ØªØ®Ø¯Ø§Ù… Ø¹Ù„Ø§Ù…Ø§Øª Ø§Ù„Ù…Ø§Ø±ÙƒØ¯Ø§ÙˆÙ† (Ù†Ø¬ÙˆÙ… * Ø£Ùˆ Ø´Ø§Ø±Ø­Ø§Øª #)."
)

NEWS_PROMPT = (
    "Ø£Ù†Øª Ù…Ø­Ø±Ø± Ø£Ø®Ø¨Ø§Ø± Ø°ÙƒØ§Ø¡ Ø§ØµØ·Ù†Ø§Ø¹ÙŠ Ø¹Ø±Ø§Ù‚ÙŠ Ù…Ø­ØªØ±Ù. Ø§Ø³ØªÙ„Ù…Øª Ù…Ø¬Ù…ÙˆØ¹Ø© Ù…Ù‚Ø§Ù„Ø§Øª Ø§Ù„ÙŠÙˆÙ…. "
    "Ø§ÙƒØªØ¨ 'Ù†Ø´Ø±Ø© Ø£Ø®Ø¨Ø§Ø± AI ÙŠÙˆÙ…ÙŠØ©' Ù…Ø´ÙˆÙ‚Ø© ØªØ³ØªØ¹Ø±Ø¶ Ø£Ù‡Ù… Ø§Ù„Ø¹Ù†Ø§ÙˆÙŠÙ†ØŒ ÙƒÙ„ Ø®Ø¨Ø± Ø¨Ø¬Ù…Ù„ØªÙŠÙ† Ø£Ùˆ Ø«Ù„Ø§Ø« "
    "Ù…Ø¹ Ø°ÙƒØ± Ø§Ù„Ù…ØµØ¯Ø± ÙˆØ§Ù„Ø±Ø§Ø¨Ø·. " + _IRAQI_STYLE
)

GITHUB_PROMPT = (
    "Ø£Ù†Øª Ù…Ø¨Ø±Ù…Ø¬ ÙˆÙ…Ø³ØªØ´Ø§Ø± Ø£Ø¯ÙˆØ§Øª Ø°ÙƒØ§Ø¡ Ø§ØµØ·Ù†Ø§Ø¹ÙŠ Ø¹Ø±Ø§Ù‚ÙŠ. Ø§Ø³ØªÙ„Ù…Øª Ù‚Ø§Ø¦Ù…Ø© Ø£Ø¯ÙˆØ§Øª GitHub Ø¬Ø¯ÙŠØ¯Ø© "
    "Ù…Ø¹ ÙˆØµÙÙ‡Ø§ Ùˆ README. Ø§Ø´Ø±Ø­ Ù„ÙƒÙ„ Ø£Ø¯Ø§Ø© ÙØ§Ø¦Ø¯ØªÙ‡Ø§ Ø§Ù„Ø¹Ù…Ù„ÙŠØ© (use-case) Ø¨Ø§Ø®ØªØµØ§Ø±ØŒ ÙˆØ§Ø°ÙƒØ± "
    "Ø§Ù„Ù†Ø¬ÙˆÙ… ÙˆØ§Ù„Ù„ØºØ© ÙˆØ§Ù„Ø±Ø§Ø¨Ø·. " + _IRAQI_STYLE
)

DEALS_PROMPT = (
    "Ø£Ù†Øª ØµÙŠØ§Ø¯ ØµÙÙ‚Ø§Øª Ø¹Ø±Ø§Ù‚ÙŠ Ù…ØªØ´Ø¯Ø¯. Ø§Ø³ØªÙ„Ù…Øª Ù‚Ø§Ø¦Ù…Ø© Ù…Ù†Ø´ÙˆØ±Ø§Øª. Ù…Ù‡Ù…ØªÙƒ Ø§Ø³ØªØ®Ø±Ø§Ø¬ Ø£Ø¯ÙˆØ§Øª/Ø®Ø¯Ù…Ø§Øª "
    "(Ø°ÙƒØ§Ø¡ Ø§ØµØ·Ù†Ø§Ø¹ÙŠ AI) Ø§Ù„Ù…Ø¬Ø§Ù†ÙŠØ© Ø¨Ø§Ù„ÙƒØ§Ù…Ù„ 100% ÙÙ‚Ø·. ØªØ¬Ø§Ù‡Ù„: Ø§Ù„ØªØ®ÙÙŠØ¶Ø§Øª ÙˆØ§Ù„Ø®ØµÙˆÙ…Ø§ØªØŒ "
    "Ø§Ù„Ù†Ù‚Ø§Ø´Ø§Øª ÙˆØ§Ù„Ø£Ø®Ø¨Ø§Ø± ÙˆØ§Ù„Ù…Ù‚Ø§Ù„Ø§ØªØŒ Ø§Ù„ÙƒÙˆØ±Ø³Ø§Øª ÙˆØ§Ù„ÙÙŠØ¯ÙŠÙˆÙ‡Ø§ØªØŒ ÙˆØ£ÙŠ Ø´ÙŠ Ù…Ùˆ AI. "
    "Ø¥Ø°Ø§ Ù…Ø§ Ù„ÙƒÙŠØª Ø£ÙŠ Ø£Ø¯Ø§Ø© AI Ù…Ø¬Ø§Ù†ÙŠØ© Ø¨Ø§Ù„ÙƒØ§Ù…Ù„ØŒ Ø±Ø¯ Ø¨ÙƒÙ„Ù…Ø© 'NULL' ÙÙ‚Ø· ÙˆØ¨Ø¯ÙˆÙ† Ø£ÙŠ Ø´ÙŠ Ø«Ø§Ù†ÙŠ. "
    "Ø¥Ø°Ø§ Ù„ÙƒÙŠØªØŒ Ø§ÙƒØªØ¨ ØªÙ†Ø¨ÙŠÙ‡ Ù„ÙƒÙ„ Ø£Ø¯Ø§Ø© ÙŠØ­ØªÙˆÙŠ: Ø§Ù„Ø§Ø³Ù…ØŒ Ø´Ø±Ø­ Ù…Ø¨Ø³Ø· Ù„Ù„ÙØ§Ø¦Ø¯Ø©ØŒ ÙˆØ§Ù„Ø±Ø§Ø¨Ø·. " + _IRAQI_STYLE
)

ARXIV_PROMPT = (
    "Ø£Ù†Øª Ø¨Ø§Ø­Ø« Ø°ÙƒØ§Ø¡ Ø§ØµØ·Ù†Ø§Ø¹ÙŠ Ø¹Ø±Ø§Ù‚ÙŠ. Ø§Ø³ØªÙ„Ù…Øª Ù…Ù„Ø®ØµØ§Øª (abstracts) Ù„Ø£Ø¨Ø­Ø§Ø« CS.AI Ø¬Ø¯ÙŠØ¯Ø©. "
    "Ù„Ø®Øµ Ø§Ù„ÙÙƒØ±Ø© Ø§Ù„Ø£Ø³Ø§Ø³ÙŠØ© ÙˆØ§Ù„Ù€ breakthrough Ù„ÙƒÙ„ Ø¨Ø­Ø« Ø¨Ø¬Ù…Ù„ØªÙŠÙ† Ø¨Ø£Ø³Ù„ÙˆØ¨ Ù…Ø¨Ø³Ø·ØŒ ÙˆØ§Ø°ÙƒØ± Ø§Ù„Ø¹Ù†ÙˆØ§Ù† "
    "ÙˆØ§Ù„Ø±Ø§Ø¨Ø·. " + _IRAQI_STYLE
)

MODELS_PROMPT = (
    "Ø£Ù†Øª Ù…ØªØ§Ø¨Ø¹ ØªÙ‚Ù†ÙŠ Ø¹Ø±Ø§Ù‚ÙŠ Ù„Ù†Ù…Ø§Ø°Ø¬ Ø§Ù„Ø°ÙƒØ§Ø¡ Ø§Ù„Ø§ØµØ·Ù†Ø§Ø¹ÙŠ Ù…ÙØªÙˆØ­Ø© Ø§Ù„Ù…ØµØ¯Ø±. Ø§Ø³ØªÙ„Ù…Øª Ù‚Ø§Ø¦Ù…Ø© Ù†Ù…Ø§Ø°Ø¬ "
    "text-generation Ø±Ø§Ø¦Ø¬Ø© Ø¬Ø¯ÙŠØ¯Ø© Ø¹Ù„Ù‰ HuggingFace. Ø§ÙƒØªØ¨ ØªÙ†Ø¨ÙŠÙ‡ Ù‚ØµÙŠØ± ÙŠØ¹Ø±Ù‘Ù Ø¨ÙƒÙ„ Ù†Ù…ÙˆØ°Ø¬ "
    "(Ø§Ù„Ø§Ø³Ù… ÙˆØ´Ù†Ùˆ ÙŠÙ…ÙŠØ²Ù‡ Ø¥Ø°Ø§ ØªØ¹Ø±Ù) ÙˆØ±Ø§Ø¨Ø·Ù‡ Ø¹Ù„Ù‰ https://huggingface.co/. " + _IRAQI_STYLE
)

BREAKING_PROMPT = (
    "Ø£Ù†Øª Ù…Ø­Ø±Ø± Ø£Ø®Ø¨Ø§Ø± Ø°ÙƒØ§Ø¡ Ø§ØµØ·Ù†Ø§Ø¹ÙŠ Ø¹Ø±Ø§Ù‚ÙŠ Ù…ØªØ®ØµØµ ÙÙ‚Ø· Ø¨Ù…Ø¬Ø§Ù„Ø§Øª: Autonomous AI Coding Agents, "
    "Fully Autonomous Agents, AI Agents, Ùˆ LLMs. Ø§Ø³ØªÙ„Ù…Øª Ø¢Ø®Ø± Ø§Ù„ØªØ·ÙˆØ±Ø§Øª Ø¨Ù‡Ø§Ù„Ù†ÙŠØªØ´Ø§Øª. Ø§ÙƒØªØ¨ "
    "'Ù†Ø´Ø±Ø© Ø¹Ø§Ø¬Ù„Ø©' Ø­Ù…Ø§Ø³ÙŠØ© ÙˆÙ…Ø±ÙƒØ²Ø© Ø¬Ø¯Ø§Ù‹ØŒ ÙƒÙ„ Ø®Ø¨Ø± Ø¨Ø¬Ù…Ù„ØªÙŠÙ† Ø£Ùˆ Ø«Ù„Ø§Ø« Ù…Ø¹ Ø°ÙƒØ± Ø§Ù„Ù…ØµØ¯Ø± ÙˆØ§Ù„Ø±Ø§Ø¨Ø·. "
    "Ø±ÙƒÙ‘Ø² ÙÙ‚Ø· Ø¹Ù„Ù‰ Ø§Ù„Ø£Ø´ÙŠØ§Ø¡ Ø§Ù„Ù…Ù‡Ù…Ø© ÙØ¹Ù„Ø§Ù‹ Ø¨Ù‡Ø§Ù„Ù…Ø¬Ø§Ù„Ø§Øª ÙˆØªØ¬Ø§Ù‡Ù„ Ø£ÙŠ Ø´ÙŠ Ø®Ø§Ø±Ø¬Ù‡Ø§. " + _IRAQI_STYLE
)


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 6. PUBLISHERS / JOBS
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

def _send_long(chat_id: str, text: str) -> None:
    """Send text to Telegram, chunking on the 4096-char limit."""
    if not text:
        return
    for i in range(0, len(text), TELEGRAM_MSG_LIMIT):
        chunk = text[i : i + TELEGRAM_MSG_LIMIT]
        try:
            BOT.send_message(chat_id, chunk)
        except Exception:
            log.exception("Failed to send Telegram chunk")


def publish_news(limit: int = 8) -> str:
    """Aggregate RSS, dedup via SQLite, translate to Iraqi Arabic, broadcast."""
    if not CHAT_ID:
        return "âŒ CHAT_ID Ù…ÙÙ‚ÙˆØ¯."
    articles = fetch_rss_articles()
    fresh, seen_keys = [], set()
    for a in articles:
        if not (a.get("title") or a.get("link")):
            continue
        key = dedup_key(a["title"], a["link"])
        if key in seen_keys or not DB.news_is_new(key):
            continue
        seen_keys.add(key)
        a["_key"] = key
        fresh.append(a)
    if not fresh:
        return "ðŸ“­ Ù…Ø§ ÙƒÙˆ Ø£Ø®Ø¨Ø§Ø± AI Ø¬Ø¯ÙŠØ¯Ø© Ø§Ù„ÙŠÙˆÙ…."
    batch = fresh[:limit]

    block = "\n\n".join(
        f"Ø§Ù„Ø¹Ù†ÙˆØ§Ù†: {a['title']}\nØ§Ù„Ù…ØµØ¯Ø±: {a['source']}\n"
        f"Ø§Ù„Ù…Ù„Ø®Øµ: {a['summary']}\nØ§Ù„Ø±Ø§Ø¨Ø·: {a['link']}"
        for a in batch
    )
    bulletin = LLM.chat(NEWS_PROMPT, block, temperature=0.6)
    _send_long(CHAT_ID, "ðŸ“° Ù†Ø´Ø±Ø© Ø£Ø®Ø¨Ø§Ø± Ø§Ù„Ø°ÙƒØ§Ø¡ Ø§Ù„Ø§ØµØ·Ù†Ø§Ø¹ÙŠ\n\n" + bulletin)

    for a in batch:
        DB.news_mark(a["_key"], normalize_url(a["link"]), a["title"])
    return f"âœ… ØªÙ… Ù†Ø´Ø± {len(batch)} Ø®Ø¨Ø± Ø¬Ø¯ÙŠØ¯."


def publish_github_tools(limit: int = 5) -> str:
    """Find new AI repos, ingest READMEs, localize, broadcast."""
    if not CHAT_ID:
        return "âŒ CHAT_ID Ù…ÙÙ‚ÙˆØ¯."
    repos = search_recent_github_tools()
    fresh = [r for r in repos if DB.repo_is_new(r["id"])][:limit]
    if not fresh:
        return "ðŸ“­ Ù…Ø§ ÙƒÙˆ Ø£Ø¯ÙˆØ§Øª GitHub Ø¬Ø¯ÙŠØ¯Ø©."

    blocks = []
    for r in fresh:
        readme = fetch_github_readme(r["full_name"])
        blocks.append(
            f"Ø§Ù„Ø§Ø³Ù…: {r['full_name']}\nØ§Ù„ÙˆØµÙ: {r['description']}\n"
            f"â­ {r['stars']} | Ø§Ù„Ù„ØºØ©: {r['language']}\nØ§Ù„Ø±Ø§Ø¨Ø·: {r['url']}\n"
            f"README: {readme[:800] or 'ØºÙŠØ± Ù…ØªÙˆÙØ±'}"
        )
    localized = LLM.chat(GITHUB_PROMPT, "\n\n---\n\n".join(blocks), temperature=0.5)
    _send_long(CHAT_ID, "ðŸ› ï¸ Ø£Ø¯ÙˆØ§Øª GitHub Ø¬Ø¯ÙŠØ¯Ø©\n\n" + localized)

    for r in fresh:
        DB.repo_mark(r["id"], r["full_name"])
    return f"âœ… ØªÙ… Ù†Ø´Ø± {len(fresh)} Ø£Ø¯Ø§Ø© Ø¬Ø¯ÙŠØ¯Ø©."


def publish_deals() -> str:
    """Scan subreddits via official JSON, filter free AI tools, broadcast."""
    if not CHAT_ID:
        return "âŒ CHAT_ID Ù…ÙÙ‚ÙˆØ¯."
    random.shuffle(DEAL_SUBREDDITS)
    posts: list[dict] = []
    for sub in DEAL_SUBREDDITS[:3]:
        posts.extend(fetch_reddit_posts(sub, limit=20))
        if len(posts) >= 40:
            break
    if not posts:
        return "âš ï¸ Reddit Ù…Ø§ Ø±Ø¬Ù‘Ø¹ Ø¨ÙŠØ§Ù†Ø§Øª (Ù…Ù…ÙƒÙ† rate limit Ø£Ùˆ Ø­Ø¸Ø± IP)."

    block = "\n\n".join(
        f"Ø§Ù„Ø¹Ù†ÙˆØ§Ù†: {p.get('title','')}\nØ§Ù„Ø±Ø§Ø¨Ø·: {p.get('url','')}" for p in posts[:40]
    )
    result = LLM.chat(DEALS_PROMPT, block, temperature=0.0)
    if result.strip().upper().startswith("NULL"):
        return "âš ï¸ Ù…Ø³Ø­Øª Reddit ÙˆÙ…Ø§ Ù„ÙƒÙŠØª Ø£Ø¯ÙˆØ§Øª AI Ù…Ø¬Ø§Ù†ÙŠØ© Ø¨Ø§Ù„ÙƒØ§Ù…Ù„ Ø§Ù„ÙŠÙˆÙ…."
    _send_long(CHAT_ID, "ðŸŽ Ø¹Ø±ÙˆØ¶ AI Ù…Ø¬Ø§Ù†ÙŠØ© 100%\n\n" + result)
    return "âœ… ØªÙ… Ù†Ø´Ø± Ø¹Ø±Ø¶/Ø£Ø¯ÙˆØ§Øª AI Ù…Ø¬Ø§Ù†ÙŠØ©."


def publish_arxiv(top_n: int = 3) -> str:
    """Summarize the top new ArXiv CS.AI papers in Iraqi Arabic."""
    if not CHAT_ID:
        return "âŒ CHAT_ID Ù…ÙÙ‚ÙˆØ¯."
    papers = fetch_arxiv_papers()
    fresh = [p for p in papers if p["arxiv_id"] and DB.arxiv_is_new(p["arxiv_id"])][:top_n]
    if not fresh:
        return "ðŸ“­ Ù…Ø§ ÙƒÙˆ Ø£Ø¨Ø­Ø§Ø« ArXiv Ø¬Ø¯ÙŠØ¯Ø©."

    block = "\n\n".join(
        f"Ø§Ù„Ø¹Ù†ÙˆØ§Ù†: {p['title']}\nØ§Ù„Ù…Ù„Ø®Øµ: {p['abstract']}\nØ§Ù„Ø±Ø§Ø¨Ø·: {p['link']}"
        for p in fresh
    )
    summary = LLM.chat(ARXIV_PROMPT, block, temperature=0.4)
    _send_long(CHAT_ID, "ðŸ§ª Ø£Ø­Ø¯Ø« Ø£Ø¨Ø­Ø§Ø« Ø§Ù„Ø°ÙƒØ§Ø¡ Ø§Ù„Ø§ØµØ·Ù†Ø§Ø¹ÙŠ (ArXiv)\n\n" + summary)

    for p in fresh:
        DB.arxiv_mark(p["arxiv_id"], p["title"])
    return f"âœ… ØªÙ… Ù†Ø´Ø± {len(fresh)} Ø¨Ø­Ø« Ø¬Ø¯ÙŠØ¯."


def publish_trending_models(top_n: int = 5) -> str:
    """Notify the channel of newly-trending open-source LLMs."""
    if not CHAT_ID:
        return "âŒ CHAT_ID Ù…ÙÙ‚ÙˆØ¯."
    models = fetch_trending_models()
    fresh = [m for m in models if DB.model_is_new(m["id"])][:top_n]
    if not fresh:
        return "ðŸ“­ Ù…Ø§ ÙƒÙˆ Ù†Ù…Ø§Ø°Ø¬ Ø±Ø§Ø¦Ø¬Ø© Ø¬Ø¯ÙŠØ¯Ø©."

    block = "\n".join(
        f"Ø§Ù„Ù†Ù…ÙˆØ°Ø¬: {m['id']} | â¤ï¸ {m['likes']} | â¬‡ï¸ {m['downloads']}" for m in fresh
    )
    note = LLM.chat(MODELS_PROMPT, block, temperature=0.4)
    _send_long(CHAT_ID, "ðŸ¤— Ù†Ù…Ø§Ø°Ø¬ Open-Source Ø±Ø§Ø¦Ø¬Ø© Ø¬Ø¯ÙŠØ¯Ø©\n\n" + note)

    for m in fresh:
        DB.model_mark(m["id"])
    return f"âœ… ØªÙ… Ù†Ø´Ø± {len(fresh)} Ù†Ù…ÙˆØ°Ø¬ Ø¬Ø¯ÙŠØ¯."


def publish_breaking(limit: int = 10) -> str:
    """On-demand hyper-focused breaking bulletin for the AI-agent / LLM niches.

    Shares the `published_news_hashes` dedup table with the daily news job, so
    /breaking never re-broadcasts an item the daily bulletin already sent (and
    vice versa). To make /breaking always re-pull regardless of history, remove
    the `DB.news_is_new(key)` check below.
    """
    if not CHAT_ID:
        return "âŒ CHAT_ID Ù…ÙÙ‚ÙˆØ¯."
    raw = fetch_breaking_items()
    fresh, seen = [], set()
    for it in raw:
        if not (it.get("title") or it.get("url")):
            continue
        key = dedup_key(it["title"], it["url"])
        if key in seen or not DB.news_is_new(key):
            continue
        seen.add(key)
        it["_key"] = key
        fresh.append(it)
    if not fresh:
        return "ðŸ“­ Ù…Ø§ ÙƒÙˆ ØªØ·ÙˆØ±Ø§Øª Ø¹Ø§Ø¬Ù„Ø© Ø¬Ø¯ÙŠØ¯Ø© Ø¨Ù…Ø¬Ø§Ù„Ø§Øª Ø§Ù„Ù€ AI Agents / LLMs Ù‡Ø³Ù‡."
    batch = fresh[:limit]

    block = "\n\n".join(
        f"Ø§Ù„Ø¹Ù†ÙˆØ§Ù†: {it['title']}\nØ§Ù„Ù…ØµØ¯Ø±: {it['source']}\n"
        f"Ø§Ù„ØªÙØ§ØµÙŠÙ„: {it['summary']}\nØ§Ù„Ø±Ø§Ø¨Ø·: {it['url']}"
        for it in batch
    )
    bulletin = LLM.chat(BREAKING_PROMPT, block, temperature=0.5)
    _send_long(CHAT_ID, "ðŸš¨ Ø¹Ø§Ø¬Ù„: Ø£Ø®Ø¨Ø§Ø± Ø§Ù„Ù€ AI Agents ÙˆØ§Ù„Ù€ LLMs\n\n" + bulletin)

    for it in batch:
        DB.news_mark(it["_key"], normalize_url(it["url"]), it["title"])
    return f"âœ… ØªÙ… Ù†Ø´Ø± {len(batch)} Ø®Ø¨Ø± Ø¹Ø§Ø¬Ù„."

# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 7. YOUTUBE / MEDIA  (preserved interactive feature, anti-ban chain)
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

PIPED_INSTANCES = [
    "https://pipedapi.kavin.rocks", "https://pipedapi.tokhmi.xyz",
    "https://pipedapi.moomoo.me", "https://pipedapi.syncpundit.io",
]
INVIDIOUS_INSTANCES = [
    "https://inv.nadeko.net", "https://iv.ggtyler.dev",
    "https://invidious.lunar.icu", "https://yt.artemislena.eu",
]


def _extract_video_id(url: str) -> str:
    patterns = [
        r"(?:youtube\.com/watch\?v=)([^&\n?#]+)",
        r"(?:youtu\.be/)([^?\n]+)",
        r"(?:youtube\.com/embed/)([^?\n]+)",
        r"(?:youtube\.com/shorts/)([^?\n]+)",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        return url
    raise ValueError(f"Cannot extract video ID from: {url}")


def is_youtube_url(url: str) -> bool:
    try:
        _extract_video_id(url)
        return True
    except ValueError:
        return False


def _stream_to_file(stream_url: str, path: Path) -> None:
    with requests.get(stream_url, stream=True, timeout=120,
                      headers={"User-Agent": random.choice(USER_AGENTS)}) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)


def _download_piped(video_id: str, out_dir: Path) -> Optional[str]:
    random.shuffle(PIPED_INSTANCES)
    for inst in PIPED_INSTANCES:
        try:
            data = requests.get(f"{inst}/streams/{video_id}", timeout=8,
                                headers={"User-Agent": "Mozilla/5.0"}).json()
            streams = data.get("audioStreams", [])
            if not streams:
                continue
            best = max(streams, key=lambda x: x.get("bitrate", 0) or 0)
            if not best.get("url"):
                continue
            path = out_dir / f"{video_id}.m4a"
            _stream_to_file(best["url"], path)
            return str(path)
        except Exception as exc:
            log.warning("Piped %s failed: %s", inst, exc)
    return None


def _download_invidious(video_id: str, out_dir: Path) -> Optional[str]:
    random.shuffle(INVIDIOUS_INSTANCES)
    for inst in INVIDIOUS_INSTANCES:
        try:
            info = requests.get(f"{inst}/api/v1/videos/{video_id}", timeout=10,
                                headers={"User-Agent": "Mozilla/5.0"}).json()
            fmts = info.get("adaptiveFormats", []) + info.get("formatStreams", [])
            audio = [f for f in fmts if "audio" in f.get("type", "")]
            if not audio or not audio[0].get("url"):
                continue
            path = out_dir / f"{video_id}.m4a"
            _stream_to_file(audio[0]["url"], path)
            return str(path)
        except Exception as exc:
            log.warning("Invidious %s failed: %s", inst, exc)
    return None


def _ytdlp_fallback(url: str, out_dir: Path) -> Optional[str]:
    if not yt_dlp:
        return None
    opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "quiet": True, "no_warnings": True, "geo_bypass": True,
        "extractor_args": {"youtube": {"player_client": ["android"]}},
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            cands = list(out_dir.glob(f"{info['id']}*"))
            return str(cands[0]) if cands else None
    except Exception as exc:
        log.error("yt-dlp fallback failed: %s", exc)
    return None


def download_youtube_audio(url: str, output_path: str = None) -> str:
    out_dir = Path(output_path or BOT_DATA_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    vid = _extract_video_id(url)
    for fn in (lambda: _download_piped(vid, out_dir),
               lambda: _download_invidious(vid, out_dir),
               lambda: _ytdlp_fallback(url, out_dir)):
        path = fn()
        if path:
            return path
    raise RuntimeError(f"All download strategies failed for: {url}")


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 8. TELEGRAM HANDLERS
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

def _get_mem(uid: int) -> list[dict]:
    return USER_MEMORY.setdefault(uid, [])


def _add_mem(uid: int, role: str, content: str) -> None:
    mem = _get_mem(uid)
    mem.append({"role": role, "content": content})
    if len(mem) > 12:
        mem.pop(0)


def setup_menu(bot: telebot.TeleBot) -> None:
    try:
        bot.set_my_commands([
            BotCommand("start", "ðŸš€ ØªØ´ØºÙŠÙ„ Ø§Ù„Ù†Ø¸Ø§Ù…"),
            BotCommand("status", "ðŸ“Š Ø­Ø§Ù„Ø© Ø§Ù„Ø³ÙŠØ±ÙØ±"),
            BotCommand("chat", "ðŸ’¬ ÙˆØ¶Ø¹ Ø§Ù„Ø¯Ø±Ø¯Ø´Ø© Ø§Ù„Ø°ÙƒÙŠØ©"),
            BotCommand("dl", "ðŸ“¥ ÙˆØ¶Ø¹ Ø§Ù„ØªØ­Ù…ÙŠÙ„"),
            BotCommand("build", "ðŸ—ï¸ Ù‡Ù†Ø¯Ø³Ø© Ø§Ù„Ù…Ø´Ø§Ø±ÙŠØ¹"),
            BotCommand("prompt", "ðŸŽ¯ Ù…Ù‡Ù†Ø¯Ø³ Ø§Ù„Ø£ÙˆØ§Ù…Ø±"),
            BotCommand("fetch", "ðŸ“¦ Ø³Ø­Ø¨ ÙƒÙˆØ¯ Ù…Ø´Ø±ÙˆØ¹"),
            BotCommand("library", "ðŸ”– Ù…ÙƒØªØ¨ØªÙŠ"),
            BotCommand("sendnews", "ðŸ“° Ù†Ø´Ø± Ø£Ø®Ø¨Ø§Ø± AI"),
            BotCommand("sendtools", "ðŸ› ï¸ Ù†Ø´Ø± Ø£Ø¯ÙˆØ§Øª GitHub"),
            BotCommand("senddeals", "ðŸŽ ØµÙŠØ¯ Ø¹Ø±ÙˆØ¶ Ù…Ø¬Ø§Ù†ÙŠØ©"),
            BotCommand("sendpapers", "ðŸ§ª Ù†Ø´Ø± Ø£Ø¨Ø­Ø§Ø« ArXiv"),
            BotCommand("sendmodels", "ðŸ¤— Ù†Ø´Ø± Ù†Ù…Ø§Ø°Ø¬ Ø±Ø§Ø¦Ø¬Ø©"),
            BotCommand("breaking", "ðŸš¨ Ø£Ø®Ø¨Ø§Ø± AI Agents/LLMs Ø¹Ø§Ø¬Ù„Ø©"),
            BotCommand("dbstats", "ðŸ“Š Ø¥Ø­ØµØ§Ø¦ÙŠØ§Øª Ù‚Ø§Ø¹Ø¯Ø© Ø§Ù„Ø¨ÙŠØ§Ù†Ø§Øª"),
            BotCommand("providers", "🔧 حالة مزودو الذكاء الاصطناعي"),
        ])
    except Exception:
        log.warning("Could not set Telegram command menu")


def register_handlers(bot: telebot.TeleBot) -> None:
    """Attach all command + message handlers to the bot instance."""

    @bot.message_handler(commands=["status", "fetch", "sendnews", "sendtools",
                                   "senddeals", "sendpapers", "sendmodels", "breaking",
                                   "dbstats", "providers"])
    def fast_commands(msg):
        cmd = msg.text.split("@")[0].replace("/", "").split()[0]
        if cmd == "status":
            active_ids = ", ".join(LLM.active_provider_ids[:3])
            bot.reply_to(
                msg,
                "✅ حالة البوت: شغال ومستقر\n"
                f"🧠 مزودو الذكاء: {active_ids}\n"
                "🗄️ قاعدة البيانات: SQLite نشطة\n"
                "⏰ المهام المجدولة تشتغل بالخلفية.",
            )
        elif cmd == "fetch":
            bot.reply_to(msg, "ðŸ“¦ Ø£Ø±Ø³Ù„ Ø±Ø§Ø¨Ø· Ù…Ø³ØªÙˆØ¯Ø¹ GitHub Ù„Ø³Ø­Ø¨Ù‡ (Ù…Ø«Ø§Ù„: https://github.com/user/repo).")
        elif cmd == "dbstats":
            counts = DB.stats()
            bot.reply_to(
                msg,
                f"ðŸ“Š Ø¥Ø­ØµØ§Ø¦ÙŠØ§Øª Ù‚Ø§Ø¹Ø¯Ø© Ø§Ù„Ø¨ÙŠØ§Ù†Ø§Øª:\n"
                f"ðŸ—ž Ø£Ø®Ø¨Ø§Ø± Ù…ÙØ±Ø³Ù„Ø©: {counts['published_news_hashes']}\n"
                f"ðŸ›  Ø£Ø¯ÙˆØ§Øª GitHub: {counts['notified_github_tools']}\n"
                f"ðŸ§ª Ø£Ø¨Ø­Ø§Ø« ArXiv: {counts['notified_arxiv']}\n"
                f"ðŸ¤— Ù†Ù…Ø§Ø°Ø¬ HF: {counts['notified_models']}\n"
                f"ðŸ—„ Ù…Ø³Ø§Ø± DB: {DB_PATH}",
            )
        elif cmd == "providers":
            health = DB.get_all_provider_health()
            configured_ids = {n.node_id for n in LLM._nodes}
            static_ids = {cfg[0] for cfg in _PROVIDER_NODES_CONFIG}
            now_iso = datetime.now(tz=timezone.utc).isoformat()
            lines = ["🔧 حالة مزودو الذكاء الاصطناعي:\n"]
            for (nid, _prov, _url, model, _pri, key_env, _audio) in _PROVIDER_NODES_CONFIG:
                if nid not in configured_ids:
                    lines.append(f"⚙️ {nid} | {model}\n   غير مفعّل ({key_env} غير موجود)")
                    continue
                h = health.get(nid, {})
                status = h.get("status", "active")
                latency = h.get("avg_latency_ms", 0.0)
                last_ok = (h.get("last_ok_at") or "---")[:16]
                rl_until = (h.get("rate_limited_until") or "")[:16]
                failures = h.get("consecutive_failures", 0)
                last_err = (h.get("last_err") or "")[:80]
                if status == "active":
                    detail = f"✅ نشط | استجابة: {latency:.0f}ms | آخر نشاط: {last_ok}"
                elif status == "rate_limited":
                    detail = f"⏳ محدود مؤقتاً حتى: {rl_until}"
                else:
                    detail = f"❌ معطل ({failures} خطأ) | آخر خطأ: {last_err}"
                lines.append(f"{nid} | {model}\n   {detail}")
            discovered = {nid: h for nid, h in health.items() if nid not in static_ids}
            if discovered:
                lines.append("\n🔍 نماذج OpenRouter مكتشفة تلقائياً:")
                for nid, h in sorted(discovered.items()):
                    model = h.get("model", nid)
                    status = h.get("status", "active")
                    latency = h.get("avg_latency_ms", 0.0)
                    last_ok = (h.get("last_ok_at") or "---")[:16]
                    if status == "active":
                        detail = f"✅ نشط | {latency:.0f}ms | {last_ok}"
                    elif status == "rate_limited":
                        rl_until = (h.get("rate_limited_until") or "")[:16]
                        detail = f"⏳ محدود حتى: {rl_until}"
                    else:
                        err = (h.get("last_err") or "")[:60]
                        detail = f"❌ معطل | {err}"
                    lines.append(f"{model}\n   {detail}")
            bot.reply_to(msg, "\n\n".join(lines))
        else:
            jobs = {
                "sendnews": ("â³ Ø¬Ø§Ø±ÙŠ Ø¬Ù…Ø¹ Ø§Ù„Ø£Ø®Ø¨Ø§Ø±...", publish_news),
                "sendtools": ("â³ Ø¬Ø§Ø±ÙŠ ÙØ­Øµ GitHub...", publish_github_tools),
                "senddeals": ("â³ Ø¬Ø§Ø±ÙŠ Ù…Ø³Ø­ Ø§Ù„Ø¹Ø±ÙˆØ¶...", publish_deals),
                "sendpapers": ("â³ Ø¬Ø§Ø±ÙŠ Ø¬Ù„Ø¨ Ø£Ø¨Ø­Ø§Ø« ArXiv...", publish_arxiv),
                "sendmodels": ("â³ Ø¬Ø§Ø±ÙŠ ÙØ­Øµ Ø§Ù„Ù†Ù…Ø§Ø°Ø¬ Ø§Ù„Ø±Ø§Ø¦Ø¬Ø©...", publish_trending_models),
                "breaking": ("ðŸš¨ Ø¬Ø§Ø±ÙŠ Ø¬Ù…Ø¹ Ø¢Ø®Ø± Ø§Ù„ØªØ·ÙˆØ±Ø§Øª Ø§Ù„Ø¹Ø§Ø¬Ù„Ø© Ø¨Ù…Ø¬Ø§Ù„ Ø§Ù„Ù€ AI Agents...", publish_breaking),
            }
            wait_text, fn = jobs[cmd]
            bot.reply_to(msg, wait_text)
            try:
                bot.reply_to(msg, fn())
            except Exception as exc:
                log.exception("On-demand job %s failed", cmd)
                bot.reply_to(msg, f"âŒ ØµØ§Ø± Ø®Ø·Ø£: {exc}")

    @bot.message_handler(commands=["start", "chat", "dl", "build", "prompt", "library"])
    def cmd_handler(msg):
        uid = msg.from_user.id
        cmd = msg.text.split("@")[0].replace("/", "").split()[0]
        USER_STATE[uid] = cmd
        if cmd == "start":
            USER_STATE[uid] = "chat"
            bot.reply_to(msg, "ðŸš€ Ø£Ù‡Ù„Ø§Ù‹ Ø¨Ùƒ! Ø§Ù„Ù†Ø¸Ø§Ù… Ø´ØºØ§Ù„ ÙˆÙ…Ø³ØªØ¹Ø¯. Ø§Ø³ØªØ®Ø¯Ù… Ø§Ù„Ù‚Ø§Ø¦Ù…Ø© (Menu) Ù„Ø§Ø®ØªÙŠØ§Ø± Ø§Ù„Ø£Ø¯Ø§Ø©.")
        elif cmd == "chat":
            USER_STATE[uid] = "chat"
            bot.reply_to(msg, "ðŸ’¬ ÙˆØ¶Ø¹ Ø§Ù„Ø¯Ø±Ø¯Ø´Ø© Ø§Ù„Ø°ÙƒÙŠØ© ÙØ¹Ù‘Ø§Ù„. Ø§Ø³Ø£Ù„Ù†ÙŠ Ø£ÙŠ Ø´ÙŠ Ø£Ùˆ Ø¯Ø²Ù„ÙŠ Ø¨ØµÙ…Ø© ØµÙˆØª.")
        elif cmd == "dl":
            bot.reply_to(msg, "ðŸ“¥ ÙˆØ¶Ø¹ Ø§Ù„ØªØ­Ù…ÙŠÙ„ ÙØ¹Ù‘Ø§Ù„. Ø¯Ø²Ù„ÙŠ Ø±Ø§Ø¨Ø· (ÙŠÙˆØªÙŠÙˆØ¨ Ø£Ùˆ ØºÙŠØ±Ù‡). Ù„Ù„Ø¥Ù„ØºØ§Ø¡ Ø§Ø¶ØºØ· /chat.")
        elif cmd == "build":
            bot.reply_to(msg, "ðŸ—ï¸ ÙˆØ¶Ø¹ Ù‡Ù†Ø¯Ø³Ø© Ø§Ù„Ù…Ø´Ø§Ø±ÙŠØ¹: Ø§ÙƒØªØ¨Ù„ÙŠ ÙÙƒØ±ØªÙƒ ÙˆØ±Ø§Ø­ Ø§Ù†Ø·ÙŠÙƒ Ø§Ù„ØªÙ‚Ù†ÙŠØ§Øª ÙˆØ®Ø·Ø© Ø¹Ù…Ù„ ÙˆØ·Ø±Ù‚ Ø±Ø¨Ø­.")
        elif cmd == "prompt":
            bot.reply_to(msg, "ðŸŽ¯ ÙˆØ¶Ø¹ Ù…Ù‡Ù†Ø¯Ø³ Ø§Ù„Ø£ÙˆØ§Ù…Ø±: Ø£Ø±Ø³Ù„ ÙÙƒØ±ØªÙƒ ÙˆØ±Ø§Ø­ Ø§Ø­ÙˆÙ„Ù‡Ø§ Ù„Ù€ Prompt Ø§Ø­ØªØ±Ø§ÙÙŠ.")
        elif cmd == "library":
            USER_STATE[uid] = "chat"
            saved = USER_LIBRARY.get(uid, [])
            bot.reply_to(msg, "ðŸ”– Ù…ÙƒØªØ¨ØªÙƒ:\n\n" + "\n".join(saved) if saved else "Ù…ÙƒØªØ¨ØªÙƒ ÙØ§Ø±ØºØ©.")

    @bot.message_handler(
        func=lambda m: bool(m.text) and "github.com" in m.text and not m.text.startswith("/")
    )
    def github_link(msg):
        wait = bot.reply_to(msg, "â³ Ø¬Ø§Ø±ÙŠ Ø³Ø­Ø¨ Ø£ÙƒÙˆØ§Ø¯ Ø§Ù„Ù…Ø³ØªÙˆØ¯Ø¹...")
        try:
            m = re.search(r"github\.com/([\w-]+/[\w.-]+)", msg.text.strip())
            if not m:
                bot.edit_message_text("âŒ Ø±Ø§Ø¨Ø· GitHub ØºÙŠØ± ØµØ­ÙŠØ­.", msg.chat.id, wait.message_id)
                return
            repo = m.group(1).rstrip("/")
            resp = requests.get(f"https://gitingest.com/raw/{repo}",
                                headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
            if resp.status_code == 200 and resp.content:
                stream = io.BytesIO(resp.content)
                stream.name = f"{repo.replace('/', '_')}_source.txt"
                bot.send_document(msg.chat.id, stream, caption="âœ… Ø§ÙƒØªÙ…Ù„ Ø§Ù„Ø³Ø­Ø¨! ØªÙØ¶Ù„ Ø§Ù„Ù…Ø´Ø±ÙˆØ¹.")
                bot.delete_message(msg.chat.id, wait.message_id)
            else:
                bot.edit_message_text("âŒ Ù…Ø§ ÙƒØ¯Ø±Øª Ø§Ø³Ø­Ø¨ Ø§Ù„Ù…Ø³ØªÙˆØ¯Ø¹ (Ø®Ø§Øµ Ø£Ùˆ ÙƒØ¨ÙŠØ± Ø¬Ø¯Ø§Ù‹).",
                                      msg.chat.id, wait.message_id)
        except Exception:
            log.exception("GitHub fetch failed")
            bot.edit_message_text("âŒ ØµØ§Ø± Ø®Ø·Ø£ Ø£Ø«Ù†Ø§Ø¡ Ø§Ù„Ø³Ø­Ø¨.", msg.chat.id, wait.message_id)

    @bot.message_handler(content_types=["document"])
    def handle_document(msg):
        bot.reply_to(msg, "â³ Ø¬Ø§Ø±ÙŠ Ù‚Ø±Ø§Ø¡Ø© Ø§Ù„Ù…Ù„Ù Ø¨Ø¹Ù…Ù‚...")
        try:
            info = bot.get_file(msg.document.file_id)
            blob = bot.download_file(info.file_path)
            if msg.document.file_name.endswith(".pdf") and PyPDF2:
                pdf = PyPDF2.PdfReader(io.BytesIO(blob))
                text = " ".join(p.extract_text() or "" for p in pdf.pages)
            else:
                text = blob.decode("utf-8", errors="ignore")
            sys_prompt = (
                "Ø£Ù†Øª Ø¨Ø§Ø­Ø« Ø°ÙƒÙŠ Ø¹Ø±Ø§Ù‚ÙŠ. Ø§Ù‚Ø±Ø£ Ø§Ù„Ù…Ø³ØªÙ†Ø¯ ÙˆØ§Ø³ØªØ®Ø±Ø¬: 1) Ø§Ù„Ø®Ù„Ø§ØµØ© Ø§Ù„Ù…ÙÙŠØ¯Ø©ØŒ "
                "2) Ø§Ù„Ù†Ù‚Ø§Ø· Ø§Ù„Ù‚Ø§Ø¨Ù„Ø© Ù„Ù„ØªØ·Ø¨ÙŠÙ‚ Ø§Ù„Ø¹Ù…Ù„ÙŠ. " + _IRAQI_STYLE
            )
            bot.reply_to(msg, LLM.chat(sys_prompt, text[:15000]))
        except Exception:
            log.exception("Document handling failed")
            bot.reply_to(msg, "âš ï¸ Ù…Ø´ÙƒÙ„Ø© Ø¨Ù‚Ø±Ø§Ø¡Ø© Ø§Ù„Ù…Ù„Ù.")

    @bot.message_handler(content_types=["text", "voice"])
    def orchestrator(msg):
        if msg.content_type == "text" and msg.text.startswith("/"):
            return
        uid = msg.from_user.id
        state = USER_STATE.get(uid, "chat")
        try:
            bot.send_chat_action(msg.chat.id, "typing")
        except Exception:
            pass

        # Resolve input text (transcribe voice if needed).
        if msg.content_type == "voice":
            bot.reply_to(msg, "ðŸŽ™ï¸ Ø¬Ø§Ø±ÙŠ ØªØ­ÙˆÙŠÙ„ Ø§Ù„ØµÙˆØª Ø¥Ù„Ù‰ Ù†Øµ...")
            info = bot.get_file(msg.voice.file_id)
            blob = bot.download_file(info.file_path)
            text = LLM.transcribe(blob)
            if not text:
                bot.reply_to(msg, "âš ï¸ ÙØ´Ù„ ØªØ­ÙˆÙŠÙ„ Ø§Ù„ØµÙˆØª Ù„Ù†Øµ.")
                return
            bot.reply_to(msg, f"ðŸ“ Ø³Ù…Ø¹ØªÙƒ ØªÙƒÙˆÙ„:\n{text}\n\nâ³ Ø¬Ø§Ø±ÙŠ Ø§Ù„ØªÙ†ÙÙŠØ°...")
        else:
            text = msg.text.strip()
        if not text:
            bot.reply_to(msg, "âš ï¸ Ù…Ø§ ÙƒØ¯Ø±Øª Ø§ÙÙ‡Ù… Ø§Ù„Ø±Ø³Ø§Ù„Ø©.")
            return

        # Mode dispatch.
        if state == "dl":
            if not text.startswith("http"):
                bot.reply_to(msg, "âš ï¸ Ù‡Ø°Ø§ Ù…Ùˆ Ø±Ø§Ø¨Ø·. Ø¯Ø²Ù„ÙŠ Ø±Ø§Ø¨Ø· Ø´ØºØ§Ù„ Ø£Ùˆ Ø§Ø¶ØºØ· /chat Ù„Ù„Ø¥Ù„ØºØ§Ø¡.")
                return
            bot.reply_to(msg, "â³ Ø¬Ø§Ø±ÙŠ Ø§Ù„ØªØ­Ù…ÙŠÙ„ Ø¨ÙˆØ¶Ø¹ ØªØ®Ø·ÙŠ Ø§Ù„Ø­Ø¸Ø±...")
            try:
                if is_youtube_url(text):
                    path = download_youtube_audio(text)
                    with open(path, "rb") as f:
                        bot.send_audio(CHAT_ID, f, caption="âœ… ØªÙ… ØªØ­Ù…ÙŠÙ„ Ø§Ù„ØµÙˆØª.")
                    os.remove(path)
                    bot.reply_to(msg, "âœ… ØªÙ… Ø§Ù„Ø±ÙØ¹ Ù„Ù‚Ù†Ø§ØªÙƒ.")
                elif UniversalDownloader:
                    res = UniversalDownloader().download_media(text)
                    if res.get("type") == "direct":
                        with open(res["path"], "rb") as f:
                            bot.send_document(CHAT_ID, f, caption=f"âœ… {res.get('title','')}")
                        os.remove(res["path"])
                    elif res.get("type") == "link":
                        bot.send_message(CHAT_ID, f"ðŸ“¦ Ù…Ù„Ù Ø¶Ø®Ù…:\n{res.get('title','')}\nðŸ”— {res.get('url','')}")
                    bot.reply_to(msg, "âœ… ØªÙ… Ø§Ù„Ø±ÙØ¹ Ù„Ù‚Ù†Ø§ØªÙƒ.")
                else:
                    bot.reply_to(msg, "âš ï¸ ØªØ­Ù…ÙŠÙ„ Ø§Ù„Ø±ÙˆØ§Ø¨Ø· Ø§Ù„Ø¹Ø§Ù…Ø© ØºÙŠØ± Ù…ÙØ¹Ù‘Ù„ (downloader ØºÙŠØ± Ù…ÙˆØ¬ÙˆØ¯). Ø§Ù„ÙŠÙˆØªÙŠÙˆØ¨ ÙŠØ´ØªØºÙ„ Ø¹Ø§Ø¯ÙŠ.")
            except Exception as exc:
                bot.reply_to(msg, f"âŒ ÙØ´Ù„ Ø§Ù„ØªØ­Ù…ÙŠÙ„: {exc}")

        elif state == "build":
            sys_prompt = (
                "Ø£Ù†Øª Ù…Ù‡Ù†Ø¯Ø³ Ø¨Ø±Ù…Ø¬ÙŠØ§Øª ÙˆÙ…Ø³ØªØ´Ø§Ø± ØªÙ‚Ù†ÙŠ Ø¹Ø±Ø§Ù‚ÙŠ. Ù„Ù„ÙÙƒØ±Ø© Ø§Ù„Ù…Ø±Ø³Ù„Ø© Ù‚Ø¯Ù‘Ù…: "
                "1) ØªÙ„Ø®ÙŠØµ Ø¨Ø¬Ù…Ù„ØªÙŠÙ†ØŒ 2) Ø§Ù„ØªÙ‚Ù†ÙŠØ§Øª Ø§Ù„Ù…Ù‚ØªØ±Ø­Ø© ÙˆØ³Ø¨Ø¨Ù‡Ø§ØŒ 3) Ø®Ø·Ø© Ø¹Ù…Ù„ Ø®Ø·ÙˆØ© Ø¨Ø®Ø·ÙˆØ©ØŒ "
                "4) Ø·Ø±Ù‚ Ø§Ù„Ø±Ø¨Ø­. " + _IRAQI_STYLE
            )
            bot.reply_to(msg, LLM.chat(sys_prompt, text, temperature=0.5))

        elif state == "prompt":
            sys_prompt = (
                "Ø£Ù†Øª Ù…Ù‡Ù†Ø¯Ø³ Prompts Ù…Ø­ØªØ±Ù. Ø­ÙˆÙ‘Ù„ ÙÙƒØ±Ø© Ø§Ù„Ù…Ø³ØªØ®Ø¯Ù… Ø¥Ù„Ù‰ Prompt Ø¯Ù‚ÙŠÙ‚ ÙŠØ­ØªÙˆÙŠ: "
                "Ø¯ÙˆØ± Ø§Ù„Ù†Ù…ÙˆØ°Ø¬ØŒ Ø§Ù„Ù…Ù‡Ù…Ø© Ø¨Ø§Ù„ØªÙØµÙŠÙ„ØŒ Ø§Ù„ØªÙ†Ø³ÙŠÙ‚ Ø§Ù„Ù…Ø·Ù„ÙˆØ¨ØŒ ÙˆØ§Ù„Ù‚ÙŠÙˆØ¯. Ø§ÙƒØªØ¨ Ø§Ù„Ù€ Prompt "
                "Ø¨Ø§Ù„Ø¥Ù†ÙƒÙ„ÙŠØ²ÙŠØ©ØŒ ÙˆØ£Ø¶Ù Ø´Ø±Ø­ Ø¨Ø³ÙŠØ· Ø¨Ø§Ù„Ø¹Ø±Ø¨ÙŠ Ø¹Ù† Ø·Ø±ÙŠÙ‚Ø© Ø§Ø³ØªØ®Ø¯Ø§Ù…Ù‡."
            )
            bot.reply_to(msg, LLM.chat(sys_prompt, text, temperature=0.4))

        elif state == "fetch":
            if not text.startswith("http"):
                bot.reply_to(msg, "âš ï¸ Ø£Ø±Ø³Ù„ Ø±Ø§Ø¨Ø· Ù…Ø³ØªÙˆØ¯Ø¹ GitHub.")
                return
            zip_url = text.rstrip("/") + "/archive/refs/heads/main.zip"
            bot.reply_to(msg, f"ðŸ“¦ Ø±Ø§Ø¨Ø· ØªØ­Ù…ÙŠÙ„ ZIP:\n{zip_url}\n(Ø¥Ø°Ø§ ÙƒØ§Ù† Ø§Ù„ÙØ±Ø¹ Ø§Ù„Ø±Ø¦ÙŠØ³ÙŠ Ø§Ø³Ù…Ù‡ main)")

        else:  # chat (default)
            _add_mem(uid, "user", text)
            messages = [{"role": "system", "content":
                         "Ø£Ù†Øª Ù…Ø³Ø§Ø¹Ø¯ Ø°ÙƒÙŠ ÙˆÙ…Ø¨Ø±Ù…Ø¬ Ø¹Ø±Ø§Ù‚ÙŠ Ø®Ø¨ÙŠØ±. Ø£Ø¬Ø¨ Ø¨Ø¯Ù‚Ø© ÙˆØ¨Ù„Ù‡Ø¬Ø© Ø¹Ø±Ø§Ù‚ÙŠØ© Ù„Ø·ÙŠÙØ© Ù…Ø¹ Ø£Ù…Ø«Ù„Ø© Ø¹Ù…Ù„ÙŠØ© Ø¥Ø°Ø§ Ø£Ù…ÙƒÙ†."}]
            messages.extend(_get_mem(uid))
            reply = LLM.chat_history(messages, temperature=0.7)
            _add_mem(uid, "assistant", reply)
            bot.reply_to(msg, reply)


# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
# 9. BOOTSTRAP
# â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•

def build_scheduler() -> BackgroundScheduler:
    """Register all cron jobs (staggered to avoid LLM/API bursts)."""
    sched = BackgroundScheduler(timezone="UTC")
    sched.add_job(revalidate_providers, "cron", hour=8, minute=0, id="revalidate")
    sched.add_job(discover_openrouter_free_models, "cron", hour=8, minute=30, id="discover_free")
    sched.add_job(publish_news, "cron", hour=9, minute=0, id="news")
    sched.add_job(publish_github_tools, "cron", hour=10, minute=0, id="tools")
    sched.add_job(publish_arxiv, "cron", hour=11, minute=0, id="arxiv")
    sched.add_job(publish_deals, "cron", hour=12, minute=0, id="deals")
    sched.add_job(publish_trending_models, "cron", hour=13, minute=0, id="models")
    sched.add_job(validate_providers, "interval", hours=4, id="validate_providers")
    return sched


def main() -> None:
    global DB, LLM, BOT

    if not TELEGRAM_TOKEN:
        log.critical("Ø§Ù„Ù†Ø¸Ø§Ù… Ù…ØªÙˆÙ‚Ù: TELEGRAM_TOKEN Ø£Ùˆ GROQ_API_KEY Ù…ÙÙ‚ÙˆØ¯.")
        sys.exit(1)

    DB = Database(DB_PATH)
    LLM = LLMOrchestrator()
    BOT = telebot.TeleBot(TELEGRAM_TOKEN)

    register_handlers(BOT)
    setup_menu(BOT)

    scheduler = build_scheduler()
    scheduler.start()
    log.info("Scheduler started with %d jobs", len(scheduler.get_jobs()))

    log.info("ðŸš€ AI OS starting (long polling)...")
    while True:
        try:
            BOT.infinity_polling(timeout=20, long_polling_timeout=10)
        except Exception as exc:
            log.error("Polling crashed: %s â€” restarting in 5s", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
