"""Telegram AI Agent — The Ultimate Masterpiece Edition."""

from __future__ import annotations

import logging, os, sys, threading, time, traceback, re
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

# ─────────────────────────────── Logging ──────────────────────────────────
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger("ai-agent")

# ─────────────────────────────── AI & Memory ──────────────────────────────
_groq_client = None
USER_MEMORY = {}

def _init_ai() -> None:
    global _groq_client
    key = os.environ.get("GROQ_API_KEY")
    if key: _groq_client = Groq(api_key=key)

def get_memory(uid: int) -> list:
    if uid not in USER_MEMORY: USER_MEMORY[uid] = []
    return USER_MEMORY[uid]

def add_memory(uid: int, role: str, content: str) -> None:
    mem = get_memory(uid)
    mem.append({"role": role, "content": content})
    if len(mem) > 12: mem.pop(0)  # يتذكر آخر 12 رسالة فقط لتسريع الأداء

def transcribe_voice(audio_bytes: bytes) -> Optional[str]:
    if not _groq_client: return None
    try:
        res = _groq_client.audio.transcriptions.create(file=("v.ogg", audio_bytes), model="whisper-large-v3")
        return res.text.strip()
    except: return None

def read_web_page(url: str) -> str:
    """يدخل لأي رابط بالإنترنت، يحذف الأكواد الزايدة، ويسحب النص الصافي"""
    try:
        r = requests.get(url, timeout=10)
        text = re.sub(r'<(script|style).*?>.*?</\1>', '', r.text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<[^>]+>', ' ', text)
        return re.sub(r'\s+', ' ', text)[:6000] # يسحب أهم 6000 حرف
    except Exception as e: return f"خطأ في قراءة الرابط: {e}"
# ─────────────────────────────── The AI Agent Router ──────────────────────
SYSTEM_PROMPT = """أنت 'عقلي الثاني'، خبير ذكاء اصطناعي ومهندس برمجيات. تتكلم اللهجة العراقية بأسلوب صديق وأستاذ.
مهمتك: قراءة الأكواد، تحليل الروابط، هندسة الأوامر (Prompts)، والإجابة على أسئلتي.
- إذا أعطيتك كوداً، اشرحه. إذا طلبت أمراً، اكتبه باحترافية.
- يمكنك تذكر المحادثات السابقة بيننا بناءً على الذاكرة.
🚨 قاعدة صارمة جداً: إذا طلب المستخدم "البحث" عن أداة أو سأل "شنو أفضل بديل لـ..."، يجب أن ترد حصراً بهذه الكلمة فقط:
SEARCH: [اكتب هنا كلمات البحث باللغة الإنجليزية حصراً]
"""

def process_user_intent(user_id: int, text: str) -> tuple[str, str]:
    urls = re.findall(r'(https?://[^\s]+)', text)
    if urls: return "READ_WEB", urls[0]

    add_memory(user_id, "user", text)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + get_memory(user_id)
    
    try:
        res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=messages, temperature=0.3)
        reply = res.choices[0].message.content.strip()
        
        if "SEARCH:" in reply:
            query = reply.split("SEARCH:")[1].strip()
            USER_MEMORY[user_id].pop() # نحذف طلب البحث من الذاكرة حتى لا يتشوش
            return "SEARCH", query
        else:
            add_memory(user_id, "assistant", reply)
            return "CHAT", reply
    except Exception as e: return "ERROR", str(e)

# ─────────────────────────────── GitHub Tools ─────────────────────────────
def search_github_repos(query: str, limit: int = 3) -> list:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "AIAgent"}
    if GITHUB_TOKEN: headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    url = f"{GITHUB_API_URL}?q={quote(query)}&sort=stars&order=desc&per_page={limit}"
    try:
        r = requests.get(url, headers=headers, timeout=GITHUB_TIMEOUT)
        return (r.json().get("items") or [])[:limit] if r.ok else []
    except: return []

def get_repo_readme(full_name: str) -> str:
    url = f"https://api.github.com/repos/{full_name}/readme"
    headers = {"Accept": "application/vnd.github.v3.raw", "User-Agent": "AIAgent"}
    if GITHUB_TOKEN: headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    try:
        r = requests.get(url, headers=headers, timeout=5)
        if r.ok: return r.text[:1500]
    except: pass
    return "لا توجد تفاصيل إضافية."

def explain_descriptions_iraqi(repos: list, user_query: str) -> dict:
    if not repos or not _groq_client: return {}
    lines_in, repo_mapping = [], {}
    for i, r in enumerate(repos):
        rid = f"REPO_{i}"
        repo_mapping[rid] = r.get('full_name')
        desc = r.get('description') or 'لا يوجد وصف'
        readme = get_repo_readme(r.get('full_name'))
        lines_in.append(f"الرمز: {rid}\nالوصف المبدئي: {desc}\nمقتطف README: {readme}\n---")
        
    prompt = (
        f"المستخدم يبحث عن: '{user_query}'. أنت خبير تقني عراقي.\n"
        "اشرح الفائدة لكل أداة بجملة واحدة مفيدة باللهجة العراقية بناءً على البيانات المستخرجة من الإنترنت.\n"
        "🚨 للإجابة استخدم الرمز حصراً بهذا التنسيق:\nREPO_0 :: الشرح\n\nالبيانات:\n" + "\n".join(lines_in)
    )
    try:
        res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=[{"role": "user", "content": prompt}], temperature=0.1)
        results = {}
        for line in res.choices[0].message.content.strip().splitlines():
            if "::" in line:
                k, v = line.split("::", 1)
                k = k.strip()
                if k in repo_mapping: results[repo_mapping[k]] = v.strip().strip("`*_\"'")
        return results
    except: return {}
# ─────────────────────────────── Telegram bot ─────────────────────────────
bot = telebot.TeleBot(TELEGRAM_TOKEN or "0:MISSING", parse_mode="Markdown", threaded=True)

def _safe_reply(msg, text: str, markup=None) -> None:
    try: bot.reply_to(msg, text[:3500], parse_mode="Markdown", reply_markup=markup)
    except: 
        try: bot.reply_to(msg, text[:3500], parse_mode=None, reply_markup=markup)
        except: pass

@bot.message_handler(commands=["start"])
def cmd_start(msg):
    _safe_reply(msg, "🤖 *يا هلا! أني عقلك الثاني (AI Agent)*\n\n🎙️ دزلي بصمة، رابط مقالة، كود برمجي، أو اطلب أداة وراح أسويلك كلشي تحتاجه بلهجتنا العراقية.")

@bot.message_handler(commands=["ping"])
def cmd_ping(msg): _safe_reply(msg, "✅ العقل شغال وسريع!")

@bot.message_handler(func=lambda m: True, content_types=["text", "voice"])
def on_message(msg):
    try:
        bot.send_chat_action(msg.chat.id, "typing")
        user_id = msg.from_user.id
        
        if msg.content_type == 'voice':
            file_info = bot.get_file(msg.voice.file_id)
            audio = bot.download_file(file_info.file_path)
            user_text = transcribe_voice(audio)
            if not user_text: return _safe_reply(msg, "⚠️ بصوتك صدى ما سمعتك زين، اكتبها كتابة!")
            bot.reply_to(msg, f"🎤 *سمعتك تكول:* `{user_text}`", parse_mode="Markdown")
        else:
            user_text = msg.text.strip()

        action, data = process_user_intent(user_id, user_text)

        if action == "READ_WEB":
            content = read_web_page(data)
            bot.send_chat_action(msg.chat.id, "typing")
            prompt = f"المستخدم أرسل هذا الرابط: {data}\nمحتواه:\n{content}\n\nاشرح ولخص الفائدة منه باللهجة العراقية، وإذا كان كود اشرحه."
            messages = [{"role": "system", "content": SYSTEM_PROMPT}] + get_memory(user_id) + [{"role": "user", "content": prompt}]
            res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=messages, temperature=0.3)
            reply = res.choices[0].message.content.strip()
            add_memory(user_id, "user", f"رابط: {data}")
            add_memory(user_id, "assistant", reply)
            _safe_reply(msg, reply)

        elif action == "SEARCH":
            items = search_github_repos(data)
            if not items: return _safe_reply(msg, "😕 دورت وما لكيت شي يطابق بحثك.")
            
            explanations = explain_descriptions_iraqi(items, user_text)
            lines = [f"🔍 *لكيتلك هاي الأدوات:*"]
            markup = InlineKeyboardMarkup(row_width=1)
            mem_text = "الأدوات اللي لكيتها:\n"

            for i, repo in enumerate(items, 1):
                name, url, stars = repo.get("full_name"), repo.get("html_url"), repo.get("stargazers_count", 0)
                desc = explanations.get(name, "لا يوجد وصف")
                lines.extend([f"*{i}. {name}* ⭐ {stars}", f"💡 *الفائدة:* {desc}\n"])
                markup.add(InlineKeyboardButton(text=f"💻 فتح أداة {i}", url=url))
                mem_text += f"{i}. {name} - {desc}\n"

            add_memory(user_id, "assistant", mem_text)
            _safe_reply(msg, "\n".join(lines), markup=markup)

        else: # CHAT
            _safe_reply(msg, data)

    except Exception as e: _safe_reply(msg, f"⚠️ صار خطأ: {e}", markup=None)

# ─────────────────────── Daily channel publisher ──────────────────────────
def _daily_pipeline() -> None:
    if not CHAT_ID: return
    items = search_github_repos("topic:ai stars:>50", limit=4)
    if not items: return
    explanations = explain_descriptions_iraqi(items, "أحدث أدوات الذكاء الاصطناعي")
    lines = ["🛠️ *أدوات AI رهيبة وجديدة:*", ""]
    markup = InlineKeyboardMarkup(row_width=1)
    for i, repo in enumerate(items, 1):
        name, url, stars = repo.get("full_name"), repo.get("html_url"), repo.get("stargazers_count", 0)
        desc = explanations.get(name, "بدون وصف.")
        lines.extend([f"*{i}. {name}* ⭐ {stars}", f"💡 *الفائدة:* {desc}\n"])
        markup.add(InlineKeyboardButton(text=f"🔗 رابط {repo.get('name')}", url=url))
    try: bot.send_message(CHAT_ID, "\n".join(lines), parse_mode="Markdown", reply_markup=markup)
    except: pass

def start_scheduler():
    try:
        s = BackgroundScheduler(daemon=True, timezone="UTC")
        s.add_job(_daily_pipeline, 'interval', hours=24, replace_existing=True)
        s.add_job(_daily_pipeline, 'date', run_date=datetime.now(timezone.utc)+timedelta(seconds=30))
        s.start()
    except: pass

# ─────────────────────── Boot ─────────────────────────
def polling_watchdog():
    while True:
        try:
            bot.remove_webhook()
            bot.infinity_polling(timeout=60, long_polling_timeout=60)
        except: pass
        time.sleep(5)

flask_app = Flask("health")
@flask_app.route("/")
def _health(): return "Bot is Running", 200

if __name__ == "__main__":
    _init_ai()
    threading.Thread(target=polling_watchdog, daemon=True).start()
    start_scheduler()
    flask_app.run(host="0.0.0.0", port=HEALTH_PORT, debug=False, use_reloader=False, threaded=True)
