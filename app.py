"""Telegram AI News Bot — The Masterpiece Edition (Voice + Buttons + Live README AI)."""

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
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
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
        log.info("Groq initialised successfully with Llama 3.1 & Whisper!")
    else:
        log.error("GROQ_API_KEY is missing!")

KEYWORD_PROMPT = (
    "You are a keyword extractor for the GitHub search API.\n"
    "Convert the user's Arabic/Iraqi tool description into 2-4 ENGLISH keywords.\n"
    "Output ONLY the keywords, separated by spaces. STRICT rules:\n"
    "1. English ASCII letters/digits only.\n"
    "2. No markdown, no quotes.\n"
    "3. No preamble.\n"
    "User input: {user_text}\n"
    "English keywords:"
)

def extract_english_keywords(arabic_text: str) -> tuple[Optional[str], Optional[str]]:
    _init_ai()
    if not _groq_client: return None, "Groq API client missing"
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
    except Exception as exc: return None, str(exc)

def get_repo_readme(full_name: str) -> str:
    """جلب الكتالوج الرسمي (README) مباشرة من الإنترنت لتجنب تخمين الذكاء الاصطناعي"""
    url = f"https://api.github.com/repos/{full_name}/readme"
    headers = {"Accept": "application/vnd.github.v3.raw", "User-Agent": "TelegramAINewsBot"}
    if GITHUB_TOKEN: headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    try:
        r = requests.get(url, headers=headers, timeout=5)
        if r.ok: return r.text[:1500]
    except: pass
    return "لا توجد تفاصيل إضافية."

def explain_descriptions_iraqi(repos: list[dict], user_query: str) -> dict[str, str]:
    if not repos or not _groq_client: return {}
    
    lines_in = []
    for r in repos:
        name = r.get('full_name')
        desc = r.get('description') or 'لا يوجد وصف'
        readme = get_repo_readme(name)
        lines_in.append(f"اسم الأداة: {name}\nالوصف المبدئي: {desc}\nمقتطف من ملف README الرسمي من الإنترنت: {readme}\n---")
        
    prompt = (
        f"المستخدم يبحث عن: '{user_query}'\n\n"
        "أنت خبير تقني عراقي. مهمتك قراءة المعلومات الحقيقية التي تم سحبها الآن من الإنترنت للأدوات أدناه.\n"
        "🚨 تحذير صارم: ممنوع التخمين أو التأليف! اقرأ (الوصف المبدئي) و(مقتطف README الرسمي) حصراً، واستخرج الفائدة الحقيقية للأداة بناءً عليها.\n"
        "اشرح الفائدة بجملة واحدة مفيدة باللهجة العراقية البيضاء.\n"
        "التزم بهذا التنسيق حصراً:\n"
        "اسم_الأداة :: الشرح باللهجة العراقية\n\n"
        "البيانات المسحوبة من الإنترنت:\n" + "\n".join(lines_in)
    )
    
    try:
        response = _groq_client.chat.completions.create(
            model="llama-3.1-8b-instant",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1, max_tokens=1024
        )
        raw = response.choices[0].message.content.strip()
        results = {}
        for line in raw.splitlines():
            if "::" in line:
                k, v = line.split("::", 1)
                results[k.strip()] = v.strip().strip("`*_\"'")
        return results
    except: return {}

def transcribe_voice(audio_bytes: bytes) -> Optional[str]:
    if not _groq_client: return None
    try:
        response = _groq_client.audio.transcriptions.create(
            file=("voice.ogg", audio_bytes),
            model="whisper-large-v3",
        )
        return response.text.strip()
    except Exception as exc:
        log.error("Whisper voice error: %s", exc)
        return None
# ─────────────────────────────── GitHub ───────────────────────────────────
def search_github_repos(query: str, limit: int = 3) -> tuple[list[dict], Optional[str]]:
    if not query.strip(): return [], "empty query"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "TelegramAINewsBot"}
    if GITHUB_TOKEN: headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    url = f"{GITHUB_API_URL}?q={quote(query)}&sort=stars&order=desc&per_page={limit}"
    try:
        r = requests.get(url, headers=headers, timeout=GITHUB_TIMEOUT)
        if not r.ok: return [], f"HTTP {r.status_code}"
        return (r.json().get("items") or [])[:limit], None
    except Exception as exc: return [], str(exc)

# ─────────────────────────────── Telegram bot ─────────────────────────────
bot = telebot.TeleBot(
    TELEGRAM_TOKEN or "0:MISSING_TOKEN", parse_mode="Markdown", threaded=True, num_threads=4
)

def _md_escape(text: str) -> str:
    for ch in ("_", "*", "`", "["): text = text.replace(ch, f"\\{ch}")
    return text

def _safe_reply(message, text: str, markdown: bool = True, reply_markup=None) -> None:
    if len(text) > MAX_MESSAGE_LEN: text = text[: MAX_MESSAGE_LEN - 20] + "\n…(truncated)"
    try:
        bot.reply_to(message, text, parse_mode="Markdown" if markdown else None, reply_markup=reply_markup)
    except Exception:
        try: bot.reply_to(message, text, parse_mode=None, reply_markup=reply_markup)
        except: pass

def _safe_send(chat_id, text: str, markdown: bool = True, reply_markup=None) -> None:
    if len(text) > MAX_MESSAGE_LEN: text = text[: MAX_MESSAGE_LEN - 20] + "\n…(truncated)"
    try:
        bot.send_message(chat_id, text, parse_mode="Markdown" if markdown else None, reply_markup=reply_markup)
    except Exception:
        try: bot.send_message(chat_id, text, parse_mode=None, reply_markup=reply_markup)
        except: pass

@bot.message_handler(commands=["start"])
def cmd_start(message: telebot.types.Message) -> None:
    _safe_reply(
        message,
        "🤖 *يا هلا بيك! أني بوت الذكاء الاصطناعي*\n\n"
        "🎙️ *جديد:* تكدر هسة تدزلي **بصمة صوتية** أو تكتبلي طلبك، وأني أدورلك على الأداة وأقرأ الكتالوج مالتها من الإنترنت وأشرحها إلك بالعراقي!\n\n"
        "مثال: `أريد بديل Devin`\n"
    )

@bot.message_handler(commands=["ping"])
def cmd_ping(message: telebot.types.Message) -> None:
    _safe_reply(message, "✅ شغال طيارة!", markdown=False)

@bot.message_handler(func=lambda m: True, content_types=["text", "voice"])
def on_message(message: telebot.types.Message) -> None:
    try:
        bot.send_chat_action(message.chat.id, "typing")
        user_text = ""
        
        if message.content_type == 'voice':
            file_info = bot.get_file(message.voice.file_id)
            downloaded_file = bot.download_file(file_info.file_path)
            user_text = transcribe_voice(downloaded_file)
            
            if not user_text:
                _safe_reply(message, "⚠️ المعذرة، ما كدرت أسمع البصمة بوضوح. ممكن تكتبها كتابة؟", markdown=False)
                return
            
            _safe_reply(message, f"🎤 *سمعتك تكول:* `{user_text}`\n⏳ ثواني وأسحبلك البيانات من الإنترنت...", markdown=True)
        else:
            user_text = message.text

        _handle_search(message, user_text)
    except Exception as exc:
        _safe_reply(message, f"⚠️ صار خطأ.\n[Debug] {exc}", markdown=False)
def _handle_search(message: telebot.types.Message, user_text: str) -> None:
    user_text = user_text.strip()
    if len(user_text) < 3:
        _safe_reply(message, "⚠️ تدلل، بس أكتبلي وصف أوضح حتى أفهمك.", markdown=False)
        return

    keywords, err = extract_english_keywords(user_text)
    if not keywords:
        _safe_reply(message, "⚠️ ما كدرت أفهم طلبك، حاول توصفلي الأداة بغير طريقة.", markdown=False)
        return

    items, err = search_github_repos(keywords, limit=MAX_REPOS_PER_REPLY)
    if err or not items:
        _safe_reply(message, "😕 دورت وما لكيت شي، جرب توصفلي الأداة بكلمات ثانية.", markdown=False)
        return

    # استدعاء دالة الشرح مع تمرير بحث المستخدم للذكاء الاصطناعي
    explanations = explain_descriptions_iraqi(items, user_text)

    lines = [f"🔍 *لكيتلك هاي النتائج لطلبك:* `{_md_escape(user_text[:60])}`\n"]
    markup = InlineKeyboardMarkup(row_width=1)

    for i, repo in enumerate(items, 1):
        full_name = _md_escape(repo.get("full_name") or "?")
        stars     = repo.get("stargazers_count", 0)
        url       = repo.get("html_url", "")
        
        smart_desc = explanations.get(repo.get("full_name", ""), "ما كدرت أسحب معلومات كافية من الإنترنت.")
        
        lines.extend([
            f"*{i}. {full_name}* ⭐ {stars}",
            f"💡 *شلون تستفاد منها:* {smart_desc}\n",
        ])
        markup.add(InlineKeyboardButton(text=f"💻 فتح الأداة رقم {i} في GitHub", url=url))

    _safe_reply(message, "\n".join(lines), markdown=True, reply_markup=markup)

# ─────────────────────── Daily channel publisher ──────────────────────────
def _daily_pipeline() -> None:
    if not CHAT_ID: return
    items, err = search_github_repos("topic:ai stars:>50", limit=4)
    if err or not items: return

    # تمرير سياق القناة للذكاء الاصطناعي
    explanations = explain_descriptions_iraqi(items, "أحدث أدوات الذكاء الاصطناعي المفيدة")
    lines = ["🛠️ *أدوات AI رهيبة وجديدة على GitHub:*", ""]
    markup = InlineKeyboardMarkup(row_width=1)

    for i, repo in enumerate(items, 1):
        full_name = _md_escape(repo.get("full_name", "?"))
        stars     = repo.get("stargazers_count", 0)
        url       = repo.get("html_url", "")
        
        smart_desc = explanations.get(repo.get("full_name", ""), "بدون وصف.")
        
        lines.extend([
            f"*{i}. {full_name}* ⭐ {stars}",
            f"💡 *شلون تستفاد منها:* {smart_desc}\n",
        ])
        markup.add(InlineKeyboardButton(text=f"🔗 رابط أداة {repo.get('name')}", url=url))

    _safe_send(CHAT_ID, "\n".join(lines), markdown=True, reply_markup=markup)

def start_scheduler() -> Optional[BackgroundScheduler]:
    try:
        sched = BackgroundScheduler(daemon=True, timezone="UTC")
        sched.add_job(_daily_pipeline, trigger="interval", hours=24, replace_existing=True)
        sched.add_job(_daily_pipeline, trigger="date", run_date=datetime.now(tz=timezone.utc) + timedelta(seconds=60))
        sched.start()
        log.info("APScheduler started")
        return sched
    except Exception: return None

# ─────────────────────── Polling watchdog & Flask ─────────────────────────
def polling_watchdog() -> None:
    backoff = POLL_BACKOFF
    while True:
        try:
            try: bot.remove_webhook()
            except Exception: pass
            bot.infinity_polling(timeout=POLL_TIMEOUT, long_polling_timeout=POLL_TIMEOUT, logger_level=logging.WARNING)
        except Exception: pass
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)

flask_app = Flask("ai-news-bot-health")
@flask_app.route("/")
@flask_app.route("/health")
def _health() -> tuple[str, int]: return "Bot is Running", 200

def main() -> None:
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    _init_ai()
    if TELEGRAM_TOKEN: threading.Thread(target=polling_watchdog, daemon=True).start()
    start_scheduler()
    flask_app.run(host="0.0.0.0", port=HEALTH_PORT, debug=False, use_reloader=False, threaded=True)

if __name__ == "__main__":
    main()
