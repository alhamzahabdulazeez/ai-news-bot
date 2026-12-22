# === بداية الجزء 1 ===
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import difflib
import hashlib
import html
import json
import logging
import os
import random
import re
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
import telebot
from apscheduler.schedulers.background import BackgroundScheduler
from telebot.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup

import deals

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("personal-ops-bot")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_SAVE_REPO = os.environ.get("GITHUB_SAVE_REPO", "").strip()
BOT_DATA_DIR = os.environ.get("BOT_DATA_DIR", "/app/data").strip() or "/app/data"
DB_PATH = os.path.join(BOT_DATA_DIR, "personal_ops.sqlite3")

HTTP_TIMEOUT = 25
TELEGRAM_MSG_LIMIT = 3900

DEFAULT_OFFICIAL_REPOS = [
    "anthropics/claude-code",
    "modelcontextprotocol/servers",
    "anthropics/skills",
    "n8n-io/n8n",
]

DAILY_AI_FEEDS = [
    "https://openai.com/news/rss.xml",
    "https://deepmind.google/blog/rss.xml",
    "https://blog.google/technology/ai/rss/",
    "https://huggingface.co/blog/feed.xml",
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://www.marktechpost.com/feed/",
    "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
]

CISA_KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
PRODUCTHUNT_FEED = "https://www.producthunt.com/feed"

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0",
]

SYSTEM_PROMPT = (
    "أنت مستشار تقني وتجاري عملي متخصص بالذكاء الاصطناعي وتطوير الأنظمة. "
    "تجاوب باللهجة العراقية المهذبة والواضحة والاحترافية. "
    "تجنّب الحشو والإنشاء؛ أعطِ معلومات عملية وحقائق مباشرة فقط."
)

STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "your", "into",
    "https", "http", "github", "com", "www", "org", "open", "source",
    "tool", "tools", "project", "new", "using", "based", "free", "app",
}
# === نهاية الجزء 1 ===
# === بداية الجزء 2 ===
class Database:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(os.path.dirname(path) or ".").mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()
        log.info("SQLite ready at %s — %s", path, self.stats())

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    k TEXT PRIMARY KEY,
                    v TEXT
                );
                CREATE TABLE IF NOT EXISTS seen_keys (
                    key_hash   TEXT PRIMARY KEY,
                    kind       TEXT,
                    created_at TEXT
                );
                CREATE TABLE IF NOT EXISTS items (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind       TEXT,
                    title      TEXT,
                    url        TEXT,
                    summary    TEXT,
                    meta_json  TEXT,
                    created_at TEXT
                );
                CREATE TABLE IF NOT EXISTS preferences (
                    token TEXT PRIMARY KEY,
                    score INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS watched_pages (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    name       TEXT,
                    url        TEXT UNIQUE,
                    last_hash  TEXT,
                    last_text  TEXT,
                    updated_at TEXT
                );
                CREATE TABLE IF NOT EXISTS vault (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    tag        TEXT,
                    content    TEXT,
                    created_at TEXT
                );
                """
            )
            self._conn.commit()

    @staticmethod
    def _now() -> str:
        return datetime.now(tz=timezone.utc).isoformat()

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()

    def get_setting(self, k: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return row[0] if row else None

    def set_setting(self, k: str, v: str) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (k, v))
            self._conn.commit()

    def is_seen(self, key: str) -> bool:
        h = self._hash(key)
        with self._lock:
            return self._conn.execute("SELECT 1 FROM seen_keys WHERE key_hash=?", (h,)).fetchone() is not None

    def mark_seen(self, key: str, kind: str) -> None:
        h = self._hash(key)
        with self._lock:
            self._conn.execute("INSERT OR IGNORE INTO seen_keys VALUES (?,?,?)", (h, kind, self._now()))
            self._conn.commit()

    def count_seen(self, kind: str) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM seen_keys WHERE kind=?", (kind,)).fetchone()[0]

    def save_item(self, kind: str, title: str, url: str, summary: str, meta: dict) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO items (kind, title, url, summary, meta_json, created_at) VALUES (?,?,?,?,?,?)",
                (kind, title, url, summary, json.dumps(meta, ensure_ascii=False), self._now()),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_item(self, item_id: int) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, kind, title, url, summary, meta_json FROM items WHERE id=?", (item_id,)
            ).fetchone()
        if not row:
            return None
        return {
            "id": row[0], "kind": row[1], "title": row[2],
            "url": row[3], "summary": row[4], "meta": json.loads(row[5] or "{}"),
        }
# === نهاية الجزء 2 ===
# === بداية الجزء 3 ===
    def update_pref(self, tokens: list[str], delta: int) -> None:
        with self._lock:
            for tok in tokens:
                self._conn.execute(
                    "INSERT INTO preferences (token, score) VALUES (?, ?) "
                    "ON CONFLICT(token) DO UPDATE SET score = score + ?",
                    (tok, delta, delta),
                )
            self._conn.commit()

    def get_prefs(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute("SELECT token, score FROM preferences").fetchall()
        return {r[0]: int(r[1]) for r in rows}

    def clear_prefs(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM preferences")
            self._conn.commit()

    def add_page(self, name: str, url: str, h: str, text: str) -> int:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO watched_pages (name, url, last_hash, last_text, updated_at) VALUES (?,?,?,?,?)",
                (name, url, h, text[:25000], self._now()),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT id FROM watched_pages WHERE url=?", (url,)).fetchone()
            return int(row[0])

    def list_pages(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, url, last_hash, last_text FROM watched_pages ORDER BY id"
            ).fetchall()
        return [{"id": r[0], "name": r[1], "url": r[2], "last_hash": r[3], "last_text": r[4]} for r in rows]

    def update_page(self, pid: int, h: str, text: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE watched_pages SET last_hash=?, last_text=?, updated_at=? WHERE id=?",
                (h, text[:25000], self._now(), pid),
            )
            self._conn.commit()

    def del_page(self, pid: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM watched_pages WHERE id=?", (pid,))
            self._conn.commit()
            return cur.rowcount > 0

    def add_vault(self, tag: str, content: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO vault (tag, content, created_at) VALUES (?,?,?)",
                (tag, content, self._now()),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def search_vault(self, query: str, limit: int = 8) -> list[dict]:
        like = f"%{query.strip()}%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, tag, content, created_at FROM vault WHERE content LIKE ? OR tag LIKE ? ORDER BY id DESC LIMIT ?",
                (like, like, limit),
            ).fetchall()
        return [{"id": r[0], "tag": r[1], "content": r[2], "at": r[3][:10]} for r in rows]

    def recent_vault(self, limit: int = 8) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, tag, content, created_at FROM vault ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{"id": r[0], "tag": r[1], "content": r[2], "at": r[3][:10]} for r in rows]

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "items": self._conn.execute("SELECT COUNT(*) FROM items").fetchone()[0],
                "vault": self._conn.execute("SELECT COUNT(*) FROM vault").fetchone()[0],
                "pages": self._conn.execute("SELECT COUNT(*) FROM watched_pages").fetchone()[0],
                "prefs": self._conn.execute("SELECT COUNT(*) FROM preferences").fetchone()[0],
            }
# === نهاية الجزء 3 ===
# === بداية الجزء 4 ===
SKIP_MODEL_KEYWORDS = (
    "whisper", "embed", "tts", "audio", "speech", "guard", "moderation",
    "imagen", "veo", "aqa", "rerank", "transcribe", "dall-e", "lyria",
    "music", "live", "robotics", "computer-use", "deep-research",
    "orpheus", "playai", "safeguard", "ocr", "image", "vision-preview",
    "bison", "gecko", "learnlm",
)

PROVIDERS = [
    {"name": "xai", "type": "openai", "base_url": "https://api.x.ai/v1", "env": "XAI_API_KEY"},
    {"name": "groq", "type": "openai", "base_url": "https://api.groq.com/openai/v1", "env": "GROQ_API_KEY"},
    {"name": "gemini", "type": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta", "env": "GEMINI_API_KEY"},
    {"name": "openrouter", "type": "openai", "base_url": "https://openrouter.ai/api/v1", "env": "OPENROUTER_API_KEY"},
    {"name": "cerebras", "type": "openai", "base_url": "https://api.cerebras.ai/v1", "env": "CEREBRAS_API_KEY"},
    {"name": "mistral", "type": "openai", "base_url": "https://api.mistral.ai/v1", "env": "MISTRAL_API_KEY"},
]


def _rank_model(model_id: str) -> tuple:
    low = model_id.lower()
    is_preview = any(k in low for k in ("preview", "exp", "alpha", "beta", "latest"))
    tier = 0
    if any(k in low for k in ("flash", "llama-3.3", "llama-3.1", "llama-4", "qwen", "gpt-oss", "mistral")):
        tier = -2
    elif any(k in low for k in ("pro", "llama", "gemma", "deepseek")):
        tier = -1
    return (is_preview, tier, len(model_id))


def _discover_openai_models(base_url: str, api_key: str, provider_name: str) -> list[str]:
    models: list[str] = []
    try:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        r = requests.get(f"{base_url.rstrip('/')}/models", headers=headers, timeout=15)
        if not r.ok:
            return []
        for item in r.json().get("data", []):
            mid = str(item.get("id", "")).strip()
            if not mid or any(tok in mid.lower() for tok in SKIP_MODEL_KEYWORDS):
                continue
            if provider_name == "openrouter" and not mid.endswith(":free"):
                continue
            models.append(mid)
    except Exception as exc:
        log.warning("[%s] model discovery error: %s", provider_name, exc)
    return sorted(dict.fromkeys(models), key=_rank_model)[:10]


def _discover_gemini_models(base_url: str, api_key: str) -> list[str]:
    models: list[str] = []
    try:
        url = f"{base_url.rstrip('/')}/models"
        r = requests.get(url, headers={"x-goog-api-key": api_key}, timeout=15)
        if not r.ok:
            r = requests.get(url, params={"key": api_key}, timeout=15)
        if not r.ok:
            return []
        for item in r.json().get("models", []):
            if "generateContent" not in item.get("supportedGenerationMethods", []):
                continue
            mid = str(item.get("name", "")).removeprefix("models/").strip()
            if not mid or any(tok in mid.lower() for tok in SKIP_MODEL_KEYWORDS):
                continue
            models.append(mid)
    except Exception as exc:
        log.warning("[gemini] model discovery error: %s", exc)
    return sorted(dict.fromkeys(models), key=_rank_model)[:10]
# === نهاية الجزء 4 ===
# === بداية الجزء 5 ===
class AutoLLM:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached_model: dict[str, str] = {}
        self._cooldown_until: dict[str, float] = {}
        self.last_provider = "none"
        self.last_model = "none"
        self.last_error = ""

    def configured_providers(self) -> list[dict]:
        return [
            {**p, "api_key": os.environ.get(p["env"], "").strip()}
            for p in PROVIDERS
            if os.environ.get(p["env"], "").strip()
        ]

    @staticmethod
    def check_provider(prov: dict) -> tuple[bool, float]:
        started = time.monotonic()
        try:
            url = f"{prov['base_url'].rstrip('/')}/models"
            if prov["type"] == "gemini":
                response = requests.get(
                    url,
                    headers={"x-goog-api-key": prov["api_key"]},
                    timeout=15,
                )
                if response.status_code in (401, 403):
                    response = requests.get(
                        url,
                        params={"key": prov["api_key"]},
                        timeout=15,
                    )
            else:
                response = requests.get(
                    url,
                    headers={"Authorization": "Bearer " + prov["api_key"]},
                    timeout=15,
                )
            healthy = response.ok
        except Exception:
            healthy = False
        return healthy, (time.monotonic() - started) * 1000

    @staticmethod
    def _call_gemini(base_url: str, api_key: str, model: str, messages: list[dict], max_tokens: int) -> requests.Response:
        url = f"{base_url.rstrip('/')}/models/{model}:generateContent"
        sys_parts, contents = [], []
        for m in messages:
            text = str(m.get("content", "")).strip()
            if not text:
                continue
            if m.get("role") == "system":
                sys_parts.append(text)
            else:
                contents.append({"role": "model" if m.get("role") == "assistant" else "user", "parts": [{"text": text}]})
        payload: dict = {
            "contents": contents or [{"role": "user", "parts": [{"text": "مرحباً"}]}],
            "generationConfig": {"temperature": 0.35, "maxOutputTokens": max_tokens},
        }
        if sys_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n".join(sys_parts)}]}
        resp = requests.post(url, headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, json=payload, timeout=45)
        if resp.status_code in (401, 403):
            resp = requests.post(url, params={"key": api_key}, headers={"Content-Type": "application/json"}, json=payload, timeout=45)
        return resp

    def _try_provider(self, prov: dict, messages: list[dict], max_tokens: int) -> tuple[Optional[str], str]:
        name, ptype, base_url, api_key = prov["name"], prov["type"], prov["base_url"], prov["api_key"]
        with self._lock:
            if time.time() < self._cooldown_until.get(name, 0):
                return None, f"{name}: cooldown"
            cached = self._cached_model.get(name)

        preferred_model = (
            os.environ.get("XAI_MODEL", "grok-3-mini").strip() or "grok-3-mini"
            if name == "xai"
            else ""
        )
        if preferred_model and cached != preferred_model:
            cached = None

        def _invoke(mid: str) -> tuple[Optional[str], int, str]:
            try:
                if ptype == "gemini":
                    r = self._call_gemini(base_url, api_key, mid, messages, max_tokens)
                    if r.ok:
                        cands = r.json().get("candidates") or []
                        parts = cands[0].get("content", {}).get("parts", []) if cands else []
                        txt = "".join(str(p.get("text", "")) for p in parts).strip()
                        return (txt, 200, "") if txt else (None, 500, "empty")
                else:
                    r = requests.post(
                        f"{base_url.rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        json={"model": mid, "messages": messages, "temperature": 0.35, "max_tokens": max_tokens},
                        timeout=45,
                    )
                    if r.ok:
                        txt = r.json()["choices"][0]["message"]["content"].strip()
                        return (txt, 200, "") if txt else (None, 500, "empty")
                return None, r.status_code, r.text[:180]
            except Exception as exc:
                return None, 0, str(exc)[:180]

        if cached:
            txt, st, err = _invoke(cached)
            if txt:
                return txt, ""
            if st == 429:
                with self._lock:
                    self._cooldown_until[name] = time.time() + 60
                return None, f"{name} 429"
            if st in (401, 403):
                return None, f"{name} {st}"
            with self._lock:
                self._cached_model.pop(name, None)

        cands = _discover_gemini_models(base_url, api_key) if ptype == "gemini" else _discover_openai_models(base_url, api_key, name)
        if preferred_model:
            cands = [preferred_model, *(candidate for candidate in cands if candidate != preferred_model)]
        last_err = f"{name}: no models"
        for cand in cands:
            if cand == cached:
                continue
            txt, st, err = _invoke(cand)
            if txt:
                with self._lock:
                    self._cached_model[name] = cand
                log.info("[%s] Auto-selected model: %s", name, cand)
                return txt, ""
            last_err = f"{name}/{cand} ({st}): {err}"
            if st == 429:
                with self._lock:
                    self._cooldown_until[name] = time.time() + 60
                return None, f"{name} 429"
            if st in (401, 403):
                return None, f"{name} {st}"
        return None, last_err

    def complete(self, prompt: str, max_tokens: int = 1600) -> Optional[str]:
        provs = self.configured_providers()
        if not provs:
            self.last_error = "لا يوجد مفتاح AI مضاف في Variables."
            return None
        msgs = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
        errs = []
        for p in provs:
            txt, err = self._try_provider(p, msgs, max_tokens)
            if txt:
                self.last_provider = p["name"]
                self.last_model = self._cached_model.get(p["name"], "unknown")
                self.last_error = ""
                return txt
            errs.append(err)
        self.last_error = " | ".join(errs)
        return None
# === نهاية الجزء 5 ===
# === بداية الجزء 6 ===
def _headers(github: bool = False) -> dict[str, str]:
    h = {"User-Agent": random.choice(USER_AGENTS)}
    if github:
        h["Accept"] = "application/vnd.github+json"
        if GITHUB_TOKEN:
            h["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return h


def _strip_tags(raw: str) -> str:
    txt = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw or "")
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", html.unescape(txt)).strip()


def _parse_feed_xml(xml_bytes: bytes, max_items: int = 8) -> list[dict]:
    out: list[dict] = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return out

    def _local(tag: str) -> str:
        return tag.split("}", 1)[-1].lower()

    entries = [el for el in root.iter() if _local(el.tag) in ("item", "entry")]
    for ent in entries[:max_items]:
        title, link, summary = "", "", ""
        for ch in ent:
            t = _local(ch.tag)
            if t == "title" and not title:
                title = _strip_tags(ch.text or "")
            elif t == "link" and not link:
                href = (ch.attrib.get("href") or "").strip()
                link = href or (ch.text or "").strip()
            elif t in ("description", "summary", "content") and not summary:
                summary = _strip_tags(ch.text or "")[:280]
        if title and link:
            out.append({"title": title, "url": link, "summary": summary})
    return out


def _extract_tokens(text: str) -> list[str]:
    raw = re.findall(r"[a-zA-Z0-9\u0600-\u06FF_-]{3,}", text.lower())
    out = [t for t in raw if t not in STOP_WORDS and not t.isdigit()]
    return list(dict.fromkeys(out))[:12]


def _pref_score(db: Database, text: str) -> int:
    prefs = db.get_prefs()
    if not prefs:
        return 0
    return sum(prefs.get(tok, 0) for tok in _extract_tokens(text))


def fetch_github_trending_daily(limit: int = 10) -> list[dict]:
    repos: list[dict] = []
    try:
        r = requests.get(
            "https://github.com/trending?since=daily",
            headers={**_headers(), "Accept-Language": "en-US,en;q=0.9"},
            timeout=HTTP_TIMEOUT,
        )
        if r.ok:
            articles = re.findall(r'<article[^>]*class="[^"]*Box-row[^"]*"[^>]*>(.*?)</article>', r.text, re.S)
            for art in articles[:limit]:
                m_repo = re.search(r'<h2[^>]*>.*?href="/([^/"]+/[^/"]+)"', art, re.S)
                if not m_repo:
                    continue
                name = m_repo.group(1).strip()
                m_desc = re.search(r'<p[^>]*class="[^"]*col-9[^"]*"[^>]*>(.*?)</p>', art, re.S)
                desc = _strip_tags(m_desc.group(1)) if m_desc else "مشروع رائج اليوم على GitHub"
                m_lang = re.search(r'itemprop="programmingLanguage"[^>]*>(.*?)<', art, re.S)
                lang = _strip_tags(m_lang.group(1)) if m_lang else ""
                m_today = re.search(r'([\d,]+)\s+stars\s+today', art, re.I)
                stars_today = m_today.group(1) if m_today else ""
                repos.append({
                    "kind": "trending",
                    "title": name,
                    "url": f"https://github.com/{name}",
                    "desc": desc[:180],
                    "lang": lang,
                    "stars_today": stars_today,
                })
    except Exception as exc:
        log.warning("GitHub Trending HTML parse failed: %s", exc)

    if not repos:
        try:
            since = (datetime.now(tz=timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
            r = requests.get(
                "https://api.github.com/search/repositories",
                headers=_headers(github=True),
                params={"q": f"created:>{since}", "sort": "stars", "order": "desc", "per_page": limit},
                timeout=HTTP_TIMEOUT,
            )
            if r.ok:
                for repo in r.json().get("items", [])[:limit]:
                    repos.append({
                        "kind": "trending",
                        "title": repo.get("full_name", ""),
                        "url": repo.get("html_url", ""),
                        "desc": (repo.get("description") or "مشروع صاعد")[:180],
                        "lang": repo.get("language") or "",
                        "stars_today": str(repo.get("stargazers_count", 0)),
                    })
        except Exception as exc:
            log.warning("GitHub Trending API fallback failed: %s", exc)
    return repos[:limit]
# === نهاية الجزء 6 ===
# === بداية الجزء 7 ===
def fetch_daily_ai_raw(db: Database, limit: int = 12) -> list[dict]:
    items: list[dict] = []
    seen_now: set[str] = set()
    for url in DAILY_AI_FEEDS:
        try:
            r = requests.get(url, headers=_headers(), timeout=18)
            if not r.ok:
                continue
            for ent in _parse_feed_xml(r.content, max_items=4):
                link = ent["url"]
                if link in seen_now or db.is_seen(link):
                    continue
                if _pref_score(db, f"{ent['title']} {ent['summary']}") <= -2:
                    continue
                seen_now.add(link)
                items.append(ent)
        except Exception as exc:
            log.warning("Daily AI feed skipped (%s): %s", url, exc)
    return items[:limit]


def fetch_daily_launches(db: Database, limit: int = 5) -> list[dict]:
    out: list[dict] = []
    try:
        r = requests.get(PRODUCTHUNT_FEED, headers=_headers(), timeout=HTTP_TIMEOUT)
        if r.ok:
            for ent in _parse_feed_xml(r.content, max_items=15):
                if db.is_seen(ent["url"]):
                    continue
                if _pref_score(db, f"{ent['title']} {ent['summary']}") <= -2:
                    continue
                out.append({
                    "kind": "launch",
                    "title": ent["title"],
                    "url": ent["url"],
                    "desc": ent["summary"][:180] or "إطلاق جديد على Product Hunt",
                })
                if len(out) >= limit:
                    return out
    except Exception as exc:
        log.warning("Product Hunt feed failed: %s", exc)

    if len(out) < limit:
        try:
            ids = requests.get("https://hacker-news.firebaseio.com/v0/showstories.json", timeout=15).json()[:18]
            for sid in ids:
                if len(out) >= limit:
                    break
                it = requests.get(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=10).json() or {}
                url = it.get("url") or f"https://news.ycombinator.com/item?id={sid}"
                title = (it.get("title") or "").strip()
                score = int(it.get("score") or 0)
                if score < 25 or not title or db.is_seen(url):
                    continue
                out.append({
                    "kind": "launch",
                    "title": title,
                    "url": url,
                    "desc": f"Show HN — {score} نقطة و {it.get('descendants', 0)} تعليق",
                })
        except Exception as exc:
            log.warning("ShowHN launches fallback failed: %s", exc)
    return out[:limit]


def fetch_freebies(db: Database, limit: int = 3) -> list[dict]:
    since = (datetime.now(tz=timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    results: list[dict] = []
    try:
        r = requests.get(
            "https://api.github.com/search/repositories",
            headers=_headers(github=True),
            params={
                "q": f'("open-source alternative" OR "open source alternative" OR "self-hosted alternative") (license:mit OR license:apache-2.0) stars:>120 pushed:>{since}',
                "sort": "stars",
                "order": "desc",
                "per_page": 18,
            },
            timeout=HTTP_TIMEOUT,
        )
        if r.ok:
            for repo in r.json().get("items", []):
                url = repo.get("html_url", "")
                if not url or db.is_seen(url):
                    continue
                name = repo.get("full_name", "")
                lic = (repo.get("license") or {}).get("spdx_id") or "MIT/Apache"
                desc = (repo.get("description") or "بديل مجاني ومفتوح المصدر")[:210]
                if _pref_score(db, f"{name} {desc}") <= -2:
                    continue
                summary = f"⭐ {repo.get('stargazers_count', 0)} | الرخصة: {lic}\n{desc}"
                results.append({"kind": "freebie", "title": name, "url": url, "summary": summary, "meta": {"repo": name, "license": lic}})
                if len(results) >= limit:
                    break
    except Exception as exc:
        log.warning("Freebies fetch failed: %s", exc)
    return results


def fetch_cisa_vulns(db: Database, limit: int = 5) -> list[dict]:
    vulns: list[dict] = []
    try:
        r = requests.get(CISA_KEV_URL, headers=_headers(), timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        all_v = r.json().get("vulnerabilities", [])
        all_v.sort(key=lambda x: x.get("dateAdded", ""), reverse=True)
        for v in all_v[:25]:
            cve = (v.get("cveID") or "").strip()
            if not cve or db.is_seen(f"cve:{cve}"):
                continue
            vulns.append({
                "cve": cve,
                "vendor": v.get("vendorProject", ""),
                "product": v.get("product", ""),
                "name": v.get("vulnerabilityName", ""),
                "action": v.get("requiredAction", ""),
                "date": v.get("dateAdded", ""),
                "desc": (v.get("shortDescription") or "")[:240],
            })
            if len(vulns) >= limit:
                break
    except Exception as exc:
        log.warning("CISA KEV fetch failed: %s", exc)
    return vulns
# === نهاية الجزء 7 ===
# === بداية الجزء 8 ===
def fetch_bounties(db: Database, limit: int = 3) -> list[dict]:
    since = (datetime.now(tz=timezone.utc) - timedelta(days=21)).strftime("%Y-%m-%d")
    results: list[dict] = []
    try:
        r = requests.get(
            "https://api.github.com/search/issues",
            headers=_headers(github=True),
            params={
                "q": f'is:issue is:open (label:bounty OR label:"💎 Bounty" OR "algora.io/bounties") created:>{since}',
                "sort": "created",
                "order": "desc",
                "per_page": 20,
            },
            timeout=HTTP_TIMEOUT,
        )
        if not r.ok:
            return []
        for iss in r.json().get("items", []):
            url = iss.get("html_url", "")
            if not url or db.is_seen(url):
                continue
            title = (iss.get("title") or "").strip()
            body = (iss.get("body") or "")[:260]
            labels = ", ".join(lb.get("name", "") for lb in iss.get("labels", []))
            money = re.findall(r"\$\s?\d[\d,]*(?:\.\d+)?", f"{title} {labels} {body}")
            reward = money[0] if money else "مكافأة مالية مفتوحة"
            parsed_url = urlparse(url)
            repo_name = (
                "/".join(parsed_url.path.strip("/").split("/")[:2])
                if parsed_url.scheme in {"http", "https"} and parsed_url.hostname == "github.com"
                else ""
            )
            summary = f"المكافأة: {reward} | المستودع: {repo_name} | الوسوم: {labels or 'bounty'}"
            if _pref_score(db, f"{title} {summary}") <= -2:
                continue
            results.append({"kind": "bounty", "title": title, "url": url, "summary": summary, "meta": {"repo": repo_name, "reward": reward}})
            if len(results) >= limit:
                break
    except Exception as exc:
        log.warning("Bounties error: %s", exc)
    return results


def fetch_profit_projects(db: Database, limit: int = 3) -> list[dict]:
    since = (datetime.now(tz=timezone.utc) - timedelta(days=21)).strftime("%Y-%m-%d")
    results: list[dict] = []
    try:
        r = requests.get(
            "https://api.github.com/search/repositories",
            headers=_headers(github=True),
            params={
                "q": f"(saas OR dashboard OR ecommerce OR booking OR erp OR crm OR automation) (license:mit OR license:apache-2.0) stars:>60 pushed:>{since}",
                "sort": "stars",
                "order": "desc",
                "per_page": 18,
            },
            timeout=HTTP_TIMEOUT,
        )
        if r.ok:
            for repo in r.json().get("items", []):
                url = repo.get("html_url", "")
                if not url or db.is_seen(url):
                    continue
                name = repo.get("full_name", "")
                lic = (repo.get("license") or {}).get("spdx_id") or "MIT/Apache"
                desc = (repo.get("description") or "مشروع مفتوح المصدر")[:200]
                if _pref_score(db, f"{name} {desc}") <= -2:
                    continue
                summary = f"⭐ {repo.get('stargazers_count', 0)} | الرخصة: {lic} | اللغة: {repo.get('language') or 'متعدد'}\n{desc}"
                results.append({"kind": "profit", "title": name, "url": url, "summary": summary, "meta": {"license": lic, "repo": name}})
                if len(results) >= limit:
                    break
    except Exception as exc:
        log.warning("Profit GH error: %s", exc)
    return results


def fetch_skills_and_releases(db: Database, limit: int = 4) -> list[dict]:
    results: list[dict] = []
    extra = [x.strip() for x in os.environ.get("WATCH_REPOS", "").split(",") if "/" in x]
    for repo in DEFAULT_OFFICIAL_REPOS + extra:
        try:
            r = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", headers=_headers(github=True), timeout=15)
            if not r.ok:
                continue
            rel = r.json()
            tag = rel.get("tag_name") or rel.get("name") or ""
            url = rel.get("html_url") or f"https://github.com/{repo}/releases"
            key = f"rel:{repo}:{tag}"
            if not tag or db.is_seen(key):
                continue
            notes = re.sub(r"\s+", " ", (rel.get("body") or "")).strip()[:220]
            results.append({
                "kind": "release",
                "title": f"تحديث رسمي: {repo} ({tag})",
                "url": url,
                "summary": notes or "إصدار جديد جاهز للتحديث.",
                "meta": {"repo": repo, "tag": tag, "seen_key": key},
            })
            if len(results) >= 2:
                break
        except Exception as exc:
            log.warning("Release check error (%s): %s", repo, exc)

    since = (datetime.now(tz=timezone.utc) - timedelta(days=21)).strftime("%Y-%m-%d")
    try:
        r = requests.get(
            "https://api.github.com/search/repositories",
            headers=_headers(github=True),
            params={
                "q": f'("SKILL.md" OR "mcp-server" OR "claude-code" OR "agent-skills" OR "antigravity") stars:>40 pushed:>{since}',
                "sort": "stars",
                "order": "desc",
                "per_page": 18,
            },
            timeout=HTTP_TIMEOUT,
        )
        if r.ok:
            for repo in r.json().get("items", []):
                if len(results) >= limit:
                    break
                url = repo.get("html_url", "")
                if not url or db.is_seen(url):
                    continue
                name = repo.get("full_name", "")
                desc = (repo.get("description") or "أداة أو مهارة للوكلاء")[:200]
                if _pref_score(db, f"{name} {desc}") <= -2:
                    continue
                results.append({"kind": "skill", "title": name, "url": url, "summary": f"⭐ {repo.get('stargazers_count', 0)} | {desc}", "meta": {"repo": name}})
    except Exception as exc:
        log.warning("Skills GH error: %s", exc)
    return results


def scan_new_free_apis(db: Database) -> list[dict]:
    found: list[tuple[str, str]] = []
    for mid in _discover_openai_models("https://openrouter.ai/api/v1", os.environ.get("OPENROUTER_API_KEY", "").strip(), "openrouter"):
        found.append(("OpenRouter", mid))
    gkey = os.environ.get("GROQ_API_KEY", "").strip()
    if gkey:
        for mid in _discover_openai_models("https://api.groq.com/openai/v1", gkey, "groq"):
            found.append(("Groq", mid))
    gem_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gem_key:
        for mid in _discover_gemini_models("https://generativelanguage.googleapis.com/v1beta", gem_key):
            found.append(("Gemini", mid))

    is_first = db.count_seen("free_api") == 0
    new_items: list[dict] = []
    for prov, mid in found:
        key = f"free:{prov}:{mid}"
        if db.is_seen(key):
            continue
        db.mark_seen(key, "free_api")
        new_items.append({"provider": prov, "model": mid})
    return new_items[:5] if is_first else new_items[:8]
# === نهاية الجزء 8 ===
# === بداية الجزء 9 ===
def get_owner_id(db: Database) -> Optional[int]:
    env_id = os.environ.get("OWNER_ID", "").strip()
    if env_id.isdigit():
        return int(env_id)
    saved = db.get_setting("owner_id")
    return int(saved) if saved and saved.isdigit() else None


def _target_chat(db: Database, trigger: Optional[int]) -> Optional[str | int]:
    return CHAT_ID if CHAT_ID else (trigger or get_owner_id(db))


def _card_keyboard(item_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=3)
    kb.add(
        InlineKeyboardButton("💰 كيف أربح؟", callback_data=f"a:p:{item_id}"),
        InlineKeyboardButton("⚡ برومبت", callback_data=f"a:r:{item_id}"),
        InlineKeyboardButton("🔍 فحص", callback_data=f"a:c:{item_id}"),
    )
    kb.add(
        InlineKeyboardButton("📥 حفظ", callback_data=f"a:g:{item_id}"),
        InlineKeyboardButton("👍 المزيد", callback_data=f"a:u:{item_id}"),
        InlineKeyboardButton("👎 تجاهل", callback_data=f"a:d:{item_id}"),
    )
    return kb


def _numbered_keyboard(item_ids: list[int]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=5)
    btns = [InlineKeyboardButton(str(i + 1), callback_data=f"o:{iid}") for i, iid in enumerate(item_ids)]
    for start in range(0, len(btns), 5):
        kb.row(*btns[start:start + 5])
    return kb


def send_long(bot: telebot.TeleBot, chat_id: str | int, text: str, markup=None) -> None:
    text = deals.format_bidi_arabic(text.strip()) if text else ""
    if not text:
        return
    chunks = []
    while len(text) > TELEGRAM_MSG_LIMIT:
        idx = text.rfind("\n", 0, TELEGRAM_MSG_LIMIT)
        idx = idx if idx > 400 else TELEGRAM_MSG_LIMIT
        chunks.append(text[:idx].strip())
        text = text[idx:].strip()
    if text:
        chunks.append(text)
    for i, ch in enumerate(chunks):
        bot.send_message(chat_id, ch, disable_web_page_preview=True, reply_markup=markup if i == len(chunks) - 1 else None)
        time.sleep(0.35)


def publish_cards(bot: telebot.TeleBot, db: Database, cards: list[dict], badge: str, trigger: Optional[int] = None) -> None:
    target = _target_chat(db, trigger)
    if not target:
        return
    if not cards:
        if trigger:
            bot.send_message(trigger, "ماكو عناصر جديدة حالياً (أو تم تخطيها حسب الفلتر المتعلّم).")
        return
    sent = 0
    for c in cards:
        iid = db.save_item(c["kind"], c["title"], c["url"], c["summary"], c.get("meta", {}))
        seen_key = c.get("meta", {}).get("seen_key") or c["url"]
        db.mark_seen(seen_key, c["kind"])
        msg_text = deals.format_bidi_arabic(
            f"{badge}\n\n📌 {c['title']}\n{c['summary']}\n🔗 {c['url']}"
        )
        try:
            bot.send_message(target, msg_text, disable_web_page_preview=True, reply_markup=_card_keyboard(iid))
            sent += 1
            time.sleep(0.5)
        except Exception as exc:
            log.error("Send card failed: %s", exc)
    if trigger:
        bot.send_message(trigger, f"✅ تم نشر {sent} بطاقة تفاعلية جديدة.")


def job_trending(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger: Optional[int] = None) -> None:
    target = _target_chat(db, trigger)
    if not target:
        return
    repos = fetch_github_trending_daily(10)
    if not repos:
        if trigger:
            bot.send_message(trigger, "⚠️ تعذّر جلب قائمة GitHub Trending حالياً.")
        return

    item_ids: list[int] = []
    for r in repos:
        summary = f"⭐ +{r['stars_today']} اليوم | {r['lang'] or 'متعدد'}\n{r['desc']}"
        iid = db.save_item("trending", r["title"], r["url"], summary, {"repo": r["title"]})
        item_ids.append(iid)

    raw_list = "\n".join(
        f"{i+1}. {r['title']} ({r['lang'] or 'N/A'}, +{r['stars_today']} stars today): {r['desc']}"
        for i, r in enumerate(repos)
    )
    ar_summary = llm.complete(
        "اكتب شرحاً عملياً من سطر واحد قصير باللهجة العراقية لكل مستودع من هذه المستودعات الـ 10 "
        "مرقّمة بنفس الترتيب من 1 إلى 10 بدون مقدمات. لكل مستودع اكتب اسم المستودع بالإنجليزية في سطر وحده، "
        "ثم الشرح بالعربية في السطر التالي. لا تضع الاسم والشرح في السطر نفسه:\n\n" + raw_list,
        max_tokens=1100,
    )

    today_str = datetime.now(tz=timezone(timedelta(hours=3))).strftime("%Y-%m-%d")
    if ar_summary:
        links_block = "\n".join(f"{i+1}) {r['url']}" for i, r in enumerate(repos))
        body = f"🔥 أفضل 10 مستودعات GitHub اليوم ({today_str})\n\n{ar_summary}\n\n🔗 الروابط:\n{links_block}"
    else:
        lines = [
            f"{i+1}. {r['title']}\n   ⭐ +{r['stars_today'] or '?'} | {r['lang'] or 'متعدد'}\n"
            f"   {r['desc']}\n   {r['url']}"
            for i, r in enumerate(repos)
        ]
        body = f"🔥 أفضل 10 مستودعات GitHub اليوم ({today_str})\n\n" + "\n\n".join(lines)

    body += "\n\n👇 اضغط رقم أي مشروع لفتح أزرار (الربح / البرومبت / الفحص / الحفظ):"
    send_long(bot, target, body, markup=_numbered_keyboard(item_ids))
    if trigger:
        bot.send_message(trigger, "✅ تم نشر أفضل 10 مستودعات GitHub لهذا اليوم.")
# === نهاية الجزء 9 ===
# === بداية الجزء 10 ===
def job_daily_ai(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger: Optional[int] = None) -> None:
    target = _target_chat(db, trigger)
    if not target:
        return
    items = fetch_daily_ai_raw(db, limit=12)
    if not items:
        if trigger:
            bot.send_message(trigger, "ماكو أخبار ذكاء اصطناعي جديدة منذ آخر نشرة.")
        return

    raw = "\n\n".join(f"- {i['title']}\n  {i['summary']}\n  الرابط: {i['url']}" for i in items)
    prompt = (
        "أنت محرر نشرة ذكاء اصطناعي يومية لمبرمج ومطوّر أنظمة. فلتر هذه الأخبار بصرامة: "
        "استبعد تماماً أخبار التمويل والاستثمارات والتصريحات الإعلامية الفارغة.\n"
        "اختَر أهم الأخبار العملية فقط ورتّبها باللهجة العراقية الواضحة في 3 أقسام بالضبط (احذف أي قسم فارغ):\n"
        "🧠 النماذج الجديدة:\n"
        "🤖 وكلاء ومهارات AI Agents:\n"
        "🛠️ أدوات وتقنيات عملية:\n\n"
        "لكل خبر: اكتب العنوان بالإنجليزية في سطر مستقل، ثم شرحاً عملياً بالعربية، ثم الرابط الأصلي وحده في سطر مستقل. "
        "لا تضع العنوان والشرح في السطر نفسه.\n\n" + raw
    )
    digest = llm.complete(prompt, max_tokens=1600)
    if not digest:
        if trigger:
            bot.send_message(trigger, f"⚠️ تعذّر تلخيص النشرة اليومية: {llm.last_error[:220]}")
        return

    today_str = datetime.now(tz=timezone(timedelta(hours=3))).strftime("%Y-%m-%d")
    send_long(bot, target, f"📰 النشرة اليومية للذكاء الاصطناعي ({today_str})\n\n{digest}")
    for i in items:
        db.mark_seen(i["url"], "daily_ai")
    if trigger:
        bot.send_message(trigger, f"✅ تم نشر النشرة اليومية (من أصل {len(items)} خبراً مُفلتراً).")


def job_launches(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger: Optional[int] = None) -> None:
    target = _target_chat(db, trigger)
    if not target:
        return
    items = fetch_daily_launches(db, limit=5)
    if not items:
        if trigger:
            bot.send_message(trigger, "ماكو إطلاقات جديدة منذ آخر فحص.")
        return

    item_ids: list[int] = []
    for it in items:
        iid = db.save_item("launch", it["title"], it["url"], it["desc"], {})
        db.mark_seen(it["url"], "launch")
        item_ids.append(iid)

    raw = "\n".join(f"{i+1}. {it['title']}\n   {it['desc']}" for i, it in enumerate(items))
    ar = llm.complete(
        "لخّص هذه الإطلاقات الـ 5 الجديدة باللهجة العراقية، مرقّمة من 1 إلى 5. لكل منتج اكتب الاسم بالإنجليزية "
        "في سطر مستقل، ثم شرحاً عملياً بالعربية في السطر التالي. لا تضع الاسم والشرح في السطر نفسه:\n\n" + raw,
        max_tokens=800,
    )
    links = "\n".join(f"{i+1}) {it['url']}" for i, it in enumerate(items))
    if ar:
        body = f"🚀 أبرز إطلاقات الأدوات والمنتجات اليوم\n\n{ar}\n\n🔗 الروابط:\n{links}"
    else:
        body = "🚀 أبرز إطلاقات الأدوات والمنتجات اليوم\n\n" + "\n\n".join(
            f"{i+1}. {it['title']}\n   {it['desc']}\n   {it['url']}" for i, it in enumerate(items)
        )
    body += "\n\n👇 اضغط رقم أي أداة لتحليل ربحيتها أو استخراج برومبت بناء نسخة مشابهة:"
    send_long(bot, target, body, markup=_numbered_keyboard(item_ids))
    if trigger:
        bot.send_message(trigger, f"✅ تم نشر {len(items)} إطلاقات جديدة.")


def job_freebies(bot: telebot.TeleBot, db: Database, trigger: Optional[int] = None) -> None:
    publish_cards(bot, db, fetch_freebies(db, 3), "🎁 بديل مجاني ومفتوح المصدر للمطورين", trigger)


def job_sec(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger: Optional[int] = None) -> None:
    target = _target_chat(db, trigger)
    if not target:
        return
    vulns = fetch_cisa_vulns(db, limit=5)
    if not vulns:
        if trigger:
            bot.send_message(trigger, "ماكو ثغرات حرجة جديدة في CISA KEV منذ آخر نشرة.")
        return

    raw = "\n\n".join(
        f"- {v['cve']} ({v['vendor']} / {v['product']}) [{v['date']}]\n  {v['name']}\n  {v['desc']}\n  الإجراء: {v['action']}"
        for v in vulns
    )
    ar = llm.complete(
        "لخّص هذه الثغرات الأمنية الحرجة المستغلّة فعلياً (CISA KEV) باللهجة العراقية الواضحة. "
        "لكل ثغرة اكتب رقم CVE وحده في سطر مستقل، ثم اكتب الشرح بالعربية في الأسطر التالية، متضمناً "
        "البرنامج المتأثر والخطورة والإجراء المطلوب فوراً. لا تضع رقم CVE والشرح في السطر نفسه.\n\n" + raw,
        max_tokens=1100,
    )
    body = f"🛡️ موجز الثغرات الأمنية الحرجة (CISA KEV)\n\n{ar or raw}"
    send_long(bot, target, body)
    for v in vulns:
        db.mark_seen(f"cve:{v['cve']}", "sec")
    if trigger:
        bot.send_message(trigger, f"✅ تم نشر {len(vulns)} تنبيهات أمنية حرجة.")


def job_bounties(bot, db, trigger=None):
    publish_cards(bot, db, fetch_bounties(db, 3), "💎 مكافأة برمجية مدفوعة (Bounty)", trigger)


def job_profit(bot, db, trigger=None):
    publish_cards(bot, db, fetch_profit_projects(db, 3), "💰 مشروع مفتوح قابل للربح", trigger)


def job_skills(bot, db, trigger=None):
    publish_cards(bot, db, fetch_skills_and_releases(db, 4), "⚡ مهارة / أداة / تحديث رسمي", trigger)


def job_free_apis(bot, db, trigger=None):
    new_models = scan_new_free_apis(db)
    target = _target_chat(db, trigger)
    if not target:
        return
    if not new_models:
        if trigger:
            bot.send_message(trigger, "ماكو موديلات مجانية جديدة ظهرت منذ آخر فحص.")
        return
    lines = "\n".join(f"• [{m['provider']}] {m['model']}" for m in new_models)
    send_long(bot, target, f"🆓 موديلات API مجانية جديدة مكتشفة الآن:\n\n{lines}")
    if trigger:
        bot.send_message(trigger, f"✅ تم نشر {len(new_models)} موديلات مجانية جديدة.")
# === نهاية الجزء 10 ===
# === بداية الجزء 11 ===
def _fetch_github_audit_data(url: str) -> str:
    m = re.search(r"github\.com/([^/]+)/([^/?#]+)", url)
    if not m:
        return ""
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    parts = []
    try:
        r = requests.get(f"https://api.github.com/repos/{owner}/{repo}", headers=_headers(github=True), timeout=15)
        if r.ok:
            d = r.json()
            lic = (d.get("license") or {}).get("spdx_id") or "غير محددة"
            parts.append(
                f"المستودع: {d.get('full_name')} | النجوم: {d.get('stargazers_count')} | "
                f"الرخصة: {lic} | آخر تحديث: {(d.get('pushed_at') or '')[:10]} | اللغة: {d.get('language')}"
            )
    except Exception:
        pass
    for path in ("readme", "contents/SKILL.md", "contents/package.json", "contents/requirements.txt"):
        try:
            r = requests.get(f"https://api.github.com/repos/{owner}/{repo}/{path}", headers=_headers(github=True), timeout=12)
            if r.ok and r.json().get("content"):
                raw = base64.b64decode(r.json()["content"]).decode("utf-8", errors="ignore")
                parts.append(f"--- {path} ---\n{raw[:1800]}")
        except Exception:
            continue
    return "\n\n".join(parts)[:5500]


def _save_to_github_repo(item: dict) -> tuple[bool, str]:
    if not GITHUB_TOKEN or not GITHUB_SAVE_REPO:
        return False, "✅ حُفظ في الخزنة المحلية (للمزامنة مع GitHub أضف GITHUB_TOKEN و GITHUB_SAVE_REPO في Railway)."
    api_url = f"https://api.github.com/repos/{GITHUB_SAVE_REPO}/contents/SAVED_OPPORTUNITIES.md"
    headers = _headers(github=True)
    sha, existing = None, "# الفرص والأدوات المحفوظة\n\n"
    try:
        r = requests.get(api_url, headers=headers, timeout=15)
        if r.ok:
            sha = r.json().get("sha")
            existing = base64.b64decode(r.json()["content"]).decode("utf-8", errors="ignore")
    except Exception:
        pass
    first_line = (item["summary"] or "").splitlines()[0] if item["summary"] else ""
    entry = f"- **{item['title']}** ({item['kind']}) — {datetime.now(tz=timezone.utc).strftime('%Y-%m-%d')}\n  - {item['url']}\n  - {first_line}\n\n"
    payload = {
        "message": f"Save opportunity: {item['title'][:50]}",
        "content": base64.b64encode((existing + entry).encode("utf-8")).decode("ascii"),
    }
    if sha:
        payload["sha"] = sha
    try:
        put = requests.put(api_url, headers=headers, json=payload, timeout=20)
        if put.ok:
            return True, f"✅ تم الحفظ في مستودعك ({GITHUB_SAVE_REPO}) وفي الخزنة المحلية."
        return False, f"⚠️ حُفظ محلياً فقط (خطأ GitHub: {put.status_code})."
    except Exception as exc:
        return False, f"⚠️ حُفظ محلياً فقط ({exc})."


def run_button_action(bot: telebot.TeleBot, db: Database, llm: AutoLLM, action: str, item_id: int, owner_chat: int) -> None:
    item = db.get_item(item_id)
    if not item:
        bot.send_message(owner_chat, "⚠️ هذا العنصر غير موجود في قاعدة البيانات.")
        return

    if action == "g":
        db.add_vault(f"#{item['kind']}", f"{item['title']}\n{item['url']}\n{item['summary']}")
        _, status_msg = _save_to_github_repo(item)
        bot.send_message(owner_chat, status_msg)
        return

    if action == "p":
        prompt = (
            f"حلّل هذا المشروع/الفرصة من زاوية تحقيق الربح العملي باللهجة العراقية:\n"
            f"العنوان: {item['title']}\nالرابط: {item['url']}\nالتفاصيل: {item['summary']}\n\n"
            "أعطني باختصار:\n1) 3 طرق عملية للربح منه (أداة ويب، بيع نظام جاهز، أو خدمة اشتراك).\n"
            "2) هل يعمل على استضافة مشتركة عادية أم يحتاج VPS؟\n3) هل يستحق استثمار وقتك أم لا (تقييم من 10)؟"
        )
        ans = llm.complete(prompt)
        out = f"💰 تحليل الربحية — {item['title']}\n\n{ans}" if ans else f"⚠️ تعذّر التحليل: {llm.last_error[:200]}"
        send_long(bot, owner_chat, out)
        return

    if action == "r":
        prompt = (
            f"حوّل هذه الفكرة/الأداة إلى برومبت هندسي صارم وجاهز للنسخ واللصق في Antigravity أو Claude Code "
            f"لبناء نسخة محسّنة ومعرّبة منها بأقل تكلفة استضافة:\n"
            f"العنوان: {item['title']}\nالرابط: {item['url']}\nالتفاصيل: {item['summary']}\n\n"
            "اكتب البرومبت مباشرة بشكل منظم (الهدف، المعمارية، المتطلبات الأساسية، معايير الجودة)."
        )
        ans = llm.complete(prompt)
        out = f"⚡ برومبت جاهز لـ Antigravity / Claude Code\n\n{ans}" if ans else f"⚠️ تعذّر التوليد: {llm.last_error[:200]}"
        send_long(bot, owner_chat, out)
        return

    if action == "c":
        gh_data = _fetch_github_audit_data(item["url"])
        prompt = (
            f"افحص هذا المشروع أمنياً وقانونياً وتقنياً بناءً على البيانات الفعلية التالية:\n"
            f"العنوان: {item['title']}\nالرابط: {item['url']}\n"
            f"البيانات المستخرجة:\n{gh_data or item['summary']}\n\n"
            "أجب بـ 4 نقاط محددة:\n1) الرخصة التجارية: هل يجوز تعديله والربح منه قانونياً؟\n"
            "2) الأمان: هل فيه أوامر خطرة أو مشبوهة (خصوصاً في SKILL.md أو السكربتات)؟\n"
            "3) حالة المشروع: حي ومحدّث أم مهجور؟\n4) طريقة التشغيل أو أمر التثبيت إن وُجد."
        )
        ans = llm.complete(prompt)
        out = f"🔍 تقرير الفحص — {item['title']}\n\n{ans}" if ans else f"⚠️ تعذّر الفحص: {llm.last_error[:200]}"
        send_long(bot, owner_chat, out)


def _fetch_clean_page(url: str) -> tuple[Optional[str], Optional[str]]:
    try:
        r = requests.get(url, headers=_headers(), timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        raw = re.sub(r"(?is)<(script|style|noscript).*?>.*?</\1>", " ", r.text)
        raw = re.sub(r"(?s)<[^>]+>", "\n", raw)
        raw = html.unescape(raw)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw.splitlines()]
        clean = "\n".join(ln for ln in lines if len(ln) > 2)
        h = hashlib.sha256(clean.encode("utf-8")).hexdigest()
        return h, clean
    except Exception as exc:
        log.warning("Watch page fetch error (%s): %s", url, exc)
        return None, None


def check_watched_pages(bot: telebot.TeleBot, db: Database) -> None:
    owner = get_owner_id(db)
    if not owner:
        return
    for page in db.list_pages():
        new_h, new_text = _fetch_clean_page(page["url"])
        if not new_h or not new_text or new_h == page["last_hash"]:
            continue
        old_lines = (page["last_text"] or "").splitlines()
        new_lines = new_text.splitlines()
        added = [
            ln[2:].strip()
            for ln in difflib.ndiff(old_lines, new_lines)
            if ln.startswith("+ ") and len(ln.strip()) > 5
        ]
        db.update_page(page["id"], new_h, new_text)
        if added:
            snippet = "\n".join(f"• {ln[:160]}" for ln in added[:10])
            send_long(
                bot, owner,
                f"🔔 تغيّر جديد في الصفحة المراقَبة: {page['name']}\n🔗 {page['url']}\n\nأبرز التغييرات:\n{snippet}",
            )


def _auto_tag(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("skill.md", "mcp", "claude", "antigravity")):
        return "#مهارة"
    if any(k in low for k in ("bounty", "algora", "$", "ربح", "مشروع", "فكرة")):
        return "#فكرة_ربح"
    if any(
        urlparse(candidate.rstrip(".,);")).hostname in {"github.com", "www.github.com"}
        for candidate in re.findall(r"https?://\S+", low)
    ):
        return "#أداة"
    if "http://" in low or "https://" in low:
        return "#رابط"
    return "#ملاحظة"
# === نهاية الجزء 11 ===
# === بداية الجزء 12 ===
def register_handlers(bot: telebot.TeleBot, db: Database, llm: AutoLLM) -> None:
    def _allowed(msg) -> bool:
        owner = get_owner_id(db)
        return owner is not None and msg.from_user and msg.from_user.id == owner

    @bot.message_handler(commands=["start", "help"])
    def cmd_start(msg):
        uid = msg.from_user.id
        owner = get_owner_id(db)
        if owner is None:
            db.set_setting("owner_id", str(uid))
            owner = uid
            bot.reply_to(msg, f"🔒 تم قفل البوت لحسابك الشخصي فقط (ID: {uid}).")
        elif uid != owner:
            return
        bot.reply_to(
            msg,
            "🚀 محرك الفرص والمعلومات الشخصي جاهز!\n\n"
            "📡 الرادارات والنشرات:\n"
            "• /trending — أفضل 10 مستودعات GitHub اليوم\n"
            "• /daily_ai — النشرة اليومية للذكاء الاصطناعي\n"
            "• /launches — أبرز إطلاقات الأدوات اليوم\n"
            "• /freebies — بدائل مجانية ومفتوحة للمطورين\n"
            "• /skills — مهارات MCP وSKILL.md والتحديثات الرسمية\n"
            "• /profit — مشاريع مفتوحة للربح (MIT/Apache)\n"
            "• /bounties — مكافآت برمجية مدفوعة\n"
            "• /free_apis — الموديلات المجانية الجديدة\n"
            "• /sec — الثغرات الأمنية الحرجة (CISA KEV)\n\n"
            "🛠️ أدواتك اليومية (صفر AI):\n"
            "• /watch_page <الرابط> [الاسم] — مراقبة تغيّرات صفحة\n"
            "• /pages — الصفحات المراقَبة | /unwatch <رقم>\n"
            "• /find <كلمة> — البحث في خزنتك | /vault\n"
            "• /prefs — الفلتر المتعلّم | /status — حالة البوت\n\n"
            "💡 حوّل (Forward) أي رسالة أو رابط هنا لحفظه وتصنيفه تلقائياً.",
        )

    @bot.message_handler(commands=["status"])
    def cmd_status(msg):
        if not _allowed(msg):
            return
        s = db.stats()
        provs = ", ".join(p["name"] for p in llm.configured_providers()) or "لا يوجد"
        txt = (
            "📊 حالة البوت الشخصي:\n"
            f"• المالك المقفل: {get_owner_id(db)}\n"
            f"• القناة (CHAT_ID): {CHAT_ID or 'الخاص فقط'}\n"
            f"• مزودو الذكاء: {provs}\n"
            f"• آخر موديل ناجح: {llm.last_provider} / {llm.last_model}\n"
            f"• الإحصائيات: بطاقات ({s['items']}) | الخزنة ({s['vault']}) | صفحات مراقَبة ({s['pages']}) | كلمات الفلتر ({s['prefs']})"
        )
        if llm.last_error:
            txt += f"\n• آخر خطأ: {llm.last_error[:220]}"
        bot.reply_to(msg, txt)

    @bot.message_handler(commands=["providers"])
    def cmd_providers(msg):
        if not _allowed(msg):
            return
        providers = llm.configured_providers()
        if not providers:
            bot.reply_to(msg, "لا توجد مفاتيح لمزودي الذكاء الاصطناعي.")
            return
        bot.reply_to(msg, "⏳ أفحص صحة المزودين وزمن الاستجابة...")

        def _send_health():
            with ThreadPoolExecutor(max_workers=len(providers)) as executor:
                results = list(executor.map(llm.check_provider, providers))
            lines = [
                f"• {provider['name']}: {'✅ متاح' if healthy else '❌ غير متاح'} — {latency:.0f} ms"
                for provider, (healthy, latency) in zip(providers, results)
            ]
            bot.send_message(msg.chat.id, "🩺 صحة مزودي الذكاء الاصطناعي:\n" + "\n".join(lines))

        threading.Thread(target=_send_health, daemon=True).start()

    @bot.message_handler(commands=["trending"])
    def cmd_trending(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "🔥 جاري جلب أفضل 10 مستودعات GitHub اليوم...")
        threading.Thread(target=job_trending, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["daily_ai"])
    def cmd_daily_ai(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "📰 جاري تجهيز النشرة اليومية للذكاء الاصطناعي...")
        threading.Thread(target=job_daily_ai, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["launches"])
    def cmd_launches(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "🚀 جاري جلب أبرز إطلاقات الأدوات اليوم...")
        threading.Thread(target=job_launches, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["freebies"])
    def cmd_freebies(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "🎁 جاري البحث عن بدائل مجانية ومفتوحة المصدر...")
        threading.Thread(target=job_freebies, args=(bot, db, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["sec"])
    def cmd_sec(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "🛡️ جاري فحص أحدث الثغرات الأمنية الحرجة...")
        threading.Thread(target=job_sec, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["bounties"])
    def cmd_bounties(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "💎 جاري البحث عن مكافآت برمجية مدفوعة...")
        threading.Thread(target=job_bounties, args=(bot, db, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["profit"])
    def cmd_profit(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "💰 جاري البحث عن مشاريع تجارية قابلة للربح...")
        threading.Thread(target=job_profit, args=(bot, db, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["skills"])
    def cmd_skills(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "⚡ جاري فحص المهارات والتحديثات الرسمية...")
        threading.Thread(target=job_skills, args=(bot, db, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["free_apis"])
    def cmd_free_apis(msg):
        if not _allowed(msg):
            return
        bot.reply_to(msg, "🆓 جاري فحص قوائم الموديلات المجانية الحية...")
        threading.Thread(target=job_free_apis, args=(bot, db, msg.chat.id), daemon=True).start()
# === نهاية الجزء 12 ===
# === بداية الجزء 13 ===
    @bot.message_handler(commands=["watch_page"])
    def cmd_watch_page(msg):
        if not _allowed(msg):
            return
        parts = msg.text.split(maxsplit=2)
        if len(parts) < 2 or not parts[1].startswith(("http://", "https://")):
            bot.reply_to(msg, "الاستخدام:\n/watch_page https://example.com اسم الصفحة")
            return
        url = parts[1].strip()
        name = parts[2].strip() if len(parts) > 2 else url[:40]
        h, text = _fetch_clean_page(url)
        if not h:
            bot.reply_to(msg, "❌ ما كدرت أفتح الصفحة، تأكد من الرابط.")
            return
        pid = db.add_page(name, url, h, text)
        bot.reply_to(msg, f"👁️ تمت إضافة الصفحة للمراقبة (رقم {pid}): {name}\nسيصلك تنبيه فوري عند أي تغيير.")

    @bot.message_handler(commands=["pages"])
    def cmd_pages(msg):
        if not _allowed(msg):
            return
        pages = db.list_pages()
        if not pages:
            bot.reply_to(msg, "لا توجد صفحات مراقَبة حالياً.")
            return
        lines = "\n".join(f"{p['id']}. {p['name']}\n   {p['url']}" for p in pages)
        send_long(bot, msg.chat.id, f"👁️ الصفحات المراقَبة:\n\n{lines}\n\nللحذف أرسل: /unwatch الرقم")

    @bot.message_handler(commands=["unwatch"])
    def cmd_unwatch(msg):
        if not _allowed(msg):
            return
        parts = msg.text.split()
        if len(parts) < 2 or not parts[1].isdigit():
            bot.reply_to(msg, "أرسل رقم الصفحة، مثال: /unwatch 1")
            return
        ok = db.del_page(int(parts[1]))
        bot.reply_to(msg, "✅ تم إيقاف مراقبة الصفحة." if ok else "⚠️ الرقم غير موجود.")

    @bot.message_handler(commands=["find"])
    def cmd_find(msg):
        if not _allowed(msg):
            return
        q = msg.text.partition(" ")[2].strip()
        if not q:
            bot.reply_to(msg, "اكتب كلمة البحث، مثال: /find استضافة")
            return
        rows = db.search_vault(q)
        if not rows:
            bot.reply_to(msg, f"ما لقيت شي يطابق: {q}")
            return
        out = "\n\n".join(f"[{r['id']}] {r['tag']} ({r['at']})\n{r['content'][:350]}" for r in rows)
        send_long(bot, msg.chat.id, f"🔎 نتائج البحث عن ({q}):\n\n{out}")

    @bot.message_handler(commands=["vault"])
    def cmd_vault(msg):
        if not _allowed(msg):
            return
        rows = db.recent_vault(8)
        if not rows:
            bot.reply_to(msg, "خزنتك فارغة حالياً. حوّل أي رسالة أو رابط هنا ليُحفظ تلقائياً.")
            return
        out = "\n\n".join(f"[{r['id']}] {r['tag']} ({r['at']})\n{r['content'][:250]}" for r in rows)
        send_long(bot, msg.chat.id, f"🗂️ آخر المحفوظات في خزنتك:\n\n{out}")

    @bot.message_handler(commands=["prefs"])
    def cmd_prefs(msg):
        if not _allowed(msg):
            return
        if "reset" in msg.text.lower():
            db.clear_prefs()
            bot.reply_to(msg, "🧹 تم تصفير تفضيلات الفلتر المتعلّم.")
            return
        prefs = db.get_prefs()
        if not prefs:
            bot.reply_to(msg, "الفلتر المتعلّم فارغ حالياً. اضغط 👍 أو 👎 تحت البطاقات لتدريبه.")
            return
        likes = [k for k, v in sorted(prefs.items(), key=lambda x: -x[1]) if v > 0][:10]
        dislikes = [k for k, v in sorted(prefs.items(), key=lambda x: x[1]) if v < 0][:10]
        bot.reply_to(
            msg,
            f"🧠 الفلتر المتعلّم:\n• تفضّل: {', '.join(likes) or 'لا يوجد'}\n"
            f"• تتجاهل: {', '.join(dislikes) or 'لا يوجد'}\n\nلتصفير الفلتر أرسل: /prefs reset",
        )

    @bot.callback_query_handler(func=lambda c: c.data and (c.data.startswith("a:") or c.data.startswith("o:")))
    def handle_cb(call):
        owner = get_owner_id(db)
        if owner is None or call.from_user.id != owner:
            bot.answer_callback_query(call.id, "هذا البوت خاص بمالكه فقط.", show_alert=True)
            return

        if call.data.startswith("o:"):
            try:
                item_id = int(call.data.split(":")[1])
            except Exception:
                bot.answer_callback_query(call.id, "بيانات غير صالحة.")
                return
            item = db.get_item(item_id)
            if not item:
                bot.answer_callback_query(call.id, "العنصر غير موجود.")
                return
            bot.answer_callback_query(call.id, "تم فتح خيارات المشروع في الخاص 👇")
            bot.send_message(
                owner,
                f"📌 {item['title']}\n{item['summary']}\n🔗 {item['url']}\n\nاختر الإجراء:",
                disable_web_page_preview=True,
                reply_markup=_card_keyboard(item_id),
            )
            return

        try:
            _, act, raw_id = call.data.split(":")
            item_id = int(raw_id)
        except Exception:
            bot.answer_callback_query(call.id, "بيانات غير صالحة.")
            return

        if act in ("u", "d"):
            item = db.get_item(item_id)
            if item:
                tokens = _extract_tokens(f"{item['title']} {item['summary']}")
                db.update_pref(tokens, 1 if act == "u" else -1)
            bot.answer_callback_query(call.id, "👍 سأركز على هذا النوع أكثر!" if act == "u" else "👎 سيتم تجاهل هذا النوع مستقبلاً.")
            return

        bot.answer_callback_query(call.id, "⏳ جاري التنفيذ، النتيجة ستصلك على الخاص...")
        threading.Thread(target=run_button_action, args=(bot, db, llm, act, item_id, owner), daemon=True).start()

    @bot.message_handler(func=lambda m: bool(m.text or m.caption) and not (m.text or "").startswith("/"))
    def handle_capture(msg):
        if not _allowed(msg):
            return
        content = (msg.text or msg.caption or "").strip()
        tag = _auto_tag(content)
        vid = db.add_vault(tag, content)
        m_gh = re.search(r"https?://github\.com/[^\s]+", content)
        if m_gh:
            url = m_gh.group(0).rstrip(".,)")
            iid = db.save_item("manual", url.removeprefix("https://github.com/"), url, content[:250], {})
            bot.reply_to(msg, f"📥 حُفظ في الخزنة برقم #{vid} ({tag}). اختر إجراءً فورياً للرابط:", reply_markup=_card_keyboard(iid))
        else:
            bot.reply_to(msg, f"📥 حُفظ في خزنتك برقم #{vid} تحت وسم {tag}.")


def main() -> None:
    if not TELEGRAM_TOKEN:
        log.critical("TELEGRAM_TOKEN is missing!")
        sys.exit(1)

    db = Database(DB_PATH)
    llm = AutoLLM()
    bot = telebot.TeleBot(TELEGRAM_TOKEN, threaded=True)

    try:
        bot.remove_webhook()
        bot.set_my_commands([
            BotCommand("start", "تفعيل البوت وعرض الأوامر"),
            BotCommand("trending", "أفضل 10 مستودعات GitHub اليوم"),
            BotCommand("daily_ai", "النشرة اليومية للذكاء الاصطناعي"),
            BotCommand("launches", "إطلاقات الأدوات الجديدة اليوم"),
            BotCommand("freebies", "بدائل مجانية للمطورين"),
            BotCommand("skills", "مهارات MCP وتحديثات رسمية"),
            BotCommand("profit", "مشاريع مفتوحة للربح"),
            BotCommand("bounties", "مكافآت برمجية مدفوعة"),
            BotCommand("free_apis", "الموديلات المجانية الجديدة"),
            BotCommand("sec", "الثغرات الأمنية الحرجة"),
            BotCommand("watch_page", "مراقبة تغيّرات صفحة ويب"),
            BotCommand("pages", "الصفحات المراقَبة"),
            BotCommand("find", "بحث في خزنتك الشخصية"),
            BotCommand("vault", "آخر محفوظات خزنتك"),
            BotCommand("prefs", "الفلتر المتعلّم"),
            BotCommand("status", "حالة البوت"),
            BotCommand("providers", "صحة مزودي الذكاء وزمن الاستجابة"),
            BotCommand("deals", "عروض الذكاء الاصطناعي المجانية حسب الدولة"),
        ])
    except Exception as exc:
        log.warning("Setup warning: %s", exc)

    register_handlers(bot, db, llm)

    deals.ensure_deals_schema(db)

    def _is_owner(msg) -> bool:
        owner = get_owner_id(db)
        return owner is not None and msg.from_user and msg.from_user.id == owner

    deals.register_deals_handlers(bot, db, _is_owner, send_long)

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(job_trending, "cron", hour=6, minute=0, args=[bot, db, llm, None], id="trending")
    scheduler.add_job(job_skills, "cron", hour=10, minute=0, args=[bot, db, None], id="skills")
    scheduler.add_job(job_free_apis, "cron", hour=10, minute=10, args=[bot, db, None], id="free_apis")
    scheduler.add_job(job_launches, "cron", hour=14, minute=0, args=[bot, db, llm, None], id="launches")
    scheduler.add_job(job_profit, "cron", day_of_week="mon,wed,sat", hour=14, minute=15, args=[bot, db, None], id="profit")
    scheduler.add_job(job_freebies, "cron", day_of_week="sun,tue,thu", hour=14, minute=15, args=[bot, db, None], id="freebies")
    scheduler.add_job(job_daily_ai, "cron", hour=17, minute=0, args=[bot, db, llm, None], id="daily_ai")
    scheduler.add_job(job_bounties, "cron", hour=17, minute=15, args=[bot, db, None], id="bounties")
    scheduler.add_job(job_sec, "cron", day_of_week="fri", hour=7, minute=0, args=[bot, db, llm, None], id="sec")
    scheduler.add_job(check_watched_pages, "interval", minutes=30, args=[bot, db], id="pages")
    scheduler.add_job(
        deals.job_deals,
        "interval",
        hours=6,
        args=[bot, db, llm, _target_chat, _card_keyboard, _pref_score],
        id="deals_scan",
        replace_existing=True,
    )
    scheduler.add_job(
        deals.job_morning_digest,
        "cron",
        hour=5,
        minute=30,
        args=[bot, db, get_owner_id],
        id="morning_digest",
        replace_existing=True,
    )
    scheduler.start()

    log.info("Personal Ops Bot running | CHAT_ID=%s | Owner=%s", CHAT_ID or "DM", get_owner_id(db))
    bot.infinity_polling(timeout=30, long_polling_timeout=30, skip_pending=True)


if __name__ == "__main__":
    main()
