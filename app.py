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
MAX_DESC_LEN         = 400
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
    "3. No preamble.\n"
    "4. Maximum 60 characters total.\n\n"
    "User Arabic input: {user_text}\n"
    "English keywords:"
)

EXPLAIN_PROMPT = (
    "أنت خبير تقني تشرح أدوات وبرمجيات الذكاء الاصطناعي بطريقة مبسطة وعملية.\n"
    "سأعطيك قائمة بأدوات من GitHub مع وصفها الإنجليزي.\n"
    "المطلوب: اشرح فائدة كل أداة (ماذا تفعل وكيف يستفيد منها المستخدم؟) بلغة عربية واضحة ومفهومة (ليست ترجمة حرفية).\n"
    "يجب أن يكون الشرح مختصراً ومباشراً.\n"
    "أخرج ردك حصراً بهذا التنسيق (اسم الأداة ثم :: ثم الشرح بالعربي):\n\n"
    "ID1:: الشرح بالعربي هنا\n"
    "ID2:: الشرح بالعربي هنا\n\n"
    "الأدوات:\n"
    "{repos_text}"
)

def extract_english_keywords(arabic_text: str) -> tuple[Optional[str], Optional[str]]:
    _init_ai()
    if not _groq_client:
        return None, "Groq API client missing"

    prompt = KEYWORD_PROMPT.format(user_text=arabic_text.strip()[:MAX_USER_INPUT])
    try:
        response = _groq_client.chat.completions.create(
            model="llama-3.1-8b-instant",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1, max_tokens=40
        )
        raw_text = response.choices[0].message.content
        cleaned = next((ln for ln in raw_text.splitlines() if ln.strip()), "").strip("`*_\"' ")
        for prefix in ("Output:", "Keywords:"):
            if cleaned.startswith(prefix): cleaned = cleaned[len(prefix):].strip()
        return cleaned[:MAX_QUERY_LEN].strip(), None
    except Exception as exc:
        return None, str(exc)

def explain_descriptions(repos: list[dict]) -> dict[str, str]:
    if not repos or not _groq_client: return {}
    
    lines_in = []
    for r in repos:
        name = r.get("full_name", "")
        desc = r.get("description", "") or "No description"
        lines_in.append(f"{name} | DESC: {desc}")
        
    prompt = EXPLAIN_PROMPT.format(repos_text="\n".join(lines_in))
    
    try:
        response = _groq_client.chat.completions.create(
            model="llama-3.1-8b-instant",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2, max_tokens=1024
        )
        raw = response.choices[0].message.content.strip()
        explanations = {}
        for line in raw.splitlines():
            if "::" in line:
                k, v = line.split("::", 1)
                explanations[k.strip()] = v.strip()
        return explanations
    except Exception as exc:
        log.error("Explanation failed: %s", exc)
        return {}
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

    url = f"{GITHUB_API_URL}?q={quote(query)}&sort=stars&order=desc&per_page={limit}"
    
    try:
        r = requests.get(url, headers=headers, timeout=GITHUB_TIMEOUT)
    except requests.RequestException as exc:
        return [], f"GitHub network error: {exc}"

    if not r.ok:
        return [], f"GitHub HTTP {r.status_code}: {r.text[:160]}"

    try:
        return (r.json().get("items") or [])[:limit], None
    except Exception as exc:
        return [], f"GitHub JSON parse error: {exc}"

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

def _safe_reply(message: telebot.types.Message, text: str, markdown: bool = True) -> None:
    if len(text) > MAX_MESSAGE_LEN: text = text[: MAX_MESSAGE_LEN - 20] + "\n…(truncated)"
    if markdown:
        try:
            bot.reply_to(message, text, parse_mode="Markdown")
            return
        except Exception as exc:
            log.warning("Markdown reply failed (%s) — retrying as plain", exc)
    try:
        bot.reply_to(message, text, parse_mode=None)
    except Exception:
        pass

def _safe_send(chat_id: int | str, text: str, markdown: bool = True) -> None:
    if len(text) > MAX_MESSAGE_LEN: text = text[: MAX_MESSAGE_LEN - 20] + "\n…(truncated)"
    if markdown:
        try:
            bot.send_message(chat_id, text, parse_mode="Markdown")
            return
        except Exception:
            pass
    try:
        bot.send_message(chat_id, text, parse_mode=None)
    except Exception:
        pass

@bot.message_handler(commands=["start"])
def cmd_start(message: telebot.types.Message) -> None:
    _safe_reply(
        message,
        "🤖 *مرحبا! أني بوت أخبار وأدوات الذكاء الاصطناعي*\n\n"
        "🔍 *للبحث:* أرسلّي وصف الأداة اللي تريدها بالعربي، وأني أبحثلك بـ GitHub وأشرحلك فائدتها.\n"
        "مثال: `أريد بديل Devin`\n\n"
        "📰 *الأدوات اليومية:* تنرسل للقناة كل 24 ساعة مع شرح عربي كامل."
    )

@bot.message_handler(commands=["ping"])
def cmd_ping(message: telebot.types.Message) -> None:
    _safe_reply(message, "✅ شغال وجاهز!", markdown=False)

@bot.message_handler(func=lambda m: True, content_types=["text"])
def on_text(message: telebot.types.Message) -> None:
    try:
        _handle_search(message)
    except Exception as exc:
        _safe_reply(message, f"⚠️ صار خطأ غير متوقع.\n[Debug] {exc}", markdown=False)

def _handle_search(message: telebot.types.Message) -> None:
    user_text = (message.text or "").strip()
    if len(user_text) < 3:
        _safe_reply(message, "⚠️ ابعث وصف أطول للأداة.", markdown=False)
        return

    try: bot.send_chat_action(message.chat.id, "typing")
    except Exception: pass

    keywords, err = extract_english_keywords(user_text)
    if not keywords:
        _safe_reply(message, f"⚠️ ما كدرت أحول وصفك لكلمات بحث.\n[Debug] {err}", markdown=False)
        return

    items, err = search_github_repos(keywords, limit=MAX_REPOS_PER_REPLY)
    if err or not items:
        _safe_reply(message, f"😕 ما لكيت نتائج لهذا البحث.\n[Debug] keywords={keywords}", markdown=False)
        return

    # >>> الذكاء الاصطناعي يشرح الأدوات هنا <<<
    explanations = explain_descriptions(items)

    lines = [
        f"🔍 *نتائج البحث عن:* `{_md_escape(user_text[:60])}`",
        f"🧠 *الكلمات المستخدمة:* `{_md_escape(keywords)}`",
        "",
    ]
    for i, repo in enumerate(items, 1):
        full_name = _md_escape(repo.get("full_name") or "?")
        stars     = repo.get("stargazers_count", 0)
        url       = repo.get("html_url", "")
        
        # اختيار الشرح الذكي (أو الوصف الأصلي كبديل)
        raw_name = repo.get("full_name", "")
        smart_desc = explanations.get(raw_name)
        
        if smart_desc:
            desc = f"💡 *الفائدة:* {_md_escape(smart_desc)}"
        else:
            fallback = (repo.get("description") or "بدون وصف.").strip()
            desc = f"📝 {_md_escape(fallback[:MAX_DESC_LEN])}"

        lines.extend([
            f"*{i}. {full_name}* ⭐ {stars}",
            desc,
            f"🔗 {url}",
            "",
        ])

    _safe_reply(message, "\n".join(lines), markdown=True)
# ─────────────────────── Daily channel publisher ──────────────────────────
def _daily_pipeline() -> None:
    if not CHAT_ID:
        log.warning("CHAT_ID missing — skipping daily channel post")
        return

    # جلب أفضل وأحدث 5 أدوات ذكاء اصطناعي
    items, err = search_github_repos("topic:ai stars:>50", limit=5)
    if err or not items:
        log.warning("Daily pipeline: no items (err=%s)", err)
        return

    # >>> الذكاء الاصطناعي يشرح الأدوات للقناة هنا <<<
    explanations = explain_descriptions(items)

    parts = ["🛠️ *أدوات AI مميزة ومفيدة على GitHub:*", ""]
    for i, repo in enumerate(items, 1):
        full_name = _md_escape(repo.get("full_name", "?"))
        stars     = repo.get("stargazers_count", 0)
        url       = repo.get("html_url", "")
        
        raw_name = repo.get("full_name", "")
        smart_desc = explanations.get(raw_name)
        
        if smart_desc:
            desc = f"💡 *فائدتها:* {_md_escape(smart_desc)}"
        else:
            fallback = (repo.get("description") or "بدون وصف.").strip()
            desc = f"📝 {_md_escape(fallback[:MAX_DESC_LEN])}"

        parts.extend([
            f"*{i}. {full_name}* ⭐ {stars}",
            desc,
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
        log.exception("APScheduler failed to start")
        return None

# ─────────────────────── Polling watchdog ─────────────────────────────────
def polling_watchdog() -> None:
    backoff = POLL_BACKOFF
    while True:
        try:
            try: bot.remove_webhook()
            except Exception: pass
            
            bot.infinity_polling(
                timeout=POLL_TIMEOUT,
                long_polling_timeout=POLL_TIMEOUT,
                logger_level=logging.WARNING,
                restart_on_change=False,
            )
        except Exception:
            pass
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)

# ─────────────────────── Flask health server ──────────────────────────────
flask_app = Flask("ai-news-bot-health")

@flask_app.route("/")
@flask_app.route("/health")
def _health() -> tuple[str, int]: return "Bot is Running", 200

# ─────────────────────────────── Boot ─────────────────────────────────────
def main() -> None:
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    _init_ai()

    if TELEGRAM_TOKEN:
        threading.Thread(target=polling_watchdog, daemon=True).start()
        
    start_scheduler()
    flask_app.run(host="0.0.0.0", port=HEALTH_PORT, debug=False, use_reloader=False, threaded=True)

if __name__ == "__main__":
    main()
