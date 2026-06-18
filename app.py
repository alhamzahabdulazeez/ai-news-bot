// app.py (Part 1/6)
"""
Telegram AI OS — Refactored monolith.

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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlsplit, urlunsplit

import feedparser
import requests
import telebot
from apscheduler.schedulers.background import BackgroundScheduler
from groq import Groq
from telebot.types import BotCommand

# Optional 3rd-party modules — degrade gracefully if absent.
try:
    from downloader import UniversalDownloader
except Exception:  # pragma: no cover - optional dependency
    UniversalDownloader = None

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    yt_dlp = None

try:
    from gtts import gTTS
except ImportError:  # pragma: no cover
    gTTS = None

try:
    import PyPDF2
except ImportError:  # pragma: no cover
    PyPDF2 = None


# ════════════════════════════════════════════════════════════════════════
# 1. CONFIG / ENV
# ════════════════════════════════════════════════════════════════════════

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

# Ordered model failover preference. Intersected at runtime with the models
# Groq actually serves, so decommissioned names are silently skipped.
MODEL_PREFERENCES = [
    "llama-3.3-70b-versatile",
    "llama-3.1-70b-versatile",
    "llama-3.1-8b-instant",
    "llama-3.2-90b-text-preview",
    "mixtral-8x7b-32768",
    "gemma2-9b-it",
]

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
// app.py (Part 2/6)

# ════════════════════════════════════════════════════════════════════════
# 2. DATABASE LAYER  (thread-safe SQLite)
# ════════════════════════════════════════════════════════════════════════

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
        log.info("SQLite ready at %s", path)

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
// app.py (Part 3/6)

# ════════════════════════════════════════════════════════════════════════
# 3. LLM ORCHESTRATOR  (Groq + multi-model failover)
# ════════════════════════════════════════════════════════════════════════

class LLMOrchestrator:
    """Groq client with ordered model failover and Whisper transcription."""

    def __init__(self, api_key: str) -> None:
        self.client = Groq(api_key=api_key)
        self.models = self._resolve_models()
        log.info("LLM failover chain: %s", self.models)

    def _resolve_models(self) -> list[str]:
        """Intersect preferences with live availability, preserving order."""
        try:
            available = {m.id for m in self.client.models.list().data}
            chain = [m for m in MODEL_PREFERENCES if m in available]
            if chain:
                return chain
            # Preferences all gone: fall back to any served chat models.
            return sorted(available)[:4] or [MODEL_PREFERENCES[0]]
        except Exception:
            log.warning("Could not list Groq models; using static preferences")
            return list(MODEL_PREFERENCES)

    def chat(self, system: str, user: str, temperature: float = 0.5,
             max_tokens: int = 2500) -> str:
        """Run a completion, failing over model-by-model on any error."""
        last_err: Optional[Exception] = None
        for model in self.models:
            try:
                resp = self.client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                return resp.choices[0].message.content.strip()
            except Exception as exc:  # rate limit, 5xx, decommissioned model…
                last_err = exc
                log.warning("Model %s failed (%s); failing over", model, exc)
                continue
        log.error("All models exhausted: %s", last_err)
        return "⚠️ كل محركات الذكاء مشغولة هسه. جرب بعد دقيقة لو سمحت."

    def chat_history(self, messages: list[dict], temperature: float = 0.7,
                     max_tokens: int = 2500) -> str:
        last_err: Optional[Exception] = None
        for model in self.models:
            try:
                resp = self.client.chat.completions.create(
                    model=model, messages=messages,
                    temperature=temperature, max_tokens=max_tokens,
                )
                return resp.choices[0].message.content.strip()
            except Exception as exc:
                last_err = exc
                log.warning("Model %s failed (%s); failing over", model, exc)
                continue
        log.error("All models exhausted: %s", last_err)
        return "⚠️ صار خطأ بالمحادثة. جرب مرة لخ."

    def transcribe(self, audio_bytes: bytes) -> Optional[str]:
        try:
            return self.client.audio.transcriptions.create(
                file=("voice.ogg", audio_bytes),
                model="whisper-large-v3",
                response_format="text",
                language="ar",
            )
        except Exception as exc:
            log.error("Whisper transcription failed: %s", exc)
            return None


# ════════════════════════════════════════════════════════════════════════
# 4. SOURCES / SCRAPERS
# ════════════════════════════════════════════════════════════════════════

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
// app.py (Part 4/6)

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
                "summary": a["summary"], "source": f"RSS · {a['source']}",
            })

    # GitHub niche search (already topical; no extra keyword filter needed).
    for r in search_github_breaking():
        items.append({
            "title": r["full_name"], "url": r["url"],
            "summary": f"{r['description']} | ⭐ {r['stars']} | {r['language']}",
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
                    "source": f"Reddit · r/{p.get('subreddit', '')}",
                })
    return items
// app.py (Part 5/6)

# ════════════════════════════════════════════════════════════════════════
# 5. LOCALIZATION PROMPTS  (Iraqi Arabic)
# ════════════════════════════════════════════════════════════════════════

# Shared style guard appended to every broadcast prompt.
_IRAQI_STYLE = (
    "اكتب باللهجة العراقية التقنية الحماسية. خلي المصطلحات التقنية بالإنكليزية "
    "(AI, Machine Learning, GitHub, API...). استخدم رموز تعبيرية مناسبة. "
    "⚠️ ممنوع استخدام علامات الماركداون (نجوم * أو شارحات #)."
)

NEWS_PROMPT = (
    "أنت محرر أخبار ذكاء اصطناعي عراقي محترف. استلمت مجموعة مقالات اليوم. "
    "اكتب 'نشرة أخبار AI يومية' مشوقة تستعرض أهم العناوين، كل خبر بجملتين أو ثلاث "
    "مع ذكر المصدر والرابط. " + _IRAQI_STYLE
)

GITHUB_PROMPT = (
    "أنت مبرمج ومستشار أدوات ذكاء اصطناعي عراقي. استلمت قائمة أدوات GitHub جديدة "
    "مع وصفها و README. اشرح لكل أداة فائدتها العملية (use-case) باختصار، واذكر "
    "النجوم واللغة والرابط. " + _IRAQI_STYLE
)

DEALS_PROMPT = (
    "أنت صياد صفقات عراقي متشدد. استلمت قائمة منشورات. مهمتك استخراج أدوات/خدمات "
    "(ذكاء اصطناعي AI) المجانية بالكامل 100% فقط. تجاهل: التخفيضات والخصومات، "
    "النقاشات والأخبار والمقالات، الكورسات والفيديوهات، وأي شي مو AI. "
    "إذا ما لكيت أي أداة AI مجانية بالكامل، رد بكلمة 'NULL' فقط وبدون أي شي ثاني. "
    "إذا لكيت، اكتب تنبيه لكل أداة يحتوي: الاسم، شرح مبسط للفائدة، والرابط. " + _IRAQI_STYLE
)

ARXIV_PROMPT = (
    "أنت باحث ذكاء اصطناعي عراقي. استلمت ملخصات (abstracts) لأبحاث CS.AI جديدة. "
    "لخص الفكرة الأساسية والـ breakthrough لكل بحث بجملتين بأسلوب مبسط، واذكر العنوان "
    "والرابط. " + _IRAQI_STYLE
)

MODELS_PROMPT = (
    "أنت متابع تقني عراقي لنماذج الذكاء الاصطناعي مفتوحة المصدر. استلمت قائمة نماذج "
    "text-generation رائجة جديدة على HuggingFace. اكتب تنبيه قصير يعرّف بكل نموذج "
    "(الاسم وشنو يميزه إذا تعرف) ورابطه على https://huggingface.co/. " + _IRAQI_STYLE
)

BREAKING_PROMPT = (
    "أنت محرر أخبار ذكاء اصطناعي عراقي متخصص فقط بمجالات: Autonomous AI Coding Agents, "
    "Fully Autonomous Agents, AI Agents, و LLMs. استلمت آخر التطورات بهالنيتشات. اكتب "
    "'نشرة عاجلة' حماسية ومركزة جداً، كل خبر بجملتين أو ثلاث مع ذكر المصدر والرابط. "
    "ركّز فقط على الأشياء المهمة فعلاً بهالمجالات وتجاهل أي شي خارجها. " + _IRAQI_STYLE
)


# ════════════════════════════════════════════════════════════════════════
# 6. PUBLISHERS / JOBS
# ════════════════════════════════════════════════════════════════════════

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
        return "❌ CHAT_ID مفقود."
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
        return "📭 ما كو أخبار AI جديدة اليوم."
    batch = fresh[:limit]

    block = "\n\n".join(
        f"العنوان: {a['title']}\nالمصدر: {a['source']}\n"
        f"الملخص: {a['summary']}\nالرابط: {a['link']}"
        for a in batch
    )
    bulletin = LLM.chat(NEWS_PROMPT, block, temperature=0.6)
    _send_long(CHAT_ID, "📰 نشرة أخبار الذكاء الاصطناعي\n\n" + bulletin)

    for a in batch:
        DB.news_mark(a["_key"], normalize_url(a["link"]), a["title"])
    return f"✅ تم نشر {len(batch)} خبر جديد."


def publish_github_tools(limit: int = 5) -> str:
    """Find new AI repos, ingest READMEs, localize, broadcast."""
    if not CHAT_ID:
        return "❌ CHAT_ID مفقود."
    repos = search_recent_github_tools()
    fresh = [r for r in repos if DB.repo_is_new(r["id"])][:limit]
    if not fresh:
        return "📭 ما كو أدوات GitHub جديدة."

    blocks = []
    for r in fresh:
        readme = fetch_github_readme(r["full_name"])
        blocks.append(
            f"الاسم: {r['full_name']}\nالوصف: {r['description']}\n"
            f"⭐ {r['stars']} | اللغة: {r['language']}\nالرابط: {r['url']}\n"
            f"README: {readme[:800] or 'غير متوفر'}"
        )
    localized = LLM.chat(GITHUB_PROMPT, "\n\n---\n\n".join(blocks), temperature=0.5)
    _send_long(CHAT_ID, "🛠️ أدوات GitHub جديدة\n\n" + localized)

    for r in fresh:
        DB.repo_mark(r["id"], r["full_name"])
    return f"✅ تم نشر {len(fresh)} أداة جديدة."


def publish_deals() -> str:
    """Scan subreddits via official JSON, filter free AI tools, broadcast."""
    if not CHAT_ID:
        return "❌ CHAT_ID مفقود."
    random.shuffle(DEAL_SUBREDDITS)
    posts: list[dict] = []
    for sub in DEAL_SUBREDDITS[:3]:
        posts.extend(fetch_reddit_posts(sub, limit=20))
        if len(posts) >= 40:
            break
    if not posts:
        return "⚠️ Reddit ما رجّع بيانات (ممكن rate limit أو حظر IP)."

    block = "\n\n".join(
        f"العنوان: {p.get('title','')}\nالرابط: {p.get('url','')}" for p in posts[:40]
    )
    result = LLM.chat(DEALS_PROMPT, block, temperature=0.0)
    if result.strip().upper().startswith("NULL"):
        return "⚠️ مسحت Reddit وما لكيت أدوات AI مجانية بالكامل اليوم."
    _send_long(CHAT_ID, "🎁 عروض AI مجانية 100%\n\n" + result)
    return "✅ تم نشر عرض/أدوات AI مجانية."


def publish_arxiv(top_n: int = 3) -> str:
    """Summarize the top new ArXiv CS.AI papers in Iraqi Arabic."""
    if not CHAT_ID:
        return "❌ CHAT_ID مفقود."
    papers = fetch_arxiv_papers()
    fresh = [p for p in papers if p["arxiv_id"] and DB.arxiv_is_new(p["arxiv_id"])][:top_n]
    if not fresh:
        return "📭 ما كو أبحاث ArXiv جديدة."

    block = "\n\n".join(
        f"العنوان: {p['title']}\nالملخص: {p['abstract']}\nالرابط: {p['link']}"
        for p in fresh
    )
    summary = LLM.chat(ARXIV_PROMPT, block, temperature=0.4)
    _send_long(CHAT_ID, "🧪 أحدث أبحاث الذكاء الاصطناعي (ArXiv)\n\n" + summary)

    for p in fresh:
        DB.arxiv_mark(p["arxiv_id"], p["title"])
    return f"✅ تم نشر {len(fresh)} بحث جديد."


def publish_trending_models(top_n: int = 5) -> str:
    """Notify the channel of newly-trending open-source LLMs."""
    if not CHAT_ID:
        return "❌ CHAT_ID مفقود."
    models = fetch_trending_models()
    fresh = [m for m in models if DB.model_is_new(m["id"])][:top_n]
    if not fresh:
        return "📭 ما كو نماذج رائجة جديدة."

    block = "\n".join(
        f"النموذج: {m['id']} | ❤️ {m['likes']} | ⬇️ {m['downloads']}" for m in fresh
    )
    note = LLM.chat(MODELS_PROMPT, block, temperature=0.4)
    _send_long(CHAT_ID, "🤗 نماذج Open-Source رائجة جديدة\n\n" + note)

    for m in fresh:
        DB.model_mark(m["id"])
    return f"✅ تم نشر {len(fresh)} نموذج جديد."


def publish_breaking(limit: int = 10) -> str:
    """On-demand hyper-focused breaking bulletin for the AI-agent / LLM niches.

    Shares the `published_news_hashes` dedup table with the daily news job, so
    /breaking never re-broadcasts an item the daily bulletin already sent (and
    vice versa). To make /breaking always re-pull regardless of history, remove
    the `DB.news_is_new(key)` check below.
    """
    if not CHAT_ID:
        return "❌ CHAT_ID مفقود."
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
        return "📭 ما كو تطورات عاجلة جديدة بمجالات الـ AI Agents / LLMs هسه."
    batch = fresh[:limit]

    block = "\n\n".join(
        f"العنوان: {it['title']}\nالمصدر: {it['source']}\n"
        f"التفاصيل: {it['summary']}\nالرابط: {it['url']}"
        for it in batch
    )
    bulletin = LLM.chat(BREAKING_PROMPT, block, temperature=0.5)
    _send_long(CHAT_ID, "🚨 عاجل: أخبار الـ AI Agents والـ LLMs\n\n" + bulletin)

    for it in batch:
        DB.news_mark(it["_key"], normalize_url(it["url"]), it["title"])
    return f"✅ تم نشر {len(batch)} خبر عاجل."
// app.py (Part 6/6)

# ════════════════════════════════════════════════════════════════════════
# 7. YOUTUBE / MEDIA  (preserved interactive feature, anti-ban chain)
# ════════════════════════════════════════════════════════════════════════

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


# ════════════════════════════════════════════════════════════════════════
# 8. TELEGRAM HANDLERS
# ════════════════════════════════════════════════════════════════════════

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
            BotCommand("start", "🚀 تشغيل النظام"),
            BotCommand("status", "📊 حالة السيرفر"),
            BotCommand("chat", "💬 وضع الدردشة الذكية"),
            BotCommand("dl", "📥 وضع التحميل"),
            BotCommand("build", "🏗️ هندسة المشاريع"),
            BotCommand("prompt", "🎯 مهندس الأوامر"),
            BotCommand("fetch", "📦 سحب كود مشروع"),
            BotCommand("library", "🔖 مكتبتي"),
            BotCommand("sendnews", "📰 نشر أخبار AI"),
            BotCommand("sendtools", "🛠️ نشر أدوات GitHub"),
            BotCommand("senddeals", "🎁 صيد عروض مجانية"),
            BotCommand("sendpapers", "🧪 نشر أبحاث ArXiv"),
            BotCommand("sendmodels", "🤗 نشر نماذج رائجة"),
            BotCommand("breaking", "🚨 أخبار AI Agents/LLMs عاجلة"),
        ])
    except Exception:
        log.warning("Could not set Telegram command menu")


def register_handlers(bot: telebot.TeleBot) -> None:
    """Attach all command + message handlers to the bot instance."""

    @bot.message_handler(commands=["status", "fetch", "sendnews", "sendtools",
                                   "senddeals", "sendpapers", "sendmodels", "breaking"])
    def fast_commands(msg):
        cmd = msg.text.split("@")[0].replace("/", "").split()[0]
        if cmd == "status":
            bot.reply_to(
                msg,
                "✅ حالة البوت: شغال ومستقر\n"
                f"🧠 محركات الذكاء: {', '.join(LLM.models[:3])}\n"
                "🗄️ قاعدة البيانات: SQLite نشطة\n"
                "⏰ المهام المجدولة تشتغل بالخلفية.",
            )
        elif cmd == "fetch":
            bot.reply_to(msg, "📦 أرسل رابط مستودع GitHub لسحبه (مثال: https://github.com/user/repo).")
        else:
            jobs = {
                "sendnews": ("⏳ جاري جمع الأخبار...", publish_news),
                "sendtools": ("⏳ جاري فحص GitHub...", publish_github_tools),
                "senddeals": ("⏳ جاري مسح العروض...", publish_deals),
                "sendpapers": ("⏳ جاري جلب أبحاث ArXiv...", publish_arxiv),
                "sendmodels": ("⏳ جاري فحص النماذج الرائجة...", publish_trending_models),
                "breaking": ("🚨 جاري جمع آخر التطورات العاجلة بمجال الـ AI Agents...", publish_breaking),
            }
            wait_text, fn = jobs[cmd]
            bot.reply_to(msg, wait_text)
            try:
                bot.reply_to(msg, fn())
            except Exception as exc:
                log.exception("On-demand job %s failed", cmd)
                bot.reply_to(msg, f"❌ صار خطأ: {exc}")

    @bot.message_handler(commands=["start", "chat", "dl", "build", "prompt", "library"])
    def cmd_handler(msg):
        uid = msg.from_user.id
        cmd = msg.text.split("@")[0].replace("/", "").split()[0]
        USER_STATE[uid] = cmd
        if cmd == "start":
            USER_STATE[uid] = "chat"
            bot.reply_to(msg, "🚀 أهلاً بك! النظام شغال ومستعد. استخدم القائمة (Menu) لاختيار الأداة.")
        elif cmd == "chat":
            USER_STATE[uid] = "chat"
            bot.reply_to(msg, "💬 وضع الدردشة الذكية فعّال. اسألني أي شي أو دزلي بصمة صوت.")
        elif cmd == "dl":
            bot.reply_to(msg, "📥 وضع التحميل فعّال. دزلي رابط (يوتيوب أو غيره). للإلغاء اضغط /chat.")
        elif cmd == "build":
            bot.reply_to(msg, "🏗️ وضع هندسة المشاريع: اكتبلي فكرتك وراح انطيك التقنيات وخطة عمل وطرق ربح.")
        elif cmd == "prompt":
            bot.reply_to(msg, "🎯 وضع مهندس الأوامر: أرسل فكرتك وراح احولها لـ Prompt احترافي.")
        elif cmd == "library":
            USER_STATE[uid] = "chat"
            saved = USER_LIBRARY.get(uid, [])
            bot.reply_to(msg, "🔖 مكتبتك:\n\n" + "\n".join(saved) if saved else "مكتبتك فارغة.")

    @bot.message_handler(
        func=lambda m: bool(m.text) and "github.com" in m.text and not m.text.startswith("/")
    )
    def github_link(msg):
        wait = bot.reply_to(msg, "⏳ جاري سحب أكواد المستودع...")
        try:
            m = re.search(r"github\.com/([\w-]+/[\w.-]+)", msg.text.strip())
            if not m:
                bot.edit_message_text("❌ رابط GitHub غير صحيح.", msg.chat.id, wait.message_id)
                return
            repo = m.group(1).rstrip("/")
            resp = requests.get(f"https://gitingest.com/raw/{repo}",
                                headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
            if resp.status_code == 200 and resp.content:
                stream = io.BytesIO(resp.content)
                stream.name = f"{repo.replace('/', '_')}_source.txt"
                bot.send_document(msg.chat.id, stream, caption="✅ اكتمل السحب! تفضل المشروع.")
                bot.delete_message(msg.chat.id, wait.message_id)
            else:
                bot.edit_message_text("❌ ما كدرت اسحب المستودع (خاص أو كبير جداً).",
                                      msg.chat.id, wait.message_id)
        except Exception:
            log.exception("GitHub fetch failed")
            bot.edit_message_text("❌ صار خطأ أثناء السحب.", msg.chat.id, wait.message_id)

    @bot.message_handler(content_types=["document"])
    def handle_document(msg):
        bot.reply_to(msg, "⏳ جاري قراءة الملف بعمق...")
        try:
            info = bot.get_file(msg.document.file_id)
            blob = bot.download_file(info.file_path)
            if msg.document.file_name.endswith(".pdf") and PyPDF2:
                pdf = PyPDF2.PdfReader(io.BytesIO(blob))
                text = " ".join(p.extract_text() or "" for p in pdf.pages)
            else:
                text = blob.decode("utf-8", errors="ignore")
            sys_prompt = (
                "أنت باحث ذكي عراقي. اقرأ المستند واستخرج: 1) الخلاصة المفيدة، "
                "2) النقاط القابلة للتطبيق العملي. " + _IRAQI_STYLE
            )
            bot.reply_to(msg, LLM.chat(sys_prompt, text[:15000]))
        except Exception:
            log.exception("Document handling failed")
            bot.reply_to(msg, "⚠️ مشكلة بقراءة الملف.")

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
            bot.reply_to(msg, "🎙️ جاري تحويل الصوت إلى نص...")
            info = bot.get_file(msg.voice.file_id)
            blob = bot.download_file(info.file_path)
            text = LLM.transcribe(blob)
            if not text:
                bot.reply_to(msg, "⚠️ فشل تحويل الصوت لنص.")
                return
            bot.reply_to(msg, f"📝 سمعتك تكول:\n{text}\n\n⏳ جاري التنفيذ...")
        else:
            text = msg.text.strip()
        if not text:
            bot.reply_to(msg, "⚠️ ما كدرت افهم الرسالة.")
            return

        # Mode dispatch.
        if state == "dl":
            if not text.startswith("http"):
                bot.reply_to(msg, "⚠️ هذا مو رابط. دزلي رابط شغال أو اضغط /chat للإلغاء.")
                return
            bot.reply_to(msg, "⏳ جاري التحميل بوضع تخطي الحظر...")
            try:
                if is_youtube_url(text):
                    path = download_youtube_audio(text)
                    with open(path, "rb") as f:
                        bot.send_audio(CHAT_ID, f, caption="✅ تم تحميل الصوت.")
                    os.remove(path)
                    bot.reply_to(msg, "✅ تم الرفع لقناتك.")
                elif UniversalDownloader:
                    res = UniversalDownloader().download_media(text)
                    if res.get("type") == "direct":
                        with open(res["path"], "rb") as f:
                            bot.send_document(CHAT_ID, f, caption=f"✅ {res.get('title','')}")
                        os.remove(res["path"])
                    elif res.get("type") == "link":
                        bot.send_message(CHAT_ID, f"📦 ملف ضخم:\n{res.get('title','')}\n🔗 {res.get('url','')}")
                    bot.reply_to(msg, "✅ تم الرفع لقناتك.")
                else:
                    bot.reply_to(msg, "⚠️ تحميل الروابط العامة غير مفعّل (downloader غير موجود). اليوتيوب يشتغل عادي.")
            except Exception as exc:
                bot.reply_to(msg, f"❌ فشل التحميل: {exc}")

        elif state == "build":
            sys_prompt = (
                "أنت مهندس برمجيات ومستشار تقني عراقي. للفكرة المرسلة قدّم: "
                "1) تلخيص بجملتين، 2) التقنيات المقترحة وسببها، 3) خطة عمل خطوة بخطوة، "
                "4) طرق الربح. " + _IRAQI_STYLE
            )
            bot.reply_to(msg, LLM.chat(sys_prompt, text, temperature=0.5))

        elif state == "prompt":
            sys_prompt = (
                "أنت مهندس Prompts محترف. حوّل فكرة المستخدم إلى Prompt دقيق يحتوي: "
                "دور النموذج، المهمة بالتفصيل، التنسيق المطلوب، والقيود. اكتب الـ Prompt "
                "بالإنكليزية، وأضف شرح بسيط بالعربي عن طريقة استخدامه."
            )
            bot.reply_to(msg, LLM.chat(sys_prompt, text, temperature=0.4))

        elif state == "fetch":
            if not text.startswith("http"):
                bot.reply_to(msg, "⚠️ أرسل رابط مستودع GitHub.")
                return
            zip_url = text.rstrip("/") + "/archive/refs/heads/main.zip"
            bot.reply_to(msg, f"📦 رابط تحميل ZIP:\n{zip_url}\n(إذا كان الفرع الرئيسي اسمه main)")

        else:  # chat (default)
            _add_mem(uid, "user", text)
            messages = [{"role": "system", "content":
                         "أنت مساعد ذكي ومبرمج عراقي خبير. أجب بدقة وبلهجة عراقية لطيفة مع أمثلة عملية إذا أمكن."}]
            messages.extend(_get_mem(uid))
            reply = LLM.chat_history(messages, temperature=0.7)
            _add_mem(uid, "assistant", reply)
            bot.reply_to(msg, reply)


# ════════════════════════════════════════════════════════════════════════
# 9. BOOTSTRAP
# ════════════════════════════════════════════════════════════════════════

def build_scheduler() -> BackgroundScheduler:
    """Register all cron jobs (staggered to avoid LLM/API bursts)."""
    sched = BackgroundScheduler(timezone="UTC")
    sched.add_job(publish_news, "cron", hour=9, minute=0, id="news")
    sched.add_job(publish_github_tools, "cron", hour=10, minute=0, id="tools")
    sched.add_job(publish_arxiv, "cron", hour=11, minute=0, id="arxiv")
    sched.add_job(publish_deals, "cron", hour=12, minute=0, id="deals")
    sched.add_job(publish_trending_models, "cron", hour=13, minute=0, id="models")
    return sched


def main() -> None:
    global DB, LLM, BOT

    if not TELEGRAM_TOKEN or not GROQ_API_KEY:
        log.critical("النظام متوقف: TELEGRAM_TOKEN أو GROQ_API_KEY مفقود.")
        sys.exit(1)

    DB = Database(DB_PATH)
    LLM = LLMOrchestrator(GROQ_API_KEY)
    BOT = telebot.TeleBot(TELEGRAM_TOKEN)

    register_handlers(BOT)
    setup_menu(BOT)

    scheduler = build_scheduler()
    scheduler.start()
    log.info("Scheduler started with %d jobs", len(scheduler.get_jobs()))

    log.info("🚀 AI OS starting (long polling)...")
    while True:
        try:
            BOT.infinity_polling(timeout=20, long_polling_timeout=10)
        except Exception as exc:
            log.error("Polling crashed: %s — restarting in 5s", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
