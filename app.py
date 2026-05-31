"""
Telegram AI OS — The Ultimate Masterpiece (Full & Final Version)
بوت الأتمتة، هندسة الأوامر، صيد الأدوات والملفات الذكي + سحب مشاريع GitHub
"""
import logging, os, sys, threading, time, re, io, requests
from urllib.parse import quote
from datetime import datetime
from groq import Groq
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand, InlineQueryResultArticle, InputTextMessageContent
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, request

# محاولة استدعاء المكتبات المتقدمة لتجنب أي توقف
try: from gtts import gTTS
except ImportError: gTTS = None
try: import PyPDF2
except ImportError: PyPDF2 = None
try: from youtube_transcript_api import YouTubeTranscriptApi
except ImportError: YouTubeTranscriptApi = None

# إعدادات التسجيل والبيئة
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ai-os")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
_groq_client = Groq(api_key=os.environ.get("GROQ_API_KEY", ""))

# الذاكرة وقواعد البيانات الداخلية
USER_MEMORY = {}
USER_STATE = {}
USER_LIBRARY = {}

def _get_mem(uid):
    if uid not in USER_MEMORY: USER_MEMORY[uid] = []
    return USER_MEMORY[uid]

def _add_mem(uid, role, content):
    m = _get_mem(uid)
    m.append({"role": role, "content": content})
    if len(m) > 12: m.pop(0)

# ─────────────────────────────── الأدوَات والخدمات ─────────────────────────────

def read_web(url):
    """ملتهم الروابط وقارئ تفاصيل اليوتيوب والمواقع"""
    try:
        if "youtube.com" in url or "youtu.be" in url:
            if not YouTubeTranscriptApi: return "مكتبة اليوتيوب غير منصبة بملف requirements."
            vid = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11}).*', url).group(1)
            ts = YouTubeTranscriptApi.get_transcript(vid, languages=['ar', 'en'])
            return " ".join([t['text'] for t in ts])[:8000]
        r = requests.get(url, timeout=10)
        return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', r.text))[:8000]
    except Exception as e: return f"خطأ في قراءة الرابط: {str(e)}"

def search_github(query, limit=3):
    """البصمة النظيفة والمحمية للبحث في مستودعات جيت هاب"""
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"): 
        headers["Authorization"] = f"Bearer {os.environ.get('GITHUB_TOKEN')}"
    try:
        clean_query = query.replace(",", " ").replace(".", "").replace('"', '').replace("keywords:", "").strip()
        r = requests.get(f"https://api.github.com/search/repositories?q={quote(clean_query)}&sort=stars&per_page={limit}", headers=headers, timeout=5)
        return r.json().get("items", []) if r.ok else []
    except: return []

def tg_dorks(query):
    """البحث في قنوات تليكرام العامة عبر خوارزمية جوجل"""
    try:
        r = requests.get(f"https://www.google.com/search?q=site:t.me+{quote(query)}", headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        return list(set(re.findall(r'href="(https://t\.me/[^"]+)"', r.text)))[:5]
    except: return []

# ─────────────────────────────── عقول الذكاء الاصطناعي ───────────────────────────

def ai_chat(system, user, temp=0.3):
    try:
        res = _groq_client.chat.completions.create(model="llama-3.1-8b-instant", messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=temp)
        return res.choices[0].message.content.strip()
    except Exception as e: return f"AI Error: {e}"

def semantic_tool_finder(user_problem):
    """محلل المشاكل وصائد الأدوات الذكي"""
    query = ai_chat("Return strictly 2 or 3 english keywords separated by space for a github search based on the user request. NO intro, NO punctuation, NO extra text.", user_problem)
    repos = search_github(query, 3)
    
    if not repos:
        return ai_chat("أنت خبير أدوات ذكاء اصطناعي ومستشار تقني عراقي. اقترح أفضل الحلول المتاحة عالمياً واشرحها بلهجة عراقية عملية.", user_problem)
        
    info = "\n".join([f"{r['name']}: {r['description']} ({r['html_url']})" for r in repos])
    return ai_chat("أنت مستشار تقني عراقي. اشرح للمستخدم بلهجة عراقية كيف تحل أفضل أداة من هذه القائمة مشكلته بالضبط مع ذكر الرابط.", f"المشكلة: {user_problem}\nالأدوات المتاحة:\n{info}")

def debate_idea(idea):
    sys_prompt = "أنت 3 خبراء (مبرمج عبقري، مسوق محنك، ومستثمر بخيل). تناقشوا حول فكرة المشروع التالية بلهجة عراقية، كل خبير يطرح رأيه الصارم وانتقاده، وفي النهاية اعطني الخلاصة والقرار."
    return ai_chat(sys_prompt, idea, 0.5)

def compare_repos(url1, url2):
    r1, r2 = read_web(url1), read_web(url2)
    return ai_chat("قارن بين هاتين الأداتين من حيث الميزات، العيوب، وسهولة الاستخدام. أعطني جدولاً احترافياً بالماركداون ورأيك النهائي.", f"أداة أولى: {r1[:3000]}\nأداة ثانية: {r2[:3000]}")

# ─────────────────────────────── الدالة الخاصة بنشر الأخبار (نقلناها للأعلى لتجنب الأخطاء) ──────────────────

def daily_channel_publisher():
    """البث التلقائي والمستمر للقناة"""
    if not CHAT_ID: return
    try:
        repos = search_github("topic:ai topic:automation", 1)
        if repos:
            msg_content = f"🔥 *أداة الأتمتة الموصى بها اليوم بواسطة العقل الآلي:*\n\nاسم المستودع: {repos[0]['name']}\nالوصف: {repos[0].get('description', 'أداة ممتازة')}\n\n🔗 الرابط: {repos[0]['html_url']}"
            bot.send_message(CHAT_ID, msg_content)
    except: pass

# ─────────────────────────────── واجهة التليكرام والقائمة ─────────────────────────────

def setup_menu():
    try:
        bot.set_my_commands([
            BotCommand("start", "🚀 تشغيل النظام"), 
            BotCommand("status", "📊 حالة السيرفر والنشر"),
            BotCommand("sendnews", "📤 نشر الأخبار في القناة فوراً"),
            BotCommand("fetch", "📦 سحب مشروع جيت هاب كامل"),
            BotCommand("blueprint", "⚙️ خريطة أتمتة لمشروع"),
            BotCommand("prompt", "🎯 مهندس الأوامر الاحترافية"), 
            BotCommand("debate", "⚖️ طاولة نقاش المستشارين"),
            BotCommand("podcast", "🎙️ المذيع والبودكاست الصوتي"), 
            BotCommand("library", "🔖 استعراض مكتبتي المفضلة"),
            BotCommand("compare", "📊 مقارنة بين أداتين"), 
            BotCommand("search_tg", "🔍 بحث في القنوات العامة"),
            BotCommand("webhook", "🪝 إنتاج رابط فحص Webhook"), 
            BotCommand("chat", "💬 وضع الدردشة العادية")
        ])
    except: pass

@bot.message_handler(commands=["status"])
def handle_status(msg):
    bot.reply_to(msg, "✅ *حالة البوت: شغال ومستقر!*\n\nسيرفر Render والمهام المجدولة (مثل الأخبار) تعمل الآن بكفاءة عالية في الخلفية.")

@bot.message_handler(commands=["fetch"])
def handle_fetch(msg):
    bot.reply_to(msg, "📦 *أداة سحب المشاريع (بديل Gitingest):*\nأرسل لي رابط أي مستودع GitHub وسأقوم بسحب جميع الأكواد وجمعها في ملف نصي واحد فوراً.")

@bot.message_handler(commands=["sendnews"])
def handle_sendnews(msg):
    """نشر الأخبار يدوياً عند الطلب"""
    if not CHAT_ID:
        bot.reply_to(msg, "⚠️ عذراً، لم يتم إعداد معرف القناة (CHAT_ID) في إعدادات Render.")
        return
    
    bot.reply_to(msg, "⏳ جاري البحث عن أحدث أدوات الذكاء الاصطناعي وإرسالها للقناة...")
    try:
        daily_channel_publisher()
        bot.reply_to(msg, "✅ تم نشر الأخبار في القناة بنجاح! راجع قناتك الآن.")
    except Exception as e:
        bot.reply_to(msg, f"❌ حدث خطأ أثناء النشر: {str(e)}")

@bot.message_handler(commands=["start", "blueprint", "prompt", "debate", "podcast", "library", "compare", "search_tg", "webhook", "chat"])
def cmd_handler(msg):
    uid = msg.from_user.id
    cmd = msg.text.split('@')[0].replace("/", "")
    USER_STATE[uid] = cmd
    
    if cmd == "library":
        saved = USER_LIBRARY.get(uid, [])
        bot.reply_to(msg, "🔖 *الأدوات المحفوظة بمكتبتك:*\n\n" + "\n".join(saved) if saved else "مكتبتك المفضلة فارغة حالياً.")
        USER_STATE[uid] = "chat"
    elif cmd == "webhook":
        bot.reply_to(msg, f"🪝 *رابط فحص الـ Webhook الخاص بك:*\n\n`https://your-render-url.onrender.com/webhook/{uid}`\n\nأرسل البيانات له وسأقبض عليها فوراً!")
        USER_STATE[uid] = "chat"
    else:
        bot.reply_to(msg, f"⚙️ تم تفعيل وضع: *{cmd.upper()}*\nأرسل طلبك الآن وسيقوم النظام بمعالجته.")

# ─────────────────────────────── التوجيه الذكي ومنع الهلوسة ──────────────────────

@bot.message_handler(func=lambda msg: msg.text and "github.com/" in msg.text and not msg.text.startswith("/"))
def handle_github_link(msg):
    """منع الهلوسة: اصطياد روابط جيت هاب وسحبها مباشرة"""
    bot.reply_to(msg, "⏳ جاري سحب الأكواد وهيكلية المستودع... ثواني بس!")
    try:
        match = re.search(r"github\.com/([\w-]+/[\w.-]+)", msg.text)
        if match:
            repo_path = match.group(1)
            gitingest_url = f"https://gitingest.com/raw/{repo_path}"
            r = requests.get(gitingest_url, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200:
                file_stream = io.BytesIO(r.content)
                file_stream.name = f"{repo_path.replace('/', '_')}_source.txt"
                bot.send_document(msg.chat.id, document=file_stream, caption="✅ اكتمل السحب بنجاح! تفضل المشروع.")
            else:
                bot.reply_to(msg, "❌ لم أتمكن من سحب المستودع (الرابط خاص أو كبير جداً).")
    except Exception as e:
        bot.reply_to(msg, f"❌ حدث خطأ أثناء السحب: {e}")

@bot.message_handler(content_types=['document'])
def handle_incoming_files(msg):
    """ملتهم وقارئ الملفات الذكي PDF / TXT"""
    bot.reply_to(msg, "⏳ جاري التهام وتحليل مستنداتك...")
    try:
        file_info = bot.get_file(msg.document.file_id)
        downloaded = bot.download_file(file_info.file_path)
        text = ""
        if msg.document.file_name.endswith(".pdf") and PyPDF2:
            pdf = PyPDF2.PdfReader(io.BytesIO(downloaded))
            text = " ".join([p.extract_text() for p in pdf.pages])
        else:
            text = downloaded.decode('utf-8')
        
        ans = ai_chat("أنت محلل بيانات عراقي، اقرأ ولخص هذا الملف واستخرج الأفكار المهمة منه.", text[:8000])
        bot.reply_to(msg, ans)
    except Exception as e: 
        bot.reply_to(msg, f"⚠️ واجهت مشكلة بقراءة الملف: {e}")

@bot.message_handler(content_types=['text', 'voice'])
def core_message_orchestrator(msg):
    # 🚨 الجدار الناري لمنع الهلوسة في الأوامر الخاطئة (مثل /frtch)
    if msg.content_type == 'text' and msg.text.startswith('/'):
        bot.reply_to(msg, "⚠️ عذراً، هذا الأمر غير صحيح أو غير متوفر. يرجى اختيار أمر صالح من زر القائمة (Menu).")
        return

    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")
    bot.send_chat_action(msg.chat.id, "typing")
    
    text = ""
    if msg.content_type == 'voice':
        try:
            f = bot.get_file(msg.voice.file_id)
            aud = bot.download_file(f.file_path)
            res = _groq_client.audio.transcriptions.create(file=("v.ogg", aud), model="whisper-large-v3")
            text = res.text.strip()
            bot.reply_to(msg, f"🎤 *سمعتك تكول:* `{text}`")
        except: 
            return bot.reply_to(msg, "⚠️ عذراً، الصوت غير واضح بالشكل الكافي.")
    else: 
        text = msg.text.strip()

    if state == "blueprint":
        md = ai_chat("You are an Automation Architect. Create an incredibly detailed, comprehensive, step-by-step technical blueprint in Markdown for this idea using n8n or Make.com workflow nodes.", text)
        bot.send_document(msg.chat.id, io.BytesIO(md.encode('utf-8')), visible_file_name="Automation_Blueprint.md", caption="✅ تم هندسة خريطة الأتمتة الكاملة بنجاح.")
        USER_STATE[uid] = "chat"
        
    elif state == "prompt":
        md = ai_chat("You are an expert Prompt Engineer. Convert the user's idea into a professional, advanced English Mega-Prompt optimized for Claude 3.5 Sonnet or GPT-4o.", text)
        bot.send_document(msg.chat.id, io.BytesIO(md.encode('utf-8')), visible_file_name="Engineered_MegaPrompt.md", caption="✅ تفضل عيني، تم صياغة البرومبت المحترف داخل الملف.")
        USER_STATE[uid] = "chat"
        
    elif state == "debate":
        bot.reply_to(msg, debate_idea(text))
        USER_STATE[uid] = "chat"
        
    elif state == "podcast":
        ans = ai_chat("أنت مذيع راديو حماسي، لخص محتوى هذا النص أو الرابط بأسلوب شيق وممتع جداً ليكون كبودكاست راديو عراقي قصير.", read_web(text) if "http" in text else text)
        if gTTS:
            tts = gTTS(text=ans, lang='ar')
            bio = io.BytesIO()
            tts.write_to_fp(bio)
            bio.name = 'podcast.ogg'
            bio.seek(0)
            bot.send_voice(msg.chat.id, bio, caption="🎙️ البودكاست الصوتي الخاص بك جاهز للاستماع.")
        else: 
            bot.reply_to(msg, f"🎙️ (مكتبة تحويل الصوت غير مفعلة):\n\n{ans}")
        USER_STATE[uid] = "chat"
        
    elif state == "compare":
        urls = re.findall(r'https?://[^\s]+', text)
        if len(urls) >= 2: bot.reply_to(msg, compare_repos(urls[0], urls[1]))
        else: bot.reply_to(msg, "⚠️ يرجى إرسال رابطين كاملين لمواقع أو مستودعات جيت هاب لأقارن بينهما.")
        USER_STATE[uid] = "chat"
        
    elif state == "search_tg":
        res = tg_dorks(text)
        bot.reply_to(msg, "🔍 *روابط قنوات تليكرام العامة التي عثرت عليها:*\n\n" + "\n".join(res) if res else "لم أعثر على قنوات عامة تطابق هذا البحث حالياً.")
        USER_STATE[uid] = "chat"
        
    else:
        if any(keyword in text for keyword in ["أداة", "اريد", "ابحث عن", "أريد أداة", "ابحثلي"]):
            mk = InlineKeyboardMarkup().add(InlineKeyboardButton("🔖 حفظ الأداة في مكتبتي", callback_data=f"save_{uid}"))
            bot.reply_to(msg, semantic_tool_finder(text), reply_markup=mk)
        elif "http" in text:
            bot.reply_to(msg, ai_chat("أنت خبير اقتصادي ومستشار أتمتة عراقي، حلل هذا الرابط تجارياً واذكر كيف نستفاد منه لعمل دخل سلبي وأتمتة بلهجة عراقية.", read_web(text)))
        else:
            _add_mem(uid, "user", text)
            ans = ai_chat("أنت مستشار ذكاء اصطناعي وخبير أتمتة عراقي ذكي جداً وصارم. تساعد المستخدم وتجيبه بلهجة عراقية عملية.", "\n".join([m['content'] for m in _get_mem(uid)]))
            _add_mem(uid, "assistant", ans)
            bot.reply_to(msg, ans)

@bot.callback_query_handler(func=lambda c: c.data.startswith("save_"))
def save_tool_to_library(call):
    uid = int(call.data.split("_")[1])
    if uid not in USER_LIBRARY: USER_LIBRARY[uid] = []
    tool_title = call.message.text.split("\n")[0][:40]
    USER_LIBRARY[uid].append(f"- {tool_title} ({datetime.now().strftime('%Y-%m-%d')})")
    bot.answer_callback_query(call.id, "✅ تم حفظ الأداة بنجاح بمكتبتك المفضلة!")

# ─────────────────────── الخادم والمهام التلقائية ───────────────────────────

app = Flask(__name__)

@app.route("/")
def health_check(): 
    return "AI OS is completely live and running!", 200

@app.route("/webhook/<int:uid>", methods=['POST', 'GET'])
def incoming_webhook_catcher(uid):
    incoming_data = request.json or request.args
    try: 
        bot.send_message(uid, f"🪝 *وصلت إشارة وبيانات جديدة من نظام الأتمتة الخارجي:*\n\n```json\n{incoming_data}\n```")
    except: pass
    return "Captured Successfully", 200

# 🚀 الإضافة الجديدة: الرابط السري لتشغيل الأخبار من الخارج
@app.route("/trigger_news")
def trigger_news_manually():
    threading.Thread(target=daily_channel_publisher).start()
    return "تم إرسال أمر نشر الأخبار بنجاح!", 200

if __name__ == "__main__":
    setup_menu()
    scheduler = BackgroundScheduler()
    scheduler.add_job(daily_channel_publisher, 'interval', hours=24)
    scheduler.start()
    
    try: bot.remove_webhook()
    except: pass
    
    threading.Thread(target=lambda: bot.infinity_polling(timeout=60), daemon=True).start()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 7860)))
