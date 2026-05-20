"""Telegram AI Agent — The Ultimate Masterpiece 2.0."""
import logging, os, sys, threading, time, re, io
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from groq import Groq
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask

# ─────────────────────────────── Setup ──────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ai-agent")
_groq_client = None
USER_MEMORY = {}
USER_STATE = {}

def _init_ai():
    global _groq_client
    key = os.environ.get("GROQ_API_KEY")
    if key: _groq_client = Groq(api_key=key)

def get_memory(uid: int):
    if uid not in USER_MEMORY: USER_MEMORY[uid] = []
    return USER_MEMORY[uid]

def add_memory(uid: int, role: str, content: str):
    mem = get_memory(uid)
    mem.append({"role": role, "content": content})
    if len(mem) > 8: mem.pop(0)

def read_web_page(url: str):
    try:
        r = requests.get(url, timeout=10)
        text = re.sub(r'<[^>]+>', ' ', r.text)
        return re.sub(r'\s+', ' ', text)[:5000]
    except: return "خطأ في قراءة الرابط"
# ─────────────────────────────── AI Engines ──────────────────────────────
SYSTEM_PROMPT = "أنت مستشار تقني عراقي وخبير أتمتة. مهمتك: بناء مشاريع دخل سلبي مؤتمتة 100%. أجب بلهجة عراقية، عملية، ومباشرة."
BLUEPRINT_PROMPT = "You are an Automation Architect. Create a technical blueprint for the user's business idea. Use n8n/Make.com logic. Include triggers, nodes, prompts, and monetization strategy. Output in Markdown."
LEARN_PROMPT = "Explain the AI concept simply in Iraqi Arabic. Be practical, no fluff."

def generate_ai(system, user, temp=0.2):
    try:
        res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=temp)
        return res.choices[0].message.content.strip()
    except Exception as e: return f"Error: {e}"
bot = telebot.TeleBot(os.environ.get("TELEGRAM_TOKEN", "0"), parse_mode="Markdown")

def setup_menu():
    bot.set_my_commands([
        BotCommand("start", "🚀 تشغيل النظام"),
        BotCommand("blueprint", "⚙️ بناء خريطة مشروع مؤتمت (ملف MD)"),
        BotCommand("learn", "🧠 تعلم مصطلحات الـ AI"),
        BotCommand("chat", "💬 العودة للاستشارة التجارية")
    ])

@bot.message_handler(commands=["start", "blueprint", "learn", "chat"])
def cmd_handler(msg):
    cmd = msg.text.split('@')[0]
    if cmd == "/start": 
        USER_STATE[msg.from_user.id] = "chat"
        bot.reply_to(msg, "🤖 *أهلاً بك في العقل الآلي!*\nاستخدم القائمة لبدء رحلتك في الأتمتة والمشاريع.")
    elif cmd == "/blueprint": 
        USER_STATE[msg.from_user.id] = "blueprint"
        bot.reply_to(msg, "⚙️ *وضع بناء الخرائط:* اكتب فكرتك لأصنع لك خطة عمل مؤتمتة.")
    elif cmd == "/learn":
        USER_STATE[msg.from_user.id] = "learn"
        bot.reply_to(msg, "🧠 *وضع التعلم:* اكتب أي مصطلح AI لأشرحه لك.")
    elif cmd == "/chat":
        USER_STATE[msg.from_user.id] = "chat"
        bot.reply_to(msg, "💬 *الوضع التجاري:* اسألني أي شيء.")

@bot.message_handler(func=lambda m: True)
def on_message(msg):
    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")
    text = msg.text.strip()
    
    if re.findall(r'https?://', text):
        content = read_web_page(text)
        ans = generate_ai(SYSTEM_PROMPT, f"حلل هذا الرابط تجارياً وبأتمتة: {content}")
        bot.reply_to(msg, ans)
    elif state == "blueprint":
        bot.reply_to(msg, "⏳ جاري هندسة الخريطة...")
        md = generate_ai(BLUEPRINT_PROMPT, text)
        f = io.BytesIO(md.encode('utf-8')); f.name = "Project_Blueprint.md"
        bot.send_document(msg.chat.id, f, caption="✅ تم بناء الخريطة التقنية.")
        USER_STATE[uid] = "chat"
    elif state == "learn":
        bot.reply_to(msg, generate_ai(LEARN_PROMPT, text))
    else:
        add_memory(uid, "user", text)
        ans = generate_ai(SYSTEM_PROMPT, "\n".join([m['content'] for m in get_memory(uid)]))
        add_memory(uid, "assistant", ans)
        bot.reply_to(msg, ans)

if __name__ == "__main__":
    _init_ai()
    setup_menu()
    threading.Thread(target=lambda: bot.infinity_polling(), daemon=True).start()
    Flask("app").run(host="0.0.0.0", port=int(os.environ.get("PORT", 7860)))
