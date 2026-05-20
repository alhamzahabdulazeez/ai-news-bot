"""Telegram AI Agent — The Ultimate Masterpiece 3.0 (Consolidated)."""
import logging, os, sys, threading, time, re, io, requests
from groq import Groq
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask

# ─────────────────────────────── Setup ──────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ai-agent")
bot = telebot.TeleBot(os.environ.get("TELEGRAM_TOKEN", "0"), parse_mode="Markdown")
_groq_client = Groq(api_key=os.environ.get("GROQ_API_KEY", ""))

USER_MEMORY, USER_STATE = {}, {}

def setup_menu():
    bot.set_my_commands([
        BotCommand("start", "🚀 تشغيل النظام"),
        BotCommand("blueprint", "⚙️ بناء خريطة مشروع مؤتمت (MD)"),
        BotCommand("learn", "🧠 تعلم مصطلحات الـ AI"),
        BotCommand("search_tg", "🔍 بحث في قنوات تليكرام عامة"),
        BotCommand("chat", "💬 العودة للاستشارة التجارية")
    ])

# ─────────────────────────────── AI Logic ─────────────────────────────────
def generate_ai(system, user, temp=0.2):
    try:
        res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=temp)
        return res.choices[0].message.content.strip()
    except Exception as e: return f"Error: {e}"

def add_memory(uid, role, content):
    if uid not in USER_MEMORY: USER_MEMORY[uid] = []
    USER_MEMORY[uid].append({"role": role, "content": content})
    if len(USER_MEMORY[uid]) > 10: USER_MEMORY[uid].pop(0)

def read_web_page(url):
    try:
        r = requests.get(url, timeout=10)
        text = re.sub(r'<[^>]+>', ' ', r.text)
        return re.sub(r'\s+', ' ', text)[:6000]
    except: return "خطأ: لم أستطع قراءة الرابط."
# ─────────────────────────────── Tools ────────────────────────────────────
def search_tg_channels(query):
    # خدعة البحث في تليكرام العام
    url = f"https://www.google.com/search?q=site:t.me+{quote(query)}"
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"})
    links = re.findall(r'href="(https://t\.me/[^"]+)"', r.text)
    return list(set([l for l in links if "t.me/" in l and "share" not in l]))[:5]

def search_github_repos(query, limit=3):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "AIAgent"}
    if os.environ.get("GITHUB_TOKEN"): headers["Authorization"] = f"Bearer {os.environ.get('GITHUB_TOKEN')}"
    url = f"https://api.github.com/search/repositories?q={quote(query)}&sort=stars&order=desc&per_page={limit}"
    try:
        r = requests.get(url, headers=headers, timeout=10)
        return (r.json().get("items") or [])[:limit] if r.ok else []
    except: return []
# ─────────────────────────────── Bot UI ───────────────────────────────────
@bot.message_handler(commands=["start", "blueprint", "learn", "search_tg", "chat"])
def cmd_handler(msg):
    uid = msg.from_user.id
    cmd = msg.text.split('@')[0]
    if cmd == "/start": 
        USER_STATE[uid] = "chat"; bot.reply_to(msg, "🚀 العقل الآلي جاهز. اختر خدمتك من القائمة.")
    elif cmd == "/blueprint": 
        USER_STATE[uid] = "blueprint"; bot.reply_to(msg, "⚙️ اكتب فكرتك لأصنع لك خريطة تنفيذية (MD).")
    elif cmd == "/learn": 
        USER_STATE[uid] = "learn"; bot.reply_to(msg, "🧠 ما هو المصطلح الذي تريد تعلمه؟")
    elif cmd == "/search_tg": 
        USER_STATE[uid] = "search_tg"; bot.reply_to(msg, "🔍 عن ماذا تريد البحث في قنوات تليكرام؟")
    elif cmd == "/chat": 
        USER_STATE[uid] = "chat"; bot.reply_to(msg, "💬 العودة للمستشار التجاري.")

@bot.message_handler(func=lambda m: True)
def on_message(msg):
    uid, text = msg.from_user.id, msg.text.strip()
    state = USER_STATE.get(uid, "chat")
    bot.send_chat_action(msg.chat.id, "typing")

    if state == "blueprint":
        md = generate_ai("You are an Automation Architect. Create a technical blueprint in Markdown for this idea.", text)
        f = io.BytesIO(md.encode('utf-8')); f.name = "Automation_Blueprint.md"
        bot.send_document(msg.chat.id, f, caption="✅ تم بناء الخريطة التقنية.")
        USER_STATE[uid] = "chat"
    elif state == "learn":
        bot.reply_to(msg, generate_ai("Explain the AI concept simply in Iraqi Arabic.", text))
    elif state == "search_tg":
        res = search_tg_channels(text)
        bot.reply_to(msg, "🔍 *نتائج قنوات تليكرام العامة:*\n\n" + "\n".join(res))
        USER_STATE[uid] = "chat"
    else: # الوضع الذكي
        if re.findall(r'https?://', text):
            ans = generate_ai("Analyze this link commercially for automation opportunities.", read_web_page(text))
            bot.reply_to(msg, ans)
        else:
            add_memory(uid, "user", text)
            ans = generate_ai("You are an AI Business Advisor. Reply in Iraqi Arabic.", "\n".join([m['content'] for m in get_memory(uid)]))
            add_memory(uid, "assistant", ans)
            bot.reply_to(msg, ans)

# ─────────────────────── Server Boot ──────────────────────────────────────
if __name__ == "__main__":
    _init_ai()
    setup_menu()
    threading.Thread(target=lambda: bot.infinity_polling(), daemon=True).start()
    Flask("app").run(host="0.0.0.0", port=int(os.environ.get("PORT", 7860)))
