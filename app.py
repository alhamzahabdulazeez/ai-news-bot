"""Telegram AI News Bot — bulletproof single-file production entry point."""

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

from groq import Groq
import requests
import telebot
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask

print("[BOOT] app.py module loading…", flush=True)

# ─────────────────────────────── Configuration ────────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID        = os.environ.get("CHAT_ID", "").strip()
GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "").strip()
HEALTH_PORT    = int(os.environ.get("PORT", "7860"))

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

try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# ─────────────────────────────── AI (Groq) ───────────────────────────────────
_groq_client = None

def _init_ai() -> None:
    global _groq_client
    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        _groq_client = Groq(api_key=groq_key)
        log.info("Groq initialised successfully with Llama 3.1!")
    else:
        log.error("GROQ_API_KEY is missing!")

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
    "User Arabic input: {user_text}\n"
    "English keywords:"
)

def extract_english_keywords(
    arabic_text: str,
) -> tuple[Optional[str], Optional[str]]:
    _init_ai()
    if not _groq_client:
        return None, "Groq API client is not initialized (missing API key)"

    arabic_text = arabic_text.strip()[:MAX_USER_INPUT]
    prompt = KEYWORD_PROMPT.format(user_text=arabic_text)

    try:
        response = _groq_client.chat.completions.create(
            model="llama-3.1-8b-instant",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=40,
            top_p=0.9
        )
        raw_text = response.choices[0].message.content
    except Exception as exc:
        log.exception("Groq API raised an exception")
        return None, f"Groq API exception: {type(exc).__name__}: {exc}"

    if not raw_text:
        return None, "Groq returned empty text"

    first_line = next((ln for ln in raw_text.splitlines() if ln.strip()), "")
    cleaned = first_line.strip().strip("`*_").strip("\"'").strip()
    for prefix in ("Output:", "Keywords:", "output:", "keywords:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip()

    if not cleaned:
        return None, f"Groq output empty after cleaning: {raw_text!r}"
    if not cleaned.isascii():
        return None, f"Groq output is not ASCII English: {cleaned!r}"
    if len(cleaned) > MAX_QUERY_LEN:
        cleaned = cleaned[:MAX_QUERY_LEN].strip()
    return cleaned, None
# ─────────────────────────────── GitHub ───────────────────────────────────
def search_github_repos(
    query: str, limit: int = 3
) -> tuple[list[dict], Optional[str]]:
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
bot = telebot.TeleBot(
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
    try:
        _handle_search(message)
    except Exception as exc:
        log.error("Unhandled exception in on_text:\n%s", traceback.format_exc(limit=8))
        _safe_reply(
            message,
            f"⚠️ صار خطأ غير متوقع. جرب مرة لخ.\n\n[Debug] {type(exc).__name__}: {exc}",
            markdown=False,
        )

def _handle_search(message: telebot.types.Message) -> None:
    user_text = (message.text or "").strip()
    if len(user_text) < 3:
        _safe_reply(message, "⚠️ ابعث وصف أطول للأداة (3 أحرف على الأقل).", markdown=False)
        return

    user_id = message.from_user.id if message.from_user else "?"
    log.info("Search user=%s text=%r", user_id, user_text[:160])

    try:
        bot.send_chat_action(message.chat.id, "typing")
    except Exception:
        pass

    keywords, err = extract_english_keywords(user_text)
    if not keywords:
        _safe_reply(
            message,
            f"⚠️ ما كدرت أحول وصفك لكلمات بحث إنجليزية. جرب وصف ثاني.\n\n[Debug] {err}",
            markdown=False,
        )
        return
    log.info("Groq keywords for user=%s: %r", user_id, keywords)

    items, err = search_github_repos(keywords, limit=MAX_REPOS_PER_REPLY)
    if err:
        _safe_reply(
            message,
            f"⚠️ خطأ بالاتصال بـ GitHub API.\n\n[Debug] keywords={keywords}\n[Debug] {err}",
            markdown=False,
        )
        return
    if not items:
        _safe_reply(
            message,
            f"😕 ما لكيت نتائج لهذا البحث. جرب وصف ثاني!\n\n[Debug] keywords={keywords}",
            markdown=False,
        )
        return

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
            f"*{i}. {full_name}* ⭐ {stars}",
            f"📝 {_md_escape(desc)}",
            f"💻 `{language}`",
            f"🔗 {url}",
            "",
        ])

    _safe_reply(message, "\n".join(lines), markdown=True)
    log.info("Sent %d results to user=%s", len(items), user_id)
# ─────────────────────── Daily channel publisher ──────────────────────────
def _daily_pipeline() -> None:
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
            f"*{i}. {full_name}* ⭐ {stars}",
            f"📝 {_md_escape(desc)}",
            f"🔗 {url}",
            "",
        ])
    _safe_send(CHAT_ID, "\n".join(parts))

def start_scheduler() -> Optional[BackgroundScheduler]:
    try:
        sched = BackgroundScheduler(daemon=True, timezone="UTC")
        sched.add_job(
            _daily_pipeline,
            trigger="interval",
            hours=24,
            id="daily_pipeline",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
        sched.add_job(
            _daily_pipeline,
            trigger="date",
            run_date=datetime.now(tz=timezone.utc) + timedelta(seconds=60),
            id="initial_run",
            replace_existing=True,
        )
        sched.start()
        log.info("APScheduler started: daily pipeline every 24h (+ initial run in 60s)")
        return sched
    except Exception:
        log.exception("APScheduler failed to start — continuing without it")
        return None

# ─────────────────────── Polling watchdog ─────────────────────────────────
def polling_watchdog() -> None:
    log.info("Polling watchdog starting")
    backoff = POLL_BACKOFF
    while True:
        try:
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
            log.warning("infinity_polling returned without exception. Restarting in %ds.", backoff)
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
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

# ─────────────────────────────── Boot ─────────────────────────────────────
def _log_env() -> None:
    for var in ("TELEGRAM_TOKEN", "GROQ_API_KEY", "CHAT_ID", "GITHUB_TOKEN"):
        log.info("  %s = %s", var, "SET" if os.environ.get(var) else "MISSING")

def main() -> None:
    log.info("=" * 60)
    log.info("Telegram AI News Bot — bulletproof boot")
    log.info("=" * 60)
    _log_env()
    _silence_flask_logs()
    _init_ai()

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
    flask_app.run(
        host="0.0.0.0",
        port=HEALTH_PORT,
        debug=False,
        use_reloader=False,
        threaded=True,
    )

if __name__ == "__main__":
    main()
