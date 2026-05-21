"""Telegram AI OS - The Ultimate Masterpiece 4.0"""
import logging, os, sys, threading, time, re, io, requests, csv
from urllib.parse import quote
from datetime import datetime, timedelta
from groq import Groq
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand, InlineQueryResultArticle, InputTextMessageContent
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, request

# محاولة استدعاء المكتبات المتقدمة (تعمل بأمان إذا لم تكن موجودة)
try: from gtts import gTTS
except ImportError: gTTS = None
try: import PyPDF2
except ImportError: PyPDF2 = None
try: from youtube_transcript_api import YouTubeTranscriptApi
except ImportError: YouTubeTranscriptApi = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ai-os")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "0")
bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
_groq_client = Groq(api_key=os.environ.get("GROQ_API_KEY", ""))

# الذاكرة وقواعد البيانات
USER_MEMORY = {}
USER_STATE = {}
USER_LIBRARY = {} # لحفظ الأدوات المفضلة

def _get_mem(uid):
    if uid not in USER_MEMORY: USER_MEMORY[uid] = []
    return USER_MEMORY[uid]

def _add_mem(uid, role, content):
    m = _get_mem(uid); m.append({"role": role, "content": content})
    if len(m) > 12: m.pop(0)

# أدوات الويب والبحث
def read_web(url):
    try:
        if "youtube.com" in url or "youtu.be" in url:
            if not YouTubeTranscriptApi: return "مكتبة اليوتيوب غير متوفرة."
            vid = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11}).*', url).group(1)
            ts = YouTubeTranscriptApi.get_transcript(vid, languages=['ar', 'en'])
            return " ".join([t['text'] for t in ts])[:8000]
        r = requests.get(url, timeout=10)
        return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', r.text))[:8000]
    except Exception as e: return str(e)

def search_github(query, limit=3):
    try:
        r = requests.get(f"https://api.github.com/search/repositories?q={quote(query)}&sort=stars&per_page={limit}", timeout=5)
        return r.json().get("items", []) if r.ok else []
    except: return []

def tg_dorks(query):
    r = requests.get(f"https://www.google.com/search?q=site:t.me+{quote(query)}", headers={"User-Agent": "Mozilla/5.0"})
    return list(set(re.findall(r'href="(https://t\.me/[^"]+)"', r.text)))[:5]
# ─────────────────────────────── AI Core & Agents ────────────────────────
def ai_chat(system, user, temp=0.3):
    try:
        res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=temp)
        return res.choices[0].message.content.strip()
    except Exception as e: return f"AI Error: {e}"

def semantic_tool_finder(user_problem):
    # الذكاء يحلل المشكلة ويستخرج كلمات بحث دقيقة
    query = ai_chat("Extract 3 english keywords for github search from this problem. Return ONLY keywords.", user_problem)
    repos = search_github(query, 3)
    if not repos: return "لم أجد أداة مناسبة حالياً."
    info = "\n".join([f"{r['name']}: {r['description']} ({r['html_url']})" for r in repos])
    return ai_chat("أنت خبير أدوات. المستخدم لديه مشكلة. اشرح له بلهجة عراقية كيف تحل أفضل أداة من هذه القائمة مشكلته مع ذكر رابطها.", f"المشكلة: {user_problem}\nالأدوات: {info}")

def debate_idea(idea):
    sys_prompt = "أنت 3 خبراء (مبرمج، مسوق، مستثمر). تناقشوا حول فكرة المستخدم التالية بلهجة عراقية، كل واحد يعطي رأيه وانتقاده، ثم خلاصة."
    return ai_chat(sys_prompt, idea, 0.5)

def compare_repos(url1, url2):
    r1, r2 = read_web(url1), read_web(url2)
    return ai_chat("قارن بين هاتين الأداتين من حيث الميزات وسهولة الاستخدام. أعطني جدولاً بالماركداون ورأيك النهائي.", f"أداة 1: {r1[:3000]}\nأداة 2: {r2[:3000]}")
# ─────────────────────────────── Telegram UI ─────────────────────────────
def setup_menu():
    bot.set_my_commands([
        BotCommand("start", "🚀 التشغيل"), BotCommand("blueprint", "⚙️ خريطة أتمتة"),
        BotCommand("prompt", "🎯 هندسة أوامر"), BotCommand("debate", "⚖️ محكمة الخبراء"),
        BotCommand("podcast", "🎙️ بودكاست صوتي"), BotCommand("library", "🔖 مكتبتي"),
        BotCommand("compare", "📊 مقارنة أدوات"), BotCommand("search_tg", "🔍 بحث قنوات"),
        BotCommand("webhook", "🪝 إنشاء Webhook"), BotCommand("chat", "💬 العودة للشات")
    ])

@bot.message_handler(commands=["start", "blueprint", "prompt", "debate", "podcast", "library", "compare", "search_tg", "webhook", "chat"])
def cmd_handler(msg):
    uid, cmd = msg.from_user.id, msg.text.split('@')[0].replace("/", "")
    USER_STATE[uid] = cmd
    
    if cmd == "library":
        saved = USER_LIBRARY.get(uid, [])
        bot.reply_to(msg, "🔖 *مكتبتك:*\n" + "\n".join(saved) if saved else "مكتبتك فارغة.")
        USER_STATE[uid] = "chat"
    elif cmd == "webhook":
        bot.reply_to(msg, f"🪝 *رابط الـ Webhook الخاص بك:*\n`https://your-render-url.onrender.com/webhook/{uid}`\nضعه في n8n أو Make، وسأرسل لك أي بيانات تصلني عليه هنا!")
        USER_STATE[uid] = "chat"
    else:
        bot.reply_to(msg, f"✅ تم تفعيل وضع: {cmd.upper()}. أرسل طلبك الآن.")

# الوضع المخفي (Inline Query) - للبحث من أي محادثة
@bot.inline_handler(lambda query: len(query.query) > 2)
def query_text(inline_query):
    try:
        repos = search_github(inline_query.query, 5)
        results = []
        for i, r in enumerate(repos):
            desc = r.get('description', 'No description')
            url = r.get('html_url')
            results.append(InlineQueryResultArticle(str(i), r['name'], InputTextMessageContent(f"*{r['name']}*\n{desc}\n[رابط الأداة]({url})", parse_mode="Markdown"), description=desc))
        bot.answer_inline_query(inline_query.id, results)
    except: pass

# استقبال الملفات (PDF/TXT/CSV)
@bot.message_handler(content_types=['document'])
def handle_docs(msg):
    bot.reply_to(msg, "⏳ جاري التهام الملف...")
    try:
        file_info = bot.get_file(msg.document.file_id)
        downloaded = bot.download_file(file_info.file_path)
        text = ""
        if msg.document.file_name.endswith(".pdf") and PyPDF2:
            pdf = PyPDF2.PdfReader(io.BytesIO(downloaded))
            text = " ".join([p.extract_text() for p in pdf.pages])
        else: text = downloaded.decode('utf-8')
        
        ans = ai_chat("لخص هذا الملف وأعطني أهم البيانات منه بلهجة عراقية.", text[:8000])
        bot.reply_to(msg, ans)
    except Exception as e: bot.reply_to(msg, f"⚠️ خطأ في قراءة الملف: {e}")
# ─────────────────────────────── Main Message Logic ───────────────────────
@bot.message_handler(content_types=['text', 'voice'])
def on_message(msg):
    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")
    bot.send_chat_action(msg.chat.id, "typing")
    
    # معالجة البصمة الصوتية
    text = ""
    if msg.content_type == 'voice':
        try:
            f = bot.get_file(msg.voice.file_id)
            aud = bot.download_file(f.file_path)
            res = _groq_client.audio.transcriptions.create(file=("v.ogg", aud), model="whisper-large-v3")
            text = res.text.strip()
            bot.reply_to(msg, f"🎤 سمعتك: `{text}`")
        except: return bot.reply_to(msg, "⚠️ صوت غير واضح.")
    else: text = msg.text.strip()

    # معالجة الأوضاع
    if state == "blueprint":
        md = ai_chat("You are an Automation Architect. Create a technical blueprint in Markdown.", text)
        bot.send_document(msg.chat.id, io.BytesIO(md.encode()), visible_file_name="Blueprint.md", caption="✅ تم هندسة الخريطة.")
        USER_STATE[uid] = "chat"
    elif state == "prompt":
        md = ai_chat("You are a Prompt Engineer. Convert user idea to Mega-Prompt.", text)
        bot.send_document(msg.chat.id, io.BytesIO(md.encode()), visible_file_name="MegaPrompt.md")
        USER_STATE[uid] = "chat"
    elif state == "debate":
        bot.reply_to(msg, debate_idea(text)); USER_STATE[uid] = "chat"
    elif state == "podcast":
        ans = ai_chat("لخص هذا النص كبودكاست حماسي قصير.", read_web(text) if "http" in text else text)
        if gTTS:
            tts = gTTS(text=ans, lang='ar')
            bio = io.BytesIO(); tts.write_to_fp(bio); bio.name = 'podcast.ogg'; bio.seek(0)
            bot.send_voice(msg.chat.id, bio, caption="🎙️ البودكاست الخاص بك.")
        else: bot.reply_to(msg, f"🎙️ (مكتبة الصوت غير متوفرة)\n{ans}")
        USER_STATE[uid] = "chat"
    elif state == "compare":
        urls = re.findall(r'https?://[^\s]+', text)
        if len(urls) >= 2: bot.reply_to(msg, compare_repos(urls[0], urls[1]))
        else: bot.reply_to(msg, "⚠️ أرسل رابطين للمقارنة.")
        USER_STATE[uid] = "chat"
    elif state == "search_tg":
        bot.reply_to(msg, "🔍 نتائج:\n" + "\n".join(tg_dorks(text))); USER_STATE[uid] = "chat"
    else: # الوضع الذكي والدردشة
        if "أداة" in text or "اريد" in text or "ابحث" in text:
            mk = InlineKeyboardMarkup().add(InlineKeyboardButton("🔖 حفظ الأداة", callback_data=f"save_{uid}"))
            bot.reply_to(msg, semantic_tool_finder(text), reply_markup=mk)
        elif "http" in text:
            bot.reply_to(msg, ai_chat("حلل هذا الرابط تجارياً.", read_web(text)))
        else:
            _add_mem(uid, "user", text)
            ans = ai_chat("أنت مستشار ذكاء اصطناعي عراقي.", "\n".join([m['content'] for m in _get_mem(uid)]))
            _add_mem(uid, "assistant", ans)
            bot.reply_to(msg, ans)

@bot.callback_query_handler(func=lambda c: c.data.startswith("save_"))
def save_repo(call):
    uid = int(call.data.split("_")[1])
    if uid not in USER_LIBRARY: USER_LIBRARY[uid] = []
    USER_LIBRARY[uid].append(call.message.text.split("\n")[0][:30])
    bot.answer_callback_query(call.id, "✅ تم الحفظ في مكتبتك!")

# ─────────────────────── Server & Webhooks ────────────────────────────────
app = Flask(__name__)

@app.route("/")
def health(): return "OS is Running", 200

@app.route("/webhook/<int:uid>", methods=['POST', 'GET'])
def webhook_catcher(uid):
    data = request.json or request.args
    try: bot.send_message(uid, f"🪝 *رصد بيانات جديدة من الأتمتة:*\n```json\n{data}\n```")
    except: pass
    return "OK", 200

def daily_job():
    # يبحث عن أدوات ترند وينشرها
    repos = search_github("topic:ai created:>2026-01-01", 1)
    if repos and os.environ.get("CHAT_ID"):
        try: bot.send_message(os.environ.get("CHAT_ID"), f"🔥 *ترند اليوم:*\n{repos[0]['name']} - {repos[0]['html_url']}")
        except: pass

if __name__ == "__main__":
    setup_menu()
    sched = BackgroundScheduler()
    sched.add_job(daily_job, 'interval', hours=24)
    sched.start()
    threading.Thread(target=lambda: bot.infinity_polling(timeout=60), daemon=True).start()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 7860)))
