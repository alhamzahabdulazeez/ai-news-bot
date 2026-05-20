"""
Telegram AI Agent - The Masterpiece Edition
جميع المميزات مجمعة في ملف واحد.
"""
import logging, os, sys, threading, time, re, io, requests
from groq import Groq
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask

# ─────────────────────────────── Config & Init ────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
_groq_client = Groq(api_key=os.environ.get("GROQ_API_KEY", ""))

USER_MEMORY, USER_STATE = {}, {}

def setup_menu():
    bot.set_my_commands([
        BotCommand("start", "🚀 تشغيل النظام"),
        BotCommand("blueprint", "⚙️ خريطة مشروع (Blueprint)"),
        BotCommand("prompt", "🎯 مهندس الأوامر (Mega-Prompt)"),
        BotCommand("search_tg", "🔍 بحث في قنوات تليكرام"),
        BotCommand("learn", "🧠 تعلم AI"),
        BotCommand("chat", "💬 مستشار البزنس")
    ])

# ─────────────────────────────── AI Engines ─────────────────────────────
def generate_ai(system, user, temp=0.2):
    try:
        res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=temp)
        return res.choices[0].message.content.strip()
    except Exception as e: return f"Error: {e}"

def add_memory(uid, role, content):
    if uid not in USER_MEMORY: USER_MEMORY[uid] = []
    USER_MEMORY[uid].append({"role": role, "content": content})
    if len(USER_MEMORY[uid]) > 10: USER_MEMORY[uid].pop(0)

# ─────────────────────────────── Tools ──────────────────────────────────
def read_web_page(url):
    try:
        r = requests.get(url, timeout=10)
        text = re.sub(r'<[^>]+>', ' ', r.text)
        return re.sub(r'\s+', ' ', text)[:6000]
    except: return "خطأ: لم أستطع قراءة الرابط."

def search_tg_channels(query):
    url = f"https://www.google.com/search?q=site:t.me+{quote(query)}"
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"})
    links = re.findall(r'href="(https://t\.me/[^"]+)"', r.text)
    return list(set([l for l in links if "t.me/" in l and "share" not in l]))[:5]

# ─────────────────────────────── Tasks ──────────────────────────────────
def daily_pipeline():
    if not CHAT_ID: return
    try:
        news = generate_ai("أنت مستشار تقني. اكتب نصيحة سريعة وأداة أتمتة مميزة لليوم.", "اعطني محتوى تقني للنشر في قناة.")
        bot.send_message(CHAT_ID, f"💼 *أخبار الأتمتة اليومية:*\n\n{news}")
    except Exception as e: log.error(f"Daily pipeline error: {e}")

# ─────────────────────────────── UI ─────────────────────────────────────
@bot.message_handler(commands=["start", "blueprint", "prompt", "search_tg", "learn", "chat"])
def cmd_handler(msg):
    uid = msg.from_user.id
    cmd = msg.text.split('@')[0]
    USER_STATE[uid] = cmd.replace("/", "")
    responses = {
        "/start": "🚀 النظام جاهز. اختر خدمتك.",
        "/blueprint": "⚙️ اكتب فكرة مشروعك لأصنع خريطة أتمتة (MD).",
        "/prompt": "🎯 اكتب فكرتك لأحولها لـ Mega-Prompt احترافي.",
        "/search_tg": "🔍 ماذا تبحث في قنوات تليكرام؟",
        "/learn": "🧠 ما هو المصطلح الذي تريد تعلمه؟",
        "/chat": "💬 مستشار البزنس جاهز."
    }
    bot.reply_to(msg, responses.get(cmd, "تم التبديل للوضع المطلوب."))

@bot.message_handler(func=lambda m: True)
def on_message(msg):
    uid, text = msg.from_user.id, msg.text.strip()
    state = USER_STATE.get(uid, "chat")
    bot.send_chat_action(msg.chat.id, "typing")

    if state == "blueprint":
        md = generate_ai("You are an Automation Architect. Create a technical blueprint in Markdown for this idea.", text)
        f = io.BytesIO(md.encode('utf-8')); f.name = "Automation_Blueprint.md"
        bot.send_document(msg.chat.id, f, caption="✅ تم بناء الخريطة التقنية."); USER_STATE[uid] = "chat"
    elif state == "prompt":
        md = generate_ai("You are a Prompt Engineer. Convert user input to a professional English Mega-Prompt.", text)
        f = io.BytesIO(md.encode('utf-8')); f.name = "Engineered_Prompt.md"
        bot.send_document(msg.chat.id, f, caption="✅ تم هندسة البرومبت."); USER_STATE[uid] = "chat"
    elif state == "search_tg":
        res = search_tg_channels(text)
        bot.reply_to(msg, "🔍 *نتائج قنوات تليكرام العامة:*\n\n" + "\n".join(res)); USER_STATE[uid] = "chat"
    elif state == "learn":
        bot.reply_to(msg, generate_ai("Explain AI concepts in simple Iraqi Arabic.", text)); USER_STATE[uid] = "chat"
    else:
        if re.findall(r'https?://', text):
            bot.reply_to(msg, generate_ai("Analyze this link commercially for automation opportunities.", read_web_page(text)))
        else:
            add_memory(uid, "user", text)
            ans = generate_ai("You are an AI Business Advisor. Reply in Iraqi Arabic.", "\n".join([m['content'] for m in USER_MEMORY.get(uid, [])]))
            add_memory(uid, "assistant", ans); bot.reply_to(msg, ans)

if __name__ == "__main__":
    setup_menu()
    sched = BackgroundScheduler()
    sched.add_job(daily_pipeline, 'interval', hours=24)
    sched.start()
    threading.Thread(target=lambda: bot.infinity_polling(), daemon=True).start()
    Flask("app").run(host="0.0.0.0", port=int(os.environ.get("PORT", 7860)))
