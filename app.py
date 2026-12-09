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
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import feedparser
import requests
import telebot
from apscheduler.schedulers.background import BackgroundScheduler
from telebot.types import BotCommand

try:
    import PyPDF2
except ImportError:
    PyPDF2 = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("ai-news-bot")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
BOT_DATA_DIR = os.environ.get("BOT_DATA_DIR", "/app/data").strip() or "/app/data"
DB_PATH = os.path.join(BOT_DATA_DIR, "ai_os.sqlite3")

HTTP_TIMEOUT = 25
TELEGRAM_MSG_LIMIT = 3900

RSS_FEEDS = [
    "https://openai.com/news/rss.xml",
    "https://deepmind.google/blog/rss.xml",
    "https://blog.google/technology/ai/rss/",
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://www.marktechpost.com/feed/",
    "https://huggingface.co/blog/feed.xml",
    "https://bair.berkeley.edu/blog/feed.xml",
    "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
]

BREAKING_GH_QUERIES = [
    "autonomous ai coding agent",
    "ai agent framework",
    "llm agent",
]

ARXIV_API = "https://export.arxiv.org/api/query"
HF_MODELS_API = "https://huggingface.co/api/models"

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0",
]

USER_MEMORY: dict[int, list[dict]] = {}

SYSTEM_PROMPT_IRAQI = (
    "أنت مساعد تقني ذكي ومتخصص بالذكاء الاصطناعي والبرمجة. "
    "تجاوب باللهجة العراقية المهذبة والواضحة والاحترافية. "
    "تكون إجاباتك مختصرة ومفيدة ومرتبة بدون حشو."
)
class Database:
    def __init__(self, path: str) -> None:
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

    def news_is_new(self, key: str) -> bool:
        h = self.hash_text(key)
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM published_news_hashes WHERE hash = ?", (h,)
            ).fetchone() is None

    def news_mark(self, key: str, url: str, title: str) -> None:
        h = self.hash_text(key)
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO published_news_hashes VALUES (?,?,?,?)",
                (h, url, title, self._now()),
            )
            self._conn.commit()

    def repo_is_new(self, repo_id: int) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM notified_github_tools WHERE repo_id = ?", (repo_id,)
            ).fetchone() is None

    def repo_mark(self, repo_id: int, full_name: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO notified_github_tools VALUES (?,?,?)",
                (repo_id, full_name, self._now()),
            )
            self._conn.commit()

    def arxiv_is_new(self, arxiv_id: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM notified_arxiv WHERE arxiv_id = ?", (arxiv_id,)
            ).fetchone() is None

    def arxiv_mark(self, arxiv_id: str, title: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO notified_arxiv VALUES (?,?,?)",
                (arxiv_id, title, self._now()),
            )
            self._conn.commit()

    def model_is_new(self, model_id: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM notified_models WHERE model_id = ?", (model_id,)
            ).fetchone() is None

    def model_mark(self, model_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO notified_models VALUES (?,?)",
                (model_id, self._now()),
            )
            self._conn.commit()

    def stats(self) -> dict[str, int]:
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
# --- نهاية الجزء 2 ---

# --- نهاية الجزء 1 ---

SKIP_MODEL_KEYWORDS = (
    "whisper", "embed", "tts", "audio", "speech", "guard", "moderation",
    "imagen", "veo", "aqa", "rerank", "transcribe", "dall-e", "lyria",
    "music", "live", "robotics", "computer-use", "deep-research",
    "orpheus", "playai", "safeguard", "ocr", "image", "vision-preview",
    "bison", "gecko", "learnlm",
)

PROVIDERS = [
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
    url = f"{base_url.rstrip('/')}/models"
    models: list[str] = []
    try:
        r = requests.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=15)
        if not r.ok:
            log.warning("[%s] /models %s: %s", provider_name, r.status_code, r.text[:200])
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
    return sorted(dict.fromkeys(models), key=_rank_model)[:8]


def _discover_gemini_models(base_url: str, api_key: str) -> list[str]:
    url = f"{base_url.rstrip('/')}/models"
    models: list[str] = []
    try:
        r = requests.get(url, headers={"x-goog-api-key": api_key}, timeout=15)
        if not r.ok:
            r = requests.get(url, params={"key": api_key}, timeout=15)
        if not r.ok:
            log.warning("[gemini] /models %s: %s", r.status_code, r.text[:200])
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
    return sorted(dict.fromkeys(models), key=_rank_model)[:8]


def _call_openai(base_url: str, api_key: str, model: str, messages: list[dict], max_tokens: int) -> requests.Response:
    return requests.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"model": model, "messages": messages, "temperature": 0.4, "max_tokens": max_tokens},
        timeout=45,
    )


def _call_gemini(base_url: str, api_key: str, model: str, messages: list[dict], max_tokens: int) -> requests.Response:
    url = f"{base_url.rstrip('/')}/models/{model}:generateContent"
    sys_parts, contents = [], []
    for msg in messages:
        role = msg.get("role", "user")
        text = str(msg.get("content", "")).strip()
        if not text:
            continue
        if role == "system":
            sys_parts.append(text)
        else:
            contents.append({"role": "model" if role == "assistant" else "user", "parts": [{"text": text}]})
    if not contents:
        contents = [{"role": "user", "parts": [{"text": "مرحباً"}]}]
    payload: dict = {"contents": contents, "generationConfig": {"temperature": 0.4, "maxOutputTokens": max_tokens}}
    if sys_parts:
        payload["systemInstruction"] = {"parts": [{"text": "\n".join(sys_parts)}]}
    resp = requests.post(url, headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, json=payload, timeout=45)
    if resp.status_code in (401, 403):
        resp = requests.post(url, params={"key": api_key}, headers={"Content-Type": "application/json"}, json=payload, timeout=45)
    return resp


def _extract_gemini_text(data: dict) -> str:
    cands = data.get("candidates") or []
    if not cands:
        return ""
    parts = cands[0].get("content", {}).get("parts", [])
    return "".join(str(p.get("text", "")) for p in parts).strip()
# --- نهاية الجزء 3 ---
class AutoLLM:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached_model: dict[str, str] = {}
        self._cooldown_until: dict[str, float] = {}
        self.last_provider: str = "none"
        self.last_model: str = "none"
        self.last_error: str = ""

    def configured_providers(self) -> list[dict]:
        return [
            {**p, "api_key": os.environ.get(p["env"], "").strip()}
            for p in PROVIDERS
            if os.environ.get(p["env"], "").strip()
        ]

    def _try_provider(self, prov: dict, messages: list[dict], max_tokens: int) -> tuple[Optional[str], str]:
        name, ptype, base_url, api_key = prov["name"], prov["type"], prov["base_url"], prov["api_key"]
        with self._lock:
            if time.time() < self._cooldown_until.get(name, 0):
                return None, f"{name}: cooldown"
            cached = self._cached_model.get(name)

        def _invoke(model_id: str) -> tuple[Optional[str], int, str]:
            try:
                if ptype == "gemini":
                    resp = _call_gemini(base_url, api_key, model_id, messages, max_tokens)
                    if resp.ok:
                        text = _extract_gemini_text(resp.json())
                        return (text, 200, "") if text else (None, 500, "empty response")
                else:
                    resp = _call_openai(base_url, api_key, model_id, messages, max_tokens)
                    if resp.ok:
                        text = resp.json()["choices"][0]["message"]["content"].strip()
                        return (text, 200, "") if text else (None, 500, "empty response")
                return None, resp.status_code, resp.text[:220]
            except Exception as exc:
                return None, 0, str(exc)[:220]

        if cached:
            text, status, err = _invoke(cached)
            if text:
                return text, ""
            log.warning("[%s] cached '%s' failed (%s): %s", name, cached, status, err)
            if status == 429:
                with self._lock:
                    self._cooldown_until[name] = time.time() + 60
                return None, f"{name} 429 rate-limit"
            if status in (401, 403):
                return None, f"{name} {status} auth error"
            with self._lock:
                self._cached_model.pop(name, None)

        candidates = (
            _discover_gemini_models(base_url, api_key)
            if ptype == "gemini"
            else _discover_openai_models(base_url, api_key, name)
        )
        if not candidates:
            return None, f"{name}: no models discovered"

        last_err = f"{name}: all candidates failed"
        for cand in candidates:
            if cand == cached:
                continue
            text, status, err = _invoke(cand)
            if text:
                with self._lock:
                    self._cached_model[name] = cand
                log.info("[%s] Auto-selected model: %s", name, cand)
                return text, ""
            last_err = f"{name}/{cand} ({status}): {err}"
            log.warning("Candidate failed: %s", last_err)
            if status == 429:
                with self._lock:
                    self._cooldown_until[name] = time.time() + 60
                return None, f"{name} 429 rate-limit"
            if status in (401, 403):
                return None, f"{name} {status} invalid key"
        return None, last_err

    def complete(self, messages: list[dict], max_tokens: int = 1600) -> Optional[str]:
        providers = self.configured_providers()
        if not providers:
            self.last_error = "لا يوجد أي مفتاح ذكاء اصطناعي مضاف في Variables."
            log.error(self.last_error)
            return None
        errors = []
        for prov in providers:
            text, err = self._try_provider(prov, messages, max_tokens)
            if text:
                self.last_provider = prov["name"]
                self.last_model = self._cached_model.get(prov["name"], "unknown")
                self.last_error = ""
                return text
            errors.append(err)
        self.last_error = " | ".join(errors)
        log.error("All LLM providers failed: %s", self.last_error)
        return None

    def transcribe_audio(self, audio_bytes: bytes) -> Optional[str]:
        groq_key = os.environ.get("GROQ_API_KEY", "").strip()
        if not groq_key:
            return None
        for model in ("whisper-large-v3-turbo", "whisper-large-v3"):
            try:
                r = requests.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {groq_key}"},
                    files={"file": ("voice.ogg", audio_bytes, "audio/ogg")},
                    data={"model": model, "response_format": "text", "language": "ar"},
                    timeout=60,
                )
                if r.ok and r.text.strip():
                    return r.text.strip()
            except Exception as exc:
                log.warning("Whisper (%s) failed: %s", model, exc)
        return None
# --- نهاية الجزء 4 ---
def _headers(github: bool = False) -> dict[str, str]:
    h = {"User-Agent": random.choice(USER_AGENTS)}
    if github:
        h["Accept"] = "application/vnd.github+json"
        if GITHUB_TOKEN:
            h["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return h


def fetch_rss_news(db: Database, limit: int = 6) -> list[dict]:
    items, seen_urls = [], set()
    for feed_url in RSS_FEEDS:
        try:
            r = requests.get(feed_url, headers=_headers(), timeout=HTTP_TIMEOUT)
            if not r.ok:
                continue
            for entry in feedparser.parse(r.content).entries[:6]:
                link = (entry.get("link") or "").strip()
                title = (entry.get("title") or "").strip()
                summary = re.sub(r"<[^>]+>", " ", entry.get("summary", "") or "")
                summary = re.sub(r"\s+", " ", summary).strip()[:300]
                if not link or not title or link in seen_urls or not db.news_is_new(link):
                    continue
                seen_urls.add(link)
                items.append({"title": title, "url": link, "summary": summary})
        except Exception as exc:
            log.warning("Skipping RSS %s: %s", feed_url, exc)
    return items[:limit]


def fetch_github_tools(db: Database, limit: int = 5) -> list[dict]:
    since = (datetime.now(tz=timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
    tools: list[dict] = []
    try:
        r = requests.get(
            "https://api.github.com/search/repositories",
            headers=_headers(github=True),
            params={"q": f"(ai OR llm OR agent OR rag) created:>{since} stars:>20", "sort": "stars", "order": "desc", "per_page": 20},
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        for repo in r.json().get("items", []):
            rid = int(repo["id"])
            if not db.repo_is_new(rid):
                continue
            tools.append({
                "id": rid,
                "name": repo.get("full_name", ""),
                "url": repo.get("html_url", ""),
                "stars": repo.get("stargazers_count", 0),
                "desc": (repo.get("description") or "No description")[:250],
            })
            if len(tools) >= limit:
                break
    except Exception as exc:
        log.warning("GitHub tools fetch failed: %s", exc)
    return tools


def fetch_breaking_agents(db: Database, limit: int = 5) -> list[dict]:
    since = (datetime.now(tz=timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    results, seen = [], set()
    for q in BREAKING_GH_QUERIES:
        try:
            r = requests.get(
                "https://api.github.com/search/repositories",
                headers=_headers(github=True),
                params={"q": f"{q} pushed:>{since}", "sort": "stars", "order": "desc", "per_page": 8},
                timeout=HTTP_TIMEOUT,
            )
            if not r.ok:
                continue
            for repo in r.json().get("items", []):
                url = repo.get("html_url", "")
                if not url or url in seen or not db.news_is_new(url):
                    continue
                seen.add(url)
                results.append({
                    "title": repo.get("full_name", ""),
                    "url": url,
                    "summary": f"Stars: {repo.get('stargazers_count', 0)} | {(repo.get('description') or '')[:220]}",
                })
                if len(results) >= limit:
                    return results
        except Exception as exc:
            log.warning("Breaking agents fetch failed (%s): %s", q, exc)
    return results


def fetch_arxiv_papers(db: Database, limit: int = 5) -> list[dict]:
    papers: list[dict] = []
    try:
        r = requests.get(
            ARXIV_API,
            params={"search_query": "cat:cs.AI OR cat:cs.CL OR cat:cs.LG", "sortBy": "submittedDate", "sortOrder": "descending", "max_results": 15},
            headers=_headers(),
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        root = ET.fromstring(r.text)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("a:entry", ns):
            aid = (entry.findtext("a:id", "", ns) or "").strip()
            title = re.sub(r"\s+", " ", (entry.findtext("a:title", "", ns) or "")).strip()
            summary = re.sub(r"\s+", " ", (entry.findtext("a:summary", "", ns) or "")).strip()[:300]
            if not aid or not title or not db.arxiv_is_new(aid):
                continue
            papers.append({"id": aid, "title": title, "url": aid, "summary": summary})
            if len(papers) >= limit:
                break
    except Exception as exc:
        log.warning("ArXiv fetch failed: %s", exc)
    return papers


def fetch_hf_models(db: Database, limit: int = 5) -> list[dict]:
    models: list[dict] = []
    try:
        r = requests.get(
            HF_MODELS_API,
            params={"sort": "likes7d", "direction": "-1", "limit": 20},
            headers=_headers(),
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        for m in r.json():
            mid = str(m.get("id", "")).strip()
            if not mid or not db.model_is_new(mid):
                continue
            models.append({
                "id": mid,
                "url": f"https://huggingface.co/{mid}",
                "likes": m.get("likes", 0),
                "downloads": m.get("downloads", 0),
                "pipeline": m.get("pipeline_tag") or "general",
            })
            if len(models) >= limit:
                break
    except Exception as exc:
        log.warning("HuggingFace fetch failed: %s", exc)
    return models
# --- نهاية الجزء 5 ---
def send_long_message(bot: telebot.TeleBot, target_chat: str | int, text: str) -> None:
    text = text.strip()
    if not text:
        return
    chunks = []
    while len(text) > TELEGRAM_MSG_LIMIT:
        split_at = text.rfind("\n", 0, TELEGRAM_MSG_LIMIT)
        if split_at < 500:
            split_at = TELEGRAM_MSG_LIMIT
        chunks.append(text[:split_at].strip())
        text = text[split_at:].strip()
    if text:
        chunks.append(text)
    for chunk in chunks:
        bot.send_message(target_chat, chunk, disable_web_page_preview=True)
        time.sleep(0.4)


def _publish_digest(
    bot: telebot.TeleBot,
    llm: AutoLLM,
    trigger_chat: Optional[int],
    header: str,
    prompt: str,
    count: int,
    done_label: str,
    mark_fn,
) -> None:
    target = CHAT_ID if CHAT_ID else trigger_chat
    if not target:
        return
    summary = llm.complete([
        {"role": "system", "content": SYSTEM_PROMPT_IRAQI},
        {"role": "user", "content": prompt},
    ])
    if not summary:
        if trigger_chat:
            bot.send_message(trigger_chat, f"⚠️ تعذّر التلخيص حالياً.\nالسبب: {llm.last_error[:300]}")
        return
    try:
        send_long_message(bot, target, f"{header}\n\n{summary}")
        mark_fn()
        if trigger_chat:
            bot.send_message(trigger_chat, f"✅ تم نشر {count} {done_label} في القناة بنجاح.")
    except Exception as exc:
        log.error("Publish failed: %s", exc)
        if trigger_chat:
            bot.send_message(trigger_chat, f"❌ فشل النشر في القناة ({target}): {exc}")


def publish_news(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger_chat: Optional[int] = None) -> None:
    items = fetch_rss_news(db, limit=6)
    if not items:
        if trigger_chat:
            bot.send_message(trigger_chat, "ماكو أخبار جديدة حالياً (كل الأخبار الحديثة منشورة مسبقاً).")
        return
    raw = "\n\n".join(f"- العنوان: {i['title']}\n  الملخص: {i['summary']}\n  الرابط: {i['url']}" for i in items)
    prompt = "لخّص هذه الأخبار التقنية بنشرة مرتبة باللهجة العراقية لقناة ذكاء اصطناعي: عنوان جذاب + سطرين شرح + الرابط الأصلي.\n\n" + raw
    _publish_digest(
        bot, llm, trigger_chat, "📰 نشرة أخبار الذكاء الاصطناعي", prompt, len(items), "أخبار جديدة",
        lambda: [db.news_mark(i["url"], i["url"], i["title"]) for i in items],
    )


def publish_tools(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger_chat: Optional[int] = None) -> None:
    tools = fetch_github_tools(db, limit=5)
    if not tools:
        if trigger_chat:
            bot.send_message(trigger_chat, "ماكو أدوات GitHub جديدة حالياً.")
        return
    raw = "\n\n".join(f"- الأداة: {t['name']} (⭐ {t['stars']})\n  الوصف: {t['desc']}\n  الرابط: {t['url']}" for t in tools)
    prompt = "قدّم هذه الأدوات من GitHub باللهجة العراقية: اسم الأداة، النجوم، بشنو تفيد بسطرين، والرابط الأصلي.\n\n" + raw
    _publish_digest(
        bot, llm, trigger_chat, "🛠️ أدوات ومشاريع GitHub جديدة", prompt, len(tools), "أدوات جديدة",
        lambda: [db.repo_mark(t["id"], t["name"]) for t in tools],
    )


def publish_breaking(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger_chat: Optional[int] = None) -> None:
    items = fetch_breaking_agents(db, limit=5)
    if not items:
        if trigger_chat:
            bot.send_message(trigger_chat, "ماكو تحديثات جديدة لوكلاء الذكاء الاصطناعي حالياً.")
        return
    raw = "\n\n".join(f"- {i['title']}\n  {i['summary']}\n  الرابط: {i['url']}" for i in items)
    prompt = "اكتب نشرة عاجلة ومختصرة باللهجة العراقية عن أحدث تطورات AI Agents مع الرابط الأصلي لكل مشروع.\n\n" + raw
    _publish_digest(
        bot, llm, trigger_chat, "🚨 أحدث تطورات AI Agents", prompt, len(items), "تحديثات",
        lambda: [db.news_mark(i["url"], i["url"], i["title"]) for i in items],
    )


def publish_papers(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger_chat: Optional[int] = None) -> None:
    papers = fetch_arxiv_papers(db, limit=5)
    if not papers:
        if trigger_chat:
            bot.send_message(trigger_chat, "ماكو أوراق بحثية جديدة حالياً.")
        return
    raw = "\n\n".join(f"- {p['title']}\n  {p['summary']}\n  الرابط: {p['url']}" for p in papers)
    prompt = "لخّص هذه الأوراق البحثية من ArXiv باللهجة العراقية: الفكرة الأساسية وأهميتها بسطرين مع الرابط.\n\n" + raw
    _publish_digest(
        bot, llm, trigger_chat, "📚 أحدث أوراق أبحاث الذكاء الاصطناعي (ArXiv)", prompt, len(papers), "أوراق بحثية",
        lambda: [db.arxiv_mark(p["id"], p["title"]) for p in papers],
    )


def publish_models(bot: telebot.TeleBot, db: Database, llm: AutoLLM, trigger_chat: Optional[int] = None) -> None:
    models = fetch_hf_models(db, limit=5)
    if not models:
        if trigger_chat:
            bot.send_message(trigger_chat, "ماكو نماذج HuggingFace جديدة حالياً.")
        return
    raw = "\n\n".join(f"- {m['id']} ({m['pipeline']} | 👍 {m['likes']} | ⬇️ {m['downloads']})\n  الرابط: {m['url']}" for m in models)
    prompt = "قدّم هذه النماذج الرائجة على HuggingFace باللهجة العراقية بشكل مرتب ومختصر مع الرابط لكل نموذج.\n\n" + raw
    _publish_digest(
        bot, llm, trigger_chat, "🤗 أحدث نماذج HuggingFace الرائجة", prompt, len(models), "نماذج",
        lambda: [db.model_mark(m["id"]) for m in models],
    )
# --- نهاية الجزء 6 ---
def register_handlers(bot: telebot.TeleBot, db: Database, llm: AutoLLM) -> None:
    @bot.message_handler(commands=["start", "help"])
    def cmd_start(msg):
        bot.reply_to(
            msg,
            "🚀 أهلاً بك! البوت شغّال ومستعد.\n\n"
            "• /sendnews — آخر أخبار الذكاء الاصطناعي\n"
            "• /sendtools — أحدث أدوات GitHub\n"
            "• /breaking — أحدث تطورات AI Agents\n"
            "• /papers — أحدث أوراق ArXiv\n"
            "• /models — أبرز نماذج HuggingFace\n"
            "• /status — حالة البوت والموديل الشغّال\n"
            "• /clear — مسح ذاكرة المحادثة\n\n"
            "تقدر ترسل أي سؤال مباشر، ملف PDF، أو رسالة صوتية.",
        )

    @bot.message_handler(commands=["status"])
    def cmd_status(msg):
        s = db.stats()
        provs = ", ".join(p["name"] for p in llm.configured_providers()) or "لا يوجد"
        txt = (
            "📊 حالة البوت:\n"
            f"• القناة (CHAT_ID): {CHAT_ID or 'غير محدد'}\n"
            f"• المزودون: {provs}\n"
            f"• آخر مزود ناجح: {llm.last_provider}\n"
            f"• الموديل المكتشف: {llm.last_model}\n"
            f"• المحفوظ: أخبار {s['published_news_hashes']} | أدوات {s['notified_github_tools']} | "
            f"أبحاث {s['notified_arxiv']} | نماذج {s['notified_models']}"
        )
        if llm.last_error:
            txt += f"\n• آخر خطأ: {llm.last_error[:300]}"
        bot.reply_to(msg, txt)

    @bot.message_handler(commands=["sendnews"])
    def cmd_news(msg):
        bot.reply_to(msg, "⏳ جاري جمع وتلخيص الأخبار...")
        threading.Thread(target=publish_news, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["sendtools"])
    def cmd_tools(msg):
        bot.reply_to(msg, "⏳ جاري البحث عن أحدث أدوات GitHub...")
        threading.Thread(target=publish_tools, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["breaking"])
    def cmd_breaking(msg):
        bot.reply_to(msg, "🚨 جاري جمع آخر تطورات AI Agents...")
        threading.Thread(target=publish_breaking, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["papers"])
    def cmd_papers(msg):
        bot.reply_to(msg, "⏳ جاري جلب أحدث أوراق ArXiv...")
        threading.Thread(target=publish_papers, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["models"])
    def cmd_models(msg):
        bot.reply_to(msg, "⏳ جاري جلب أحدث نماذج HuggingFace...")
        threading.Thread(target=publish_models, args=(bot, db, llm, msg.chat.id), daemon=True).start()

    @bot.message_handler(commands=["clear"])
    def cmd_clear(msg):
        USER_MEMORY.pop(msg.chat.id, None)
        bot.reply_to(msg, "🧹 تم مسح ذاكرة المحادثة.")

    @bot.message_handler(content_types=["voice"])
    def handle_voice(msg):
        bot.reply_to(msg, "🎙️ جاري تفريغ الصوت...")
        try:
            info = bot.get_file(msg.voice.file_id)
            transcript = llm.transcribe_audio(bot.download_file(info.file_path))
            if not transcript:
                bot.reply_to(msg, "⚠️ ما كدرت أفرغ الصوت (تأكد من GROQ_API_KEY).")
                return
            reply = llm.complete([
                {"role": "system", "content": SYSTEM_PROMPT_IRAQI},
                {"role": "user", "content": transcript},
            ])
            if reply:
                send_long_message(bot, msg.chat.id, f"📝 النص: {transcript}\n\n💡 الجواب:\n{reply}")
            else:
                bot.reply_to(msg, f"📝 النص: {transcript}\n\n⚠️ خطأ: {llm.last_error[:200]}")
        except Exception as exc:
            bot.reply_to(msg, f"❌ خطأ بمعالجة الصوت: {exc}")

    @bot.message_handler(content_types=["document"])
    def handle_pdf(msg):
        doc = msg.document
        if not doc or not (doc.file_name or "").lower().endswith(".pdf"):
            return
        if PyPDF2 is None:
            bot.reply_to(msg, "⚠️ مكتبة PyPDF2 غير مثبتة.")
            return
        bot.reply_to(msg, "📄 جاري قراءة وتلخيص ملف PDF...")
        try:
            raw = bot.download_file(bot.get_file(doc.file_id).file_path)
            reader = PyPDF2.PdfReader(io.BytesIO(raw))
            extracted = "\n".join((p.extract_text() or "") for p in reader.pages[:15]).strip()
            if not extracted:
                bot.reply_to(msg, "⚠️ الملف ما يحتوي نص قابل للاستخراج.")
                return
            reply = llm.complete([
                {"role": "system", "content": SYSTEM_PROMPT_IRAQI},
                {"role": "user", "content": f"لخّص هذا المستند بنقاط واضحة باللهجة العراقية:\n\n{extracted[:12000]}"},
            ])
            send_long_message(bot, msg.chat.id, reply) if reply else bot.reply_to(msg, f"⚠️ {llm.last_error[:200]}")
        except Exception as exc:
            bot.reply_to(msg, f"❌ خطأ بقراءة الملف: {exc}")

    @bot.message_handler(func=lambda m: bool(m.text) and not m.text.startswith("/"))
    def handle_chat(msg):
        uid = msg.chat.id
        history = USER_MEMORY.setdefault(uid, [])
        history.append({"role": "user", "content": msg.text.strip()})
        if len(history) > 10:
            history[:] = history[-10:]
        reply = llm.complete([{"role": "system", "content": SYSTEM_PROMPT_IRAQI}, *history])
        if not reply:
            bot.reply_to(msg, f"⚠️ تعذّر الرد حالياً.\nالسبب: {llm.last_error[:250]}")
            return
        history.append({"role": "assistant", "content": reply})
        send_long_message(bot, uid, reply)


def main() -> None:
    if not TELEGRAM_TOKEN:
        log.critical("TELEGRAM_TOKEN is missing!")
        sys.exit(1)

    db = Database(DB_PATH)
    llm = AutoLLM()
    bot = telebot.TeleBot(TELEGRAM_TOKEN, threaded=True)

    try:
        bot.remove_webhook()
    except Exception as exc:
        log.warning("remove_webhook warning: %s", exc)

    try:
        bot.set_my_commands([
            BotCommand("start", "تشغيل البوت وعرض الأوامر"),
            BotCommand("sendnews", "نشر آخر أخبار الذكاء الاصطناعي"),
            BotCommand("sendtools", "نشر أحدث أدوات GitHub"),
            BotCommand("breaking", "أحدث تطورات AI Agents"),
            BotCommand("papers", "أحدث أوراق ArXiv"),
            BotCommand("models", "أبرز نماذج HuggingFace"),
            BotCommand("status", "حالة البوت والموديل الشغّال"),
            BotCommand("clear", "مسح ذاكرة المحادثة"),
        ])
    except Exception as exc:
        log.warning("set_my_commands warning: %s", exc)

    register_handlers(bot, db, llm)

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(publish_news, "interval", hours=4, args=[bot, db, llm, None], id="auto_news")
    scheduler.add_job(publish_tools, "interval", hours=8, args=[bot, db, llm, None], id="auto_tools")
    scheduler.add_job(publish_breaking, "interval", hours=12, args=[bot, db, llm, None], id="auto_breaking")
    scheduler.add_job(publish_papers, "interval", hours=24, args=[bot, db, llm, None], id="auto_papers")
    scheduler.add_job(publish_models, "interval", hours=24, args=[bot, db, llm, None], id="auto_models")
    scheduler.start()

    log.info("Bot started | CHAT_ID=%s | Providers=%s", CHAT_ID or "NONE", [p["name"] for p in llm.configured_providers()])
    bot.infinity_polling(timeout=30, long_polling_timeout=30, skip_pending=True)


if __name__ == "__main__":
    main()
# --- نهاية الكود ---
