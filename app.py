"""Telegram AI News Bot — bulletproof single-file production entry point.

Architecture (designed to NEVER go silent on Hugging Face Spaces):

    Main thread                    → Flask health server on :7860
        │                            (blocks forever; keeps the HF container
        │                             marked "Running" no matter what else
        │                             happens in the worker threads)
        │
        ├── Daemon thread "poll-watchdog"
        │      while True:
        │          try:  bot.infinity_polling(...)
        │          except: log full traceback
        │          sleep(5 .. 60)   ← exponential backoff
        │      Restarts polling after *any* exit — including the silent
        │      ones that killed the previous version (409 Conflict, etc.).
        │
        └── APScheduler thread "scheduler"
               24-hour interval job: daily channel publisher
               (delegates to scheduler.py if importable; otherwise runs
               an embedded mini-pipeline that posts top AI repos)

Each layer is isolated. Polling can die and restart without affecting
Flask. The scheduler can fail without killing polling. Flask is the last
line of defence: as long as the main thread is alive, the container stays
healthy, the HF Space stays "Running", and we always have a chance to
recover. Every external call (Gemini, GitHub, Telegram) is fully guarded;
on failure the user receives a polite Arabic message *with the exact
English exception appended* so debugging is one Telegram screenshot away.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

import google.generativeai as genai
import requests
import telebot
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask

print("[BOOT] app.py module loading…", flush=True)

# ─────────────────────────────── Configuration ────────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
CHAT_ID        = os.environ.get("CHAT_ID", "").strip()
GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "").strip()
HEALTH_PORT    = int(os.environ.get("PORT", "7860"))
GEMINI_MODEL   = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

GITHUB_API_URL = "https://api.github.com/search/repositories"
GITHUB_TIMEOUT = 30
POLL_TIMEOUT   = 60
POLL_BACKOFF   = 5

MAX_USER_INPUT       = 500
MAX_QUERY_LEN        = 60
MAX_DESC_LEN         = 220
MAX_MESSAGE_LEN      = 3500
MAX_REPOS_PER_REPLY  = 3

# ─────────────────────────────── Logging ──────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("ai-news-bot")

# HF Spaces buffers stdout aggressively — force line-buffered flushes so we
# can actually see what the bot is doing in the live log viewer.
try:
    sys.stdout.reconfigure(line_buffering=True)   # type: ignore[attr-defined]
    sys.stderr.reconfigure(line_buffering=True)   # type: ignore[attr-defined]
except Exception:
    pass

# ─────────────────────────────── Gemini ───────────────────────────────────
_gemini_lock: threading.Lock = threading.Lock()
_gemini_model: Optional[genai.GenerativeModel] = None
_gemini_ready: bool = False


def _init_gemini() -> None:
    """Configure the Gemini client exactly once, in a thread-safe way."""
    global _gemini_model, _gemini_ready
    if _gemini_ready:
        return
    with _gemini_lock:
        if _gemini_ready:
            return
        if not GEMINI_API_KEY:
            log.error("GEMINI_API_KEY missing — Gemini disabled")
            return
        try:
            genai.configure(api_key=GEMINI_API_KEY, transport='rest')

            _gemini_model = genai.GenerativeModel(GEMINI_MODEL)
            _gemini_ready = True
            log.info("Gemini initialised: model=%s", GEMINI_MODEL)
        except Exception:
            log.exception("Gemini init failed")


KEYWORD_PROMPT = (
    "You are a keyword extractor for the GitHub repository search API.\n"
    "Convert the user's Arabic tool description into 2-4 ENGLISH keywords "
    "suitable for searching GitHub repositories. Output ONLY the keywords, "
    "separated by spaces. STRICT rules:\n"
    "1. English ASCII letters and digits only. Never echo the Arabic input.\n"
    "2. No markdown, no quotes, no punctuation other than spaces.\n"
    "3. No preamble (\"Sure, here are…\", \"Output:\", etc.).\n"
    "4. Maximum 60 characters total.\n\n"
    "Examples:\n"
    "Input: \"أريد أداة تفصل الصوت عن الموسيقى\"\n"
    "Output: AI audio source separation\n\n"
    "Input: \"أداة تحويل النص إلى صوت بالذكاء الاصطناعي\"\n"
    "Output: AI text to speech\n\n"
    "Input: \"أداة لتحليل الصور بالذكاء الاصطناعي\"\n"
    "Output: AI image analysis\n\n"
    "User Arabic input: {user_text}\n"
    "English keywords:"
)


def extract_english_keywords(
    arabic_text: str,
) -> tuple[Optional[str], Optional[str]]:
    """Convert Arabic → 2-4 English keywords via Gemini.

    Returns:
        (keywords, error_debug). On success error_debug is None and
        keywords is a non-empty ASCII string. On failure keywords is
        None and error_debug carries the *exact* English exception
        message for the user-facing debug payload.
    """
    _init_gemini()
    if not _gemini_ready or _gemini_model is None:
        return None, "Gemini not initialised (missing key or init failed)"

    arabic_text = arabic_text.strip()[:MAX_USER_INPUT]
    prompt = KEYWORD_PROMPT.format(user_text=arabic_text)

    try:
        response = _gemini_model.generate_content(
            prompt,
            generation_config={
                "temperature": 0.1,
                "max_output_tokens": 40,
                "top_p": 0.9,
            },
        )
    except Exception as exc:
        log.exception("Gemini generate_content raised")
        return None, f"Gemini API exception: {type(exc).__name__}: {exc}"

    # response.text raises ValueError when the candidate was blocked by
    # safety filters, and AttributeError on malformed responses.
    try:
        raw_text = (response.text or "").strip()
    except Exception as exc:
        log.warning("Gemini response.text inaccessible: %s", exc)
        return None, f"Gemini blocked / empty: {type(exc).__name__}: {exc}"

    if not raw_text:
        return None, "Gemini returned empty text"

    # Take the first non-empty line, strip markdown/quotes/leading labels
    first_line = next((ln for ln in raw_text.splitlines() if ln.strip()), "")
    cleaned = first_line.strip().strip("`*_").strip("\"'").strip()
    for prefix in ("Output:", "Keywords:", "output:", "keywords:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip()

    if not cleaned:
        return None, f"Gemini output empty after cleaning: {raw_text!r}"
    if not cleaned.isascii():
        return None, f"Gemini output is not ASCII English: {cleaned!r}"
    if len(cleaned) > MAX_QUERY_LEN:
        cleaned = cleaned[:MAX_QUERY_LEN].strip()
    return cleaned, None


# ─────────────────────────────── GitHub ───────────────────────────────────
def search_github_repos(
    query: str, limit: int = 3
) -> tuple[list[dict], Optional[str]]:
    """Search GitHub repositories. Returns (items, error_debug)."""
    if not query.strip():
        return [], "empty query"

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "TelegramAINewsBot/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"

    url = (
        f"{GITHUB_API_URL}?q={quote(query)}"
        f"&sort=stars&order=desc&per_page={limit}"
    )
    log.info("GitHub GET %s", url)

    try:
        r = requests.get(url, headers=headers, timeout=GITHUB_TIMEOUT)
    except requests.RequestException as exc:
        return [], f"GitHub network error: {type(exc).__name__}: {exc}"

    log.info("GitHub status=%d body=%s", r.status_code, r.text[:200])

    if r.status_code == 403:
        return [], f"GitHub 403 (rate limited / HF IP blocked): {r.text[:160]}"
    if r.status_code == 422:
        return [], f"GitHub 422 (invalid query '{query}'): {r.text[:160]}"
    if r.status_code == 401:
        return [], "GitHub 401 (invalid GITHUB_TOKEN)"
    if not r.ok:
        return [], f"GitHub HTTP {r.status_code}: {r.text[:160]}"

    try:
        data = r.json()
    except Exception as exc:
        return [], f"GitHub JSON parse error: {type(exc).__name__}: {exc}"

    return (data.get("items") or [])[:limit], None


# ─────────────────────────────── Telegram bot ─────────────────────────────
# A single TeleBot instance is created at module load. With threaded=True
# each update runs in its own worker so a slow Gemini call for one user
# never blocks others. We allow the token to be empty here — we just won't
# start polling if it is.
bot = telebot.TeleBot(
    # telebot >=4.x validates the token format (must contain a colon).
    # Fall back to a colon-shaped dummy so the module still imports
    # cleanly when the env var is missing — polling won't actually
    # start in that case (see main()).
    TELEGRAM_TOKEN or "0:MISSING_TOKEN",
    parse_mode="Markdown",
    threaded=True,
    num_threads=4,
)


def _md_escape(text: str) -> str:
    for ch in ("_", "*", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


def _safe_reply(
    message: telebot.types.Message, text: str, markdown: bool = True
) -> None:
    """Reply to a message. Falls back to plain text on Markdown errors.
    Catches and logs ALL exceptions — the polling thread MUST NOT die here.
    """
    if len(text) > MAX_MESSAGE_LEN:
        text = text[: MAX_MESSAGE_LEN - 20] + "\n…(truncated)"
    if markdown:
        try:
            bot.reply_to(message, text, parse_mode="Markdown")
            return
        except Exception as exc:
            log.warning("Markdown reply failed (%s) — retrying as plain", exc)
    try:
        bot.reply_to(message, text, parse_mode=None)
    except Exception:
        log.exception("reply_to failed (even as plain text)")


def _safe_send(chat_id: int | str, text: str, markdown: bool = True) -> None:
    if len(text) > MAX_MESSAGE_LEN:
        text = text[: MAX_MESSAGE_LEN - 20] + "\n…(truncated)"
    if markdown:
        try:
            bot.send_message(chat_id, text, parse_mode="Markdown")
            return
        except Exception as exc:
            log.warning("Markdown send failed (%s) — retrying as plain", exc)
    try:
        bot.send_message(chat_id, text, parse_mode=None)
    except Exception:
        log.exception("send_message to %s failed", chat_id)


@bot.message_handler(commands=["start"])
def cmd_start(message: telebot.types.Message) -> None:
    _safe_reply(
        message,
        "🤖 *مرحبا! أني بوت أخبار الذكاء الاصطناعي*\n\n"
        "🔍 *للبحث عن أدوات:* أرسلّي وصف الأداة بالعربي وأني أبحثلك بـ GitHub.\n"
        "مثال: `أريد أداة تفصل الصوت عن الموسيقى`\n\n"
        "📰 *الأخبار اليومية:* تنرسل تلقائياً للقناة كل 24 ساعة.\n\n"
        "🆘 /help — المساعدة",
    )


@bot.message_handler(commands=["help"])
def cmd_help(message: telebot.types.Message) -> None:
    _safe_reply(
        message,
        "📋 *الأوامر:*\n"
        "/start — بدء البوت\n"
        "/help — هذي الرسالة\n"
        "/ping — فحص أن البوت شغال\n\n"
        "🔍 *للبحث:* أرسل وصف الأداة بالعربي مباشرة.",
    )


@bot.message_handler(commands=["ping"])
def cmd_ping(message: telebot.types.Message) -> None:
    _safe_reply(message, "✅ شغال!", markdown=False)


@bot.message_handler(func=lambda m: True, content_types=["text"])
def on_text(message: telebot.types.Message) -> None:
    """Top-level guard around the search flow.

    Wrapped so that NOTHING from the search flow — Gemini, GitHub,
    Telegram, or pure-Python bugs — can ever poison the worker thread.
    """
    try:
        _handle_search(message)
    except Exception as exc:
        log.error(
            "Unhandled exception in on_text:\n%s",
            traceback.format_exc(limit=8),
        )
        _safe_reply(
            message,
            f"⚠️ صار خطأ غير متوقع. جرب مرة لخ.\n\n"
            f"[Debug] {type(exc).__name__}: {exc}",
            markdown=False,
        )


def _handle_search(message: telebot.types.Message) -> None:
    user_text = (message.text or "").strip()
    if len(user_text) < 3:
        _safe_reply(
            message,
            "⚠️ ابعث وصف أطول للأداة (3 أحرف على الأقل).",
            markdown=False,
        )
        return

    user_id = message.from_user.id if message.from_user else "?"
    log.info("Search user=%s text=%r", user_id, user_text[:160])

    try:
        bot.send_chat_action(message.chat.id, "typing")
    except Exception:
        pass

    # ── Step 1: Arabic → English keywords via Gemini
    keywords, err = extract_english_keywords(user_text)
    if not keywords:
        _safe_reply(
            message,
            "⚠️ ما كدرت أحول وصفك لكلمات بحث إنجليزية. جرب وصف ثاني.\n\n"
            f"[Debug] {err}",
            markdown=False,
        )
        return
    log.info("Gemini keywords for user=%s: %r", user_id, keywords)

    # ── Step 2: GitHub search using the English keywords
    items, err = search_github_repos(keywords, limit=MAX_REPOS_PER_REPLY)
    if err:
        _safe_reply(
            message,
            "⚠️ خطأ بالاتصال بـ GitHub API.\n\n"
            f"[Debug] keywords={keywords}\n"
            f"[Debug] {err}",
            markdown=False,
        )
        return
    if not items:
        _safe_reply(
            message,
            "😕 ما لكيت نتائج لهذا البحث. جرب وصف ثاني!\n\n"
            f"[Debug] keywords={keywords}",
            markdown=False,
        )
        return

    # ── Step 3: Format the top results in Iraqi-friendly Arabic
    lines = [
        f"🔍 *نتائج البحث عن:* `{_md_escape(user_text[:60])}`",
        f"🧠 *الكلمات المستخدمة:* `{_md_escape(keywords)}`",
        "",
    ]
    for i, repo in enumerate(items, 1):
        full_name = _md_escape(repo.get("full_name") or repo.get("name") or "?")
        desc      = (repo.get("description") or "بدون وصف.").strip()
        if len(desc) > MAX_DESC_LEN:
            desc = desc[:MAX_DESC_LEN] + "…"
        stars     = repo.get("stargazers_count", 0)
        language  = _md_escape(repo.get("language") or "—")
        url       = repo.get("html_url", "")
        lines.extend([
            f"*{i}. {full_name}*  ⭐ {stars}",
            f"📝 {_md_escape(desc)}",
            f"💻 `{language}`",
            f"🔗 {url}",
            "",
        ])

    _safe_reply(message, "\n".join(lines), markdown=True)
    log.info("Sent %d results to user=%s", len(items), user_id)


# ─────────────────────── Daily channel publisher ──────────────────────────
def _daily_pipeline() -> None:
    """Daily channel publisher with a hard outer guard.

    Prefers the richer pipeline in scheduler.py (RSS + GitHub + state
    tracking). Falls back to an embedded mini-pipeline if that module
    is unavailable or itself crashes — guaranteeing the channel still
    gets a daily post.
    """
    try:
        from scheduler import _run_daily_pipeline as rich_pipeline  # type: ignore
        log.info("Running rich daily pipeline from scheduler.py")
        rich_pipeline()
        return
    except ImportError:
        log.warning("scheduler.py not importable — using embedded fallback")
    except Exception:
        log.exception("Rich pipeline crashed — using embedded fallback")

    if not CHAT_ID:
        log.warning("CHAT_ID missing — skipping daily channel post")
        return

    items, err = search_github_repos("topic:ai stars:>10", limit=5)
    if err or not items:
        log.warning("Embedded daily pipeline: no items (err=%s)", err)
        return

    parts = ["🛠️ *أدوات AI جديدة على GitHub:*", ""]
    for i, repo in enumerate(items, 1):
        full_name = _md_escape(repo.get("full_name", "?"))
        stars     = repo.get("stargazers_count", 0)
        desc      = (repo.get("description") or "بدون وصف.").strip()
        if len(desc) > MAX_DESC_LEN:
            desc = desc[:MAX_DESC_LEN] + "…"
        url = repo.get("html_url", "")
        parts.extend([
            f"*{i}. {full_name}*  ⭐ {stars}",
            f"📝 {_md_escape(desc)}",
            f"🔗 {url}",
            "",
        ])
    _safe_send(CHAT_ID, "\n".join(parts))


def start_scheduler() -> Optional[BackgroundScheduler]:
    """Start the APScheduler in a daemon thread."""
    try:
        sched = BackgroundScheduler(daemon=True, timezone="UTC")
        sched.add_job(
            _daily_pipeline,
            trigger="interval",
            hours=24,
            id="daily_pipeline",
            replace_existing=True,
            max_instances=1,        # no overlap if one run runs long
            coalesce=True,          # don't pile up missed runs
            misfire_grace_time=3600,
        )
        # First post 60s after boot so the bot is fully ready first
        sched.add_job(
            _daily_pipeline,
            trigger="date",
            run_date=datetime.now(tz=timezone.utc) + timedelta(seconds=60),
            id="initial_run",
            replace_existing=True,
        )
        sched.start()
        log.info(
            "APScheduler started: daily pipeline every 24h "
            "(+ initial run in 60s)"
        )
        return sched
    except Exception:
        log.exception("APScheduler failed to start — continuing without it")
        return None


# ─────────────────────── Polling watchdog ─────────────────────────────────
def polling_watchdog() -> None:
    """Run telebot polling forever. Restart on any exit.

    telebot.infinity_polling() already retries on transient HTTPS errors,
    but it CAN exit silently — most commonly on a 409 Conflict from a
    duplicate bot instance (e.g. when HF Spaces redeploys without first
    killing the old container). This outer `while True` loop catches
    that silent-return case AND any uncaught exception, then restarts
    with exponential backoff capped at 60s.
    """
    log.info("Polling watchdog starting")
    backoff = POLL_BACKOFF
    while True:
        try:
            # Each restart: clear any stale webhook so getUpdates works
            try:
                bot.remove_webhook()
            except Exception as exc:
                log.debug("remove_webhook failed (probably none set): %s", exc)

            log.info("bot.infinity_polling() entering…")
            bot.infinity_polling(
                timeout=POLL_TIMEOUT,
                long_polling_timeout=POLL_TIMEOUT,
                logger_level=logging.WARNING,
                restart_on_change=False,
            )
            log.warning(
                "infinity_polling returned without exception (likely a 409 "
                "Conflict). Restarting in %ds.",
                backoff,
            )
        except Exception:
            log.exception("Polling crashed — restarting in %ds", backoff)

        time.sleep(backoff)
        backoff = min(backoff * 2, 60)


# ─────────────────────── Flask health server ──────────────────────────────
flask_app = Flask("ai-news-bot-health")


@flask_app.route("/")
@flask_app.route("/health")
def _health() -> tuple[str, int]:
    return "Bot is Running", 200


def _silence_flask_logs() -> None:
    """HF Spaces hits / every ~10s — we don't need that in our logs."""
    logging.getLogger("werkzeug").setLevel(logging.ERROR)


# ─────────────────────────────── Boot ─────────────────────────────────────
def _log_env() -> None:
    for var in ("TELEGRAM_TOKEN", "GEMINI_API_KEY", "CHAT_ID", "GITHUB_TOKEN"):
        log.info("  %s = %s", var, "SET" if os.environ.get(var) else "MISSING")


def main() -> None:
    log.info("=" * 60)
    log.info("Telegram AI News Bot — bulletproof boot")
    log.info("=" * 60)
    _log_env()
    _silence_flask_logs()
    _init_gemini()

    if TELEGRAM_TOKEN:
        threading.Thread(
            target=polling_watchdog,
            name="poll-watchdog",
            daemon=True,
        ).start()
    else:
        log.critical("TELEGRAM_TOKEN missing — polling will NOT start.")

    start_scheduler()

    log.info("Flask health server listening on 0.0.0.0:%d", HEALTH_PORT)
    # Flask is the *main thread*. As long as it runs the container stays
    # up; daemon threads (polling + scheduler) live underneath it.
    flask_app.run(
        host="0.0.0.0",
        port=HEALTH_PORT,
        debug=False,
        use_reloader=False,
        threaded=True,
    )


if __name__ == "__main__":
    main()
