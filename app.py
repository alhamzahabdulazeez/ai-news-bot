# filepath: app.py
"""
Telegram AI OS — The Ultimate Masterpiece (Production Grade)
"""
import logging, os, sys, threading, time, re, io, requests, random
from urllib.parse import quote
from datetime import datetime
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, request
import google.generativeai as genai

# استدعاءات آمنة للمكتبات
try: from gtts import gTTS
except ImportError: gTTS = None
try: import PyPDF2
except ImportError: PyPDF2 = None
try: from youtube_transcript_api import YouTubeTranscriptApi
except ImportError: YouTubeTranscriptApi = None

# إعدادات اللوكات (Logging)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ai-os")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

if not TELEGRAM_TOKEN or not GEMINI_API_KEY:
    log.critical("النظام متوقف: المفاتيح الأساسية (TELEGRAM_TOKEN أو GEMINI_API_KEY) مفقودة.")
    sys.exit(1)

bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
genai.configure(api_key=GEMINI_API_KEY)

# ─────────────────────────────── الاكتشاف التلقائي للنموذج (لمنع خطأ 404 للأبد) ───────────────────────────
# هذه الخوارزمية تبحث في حسابك عن النماذج المتاحة وتختار أفضلها تلقائياً
SELECTED_MODEL_NAME = "gemini-1.5-flash" # خط الرجعة
try:
    available_models = []
    for m in genai.list_models():
        if 'generateContent' in m.supported_generation_methods:
            available_models.append(m.name.replace('models/', ''))
    
    if available_models:
        # نرتب الأولويات لأفضل النماذج المجانية والسريعة
        for pref in ['gemini-1.5-flash', 'gemini-2.0-flash', 'gemini-1.5-pro', 'gemini-1.0-pro', 'gemini-pro']:
            if pref in available_models:
                SELECTED_MODEL_NAME = pref
                break
        else:
            # إذا لم يجد الأسماء المعروفة، يختار أول نموذج صالح تولده جوجل
            SELECTED_MODEL_NAME = available_models[0]
            
    log.info(f"✅ Auto-Selected AI Model: {SELECTED_MODEL_NAME}")
except Exception as e:
    log.error(f"⚠️ Failed to auto-discover models, using fallback: {e}")

llm_model = genai.GenerativeModel(SELECTED_MODEL_NAME)

# إيقاف فلاتر الحماية لضمان عدم توقف الذكاء الاصطناعي عند تحليل أدوات برمجية بأسماء غريبة
SAFETY_SETTINGS = {
    'HARM_CATEGORY_HARASSMENT': 'BLOCK_NONE',
    'HARM_CATEGORY_HATE_SPEECH': 'BLOCK_NONE',
    'HARM_CATEGORY_SEXUALLY_EXPLICIT': 'BLOCK_NONE',
    'HARM_CATEGORY_DANGEROUS_CONTENT': 'BLOCK_NONE'
}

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

# ─────────────────────────────── محرك الذكاء الاصطناعي ───────────────────────────

def ai_chat(system, user, temp=0.3):
    try:
        prompt = f"System: {system}\n\nUser: {user}"
        response = llm_model.generate_content(
            prompt,
            generation_config=genai.types.GenerationConfig(temperature=temp),
            safety_settings=SAFETY_SETTINGS
        )
        return response.text.strip()
    except Exception as e:
        log.error(f"Gemini API Error: {e}")
        return f"⚠️ حدث خطأ في محرك الذكاء الاصطناعي أثناء معالجة الطلب: {str(e)}"

# ─────────────────────────────── الأدوَات والخدمات ─────────────────────────────

def read_web(url):
    try:
        if "youtube.com" in url or "youtu.be" in url:
            if not YouTubeTranscriptApi: return "مكتبة اليوتيوب غير منصبة."
            vid_search = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11}).*', url)
            if not vid_search: return "رابط يوتيوب غير صالح."
            ts = YouTubeTranscriptApi.get_transcript(vid_search.group(1), languages=['ar', 'en'])
            return " ".join([t['text'] for t in ts])[:8000]
        r = requests.get(url, timeout=10)
        return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', r.text))[:8000]
    except Exception as e: 
        log.error(f"Read Web Error: {e}")
        return "⚠️ خطأ في قراءة الرابط."

def search_github(query, limit=5):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"): 
        headers["Authorization"] = f"Bearer {os.environ.get('GITHUB_TOKEN')}"
    try:
        clean_query = query.replace(",", " ").replace(".", "").replace('"', '').replace("keywords:", "").strip()
        r = requests.get(f"https://api.github.com/search/repositories?q={quote(clean_query)}&sort=stars&per_page={limit}", headers=headers, timeout=10)
        r.raise_for_status()
        return r.json().get("items", [])
    except Exception as e:
        log.error(f"GitHub API Error: {e}")
        return []

def tg_dorks(query):
    try:
        r = requests.get(f"https://www.google.com/search?q=site:t.me+{quote(query)}", headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        return list(set(re.findall(r'href="(https://t\.me/[^"]+)"', r.text)))[:5]
    except Exception as e:
        log.error(f"Dorking Error: {e}")
        return []

def semantic_tool_finder(user_problem):
    query = ai_chat("Return strictly 2 or 3 english keywords separated by space for a github search based on the user request. NO intro, NO extra text.", user_problem)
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

# ─────────────────────────────── نظام النشر التلقائي الذكي ──────────────────

def daily_channel_publisher():
    """يسحب أهم 5 أدوات وينشرها كنشرة أخبار شاملة"""
    if not CHAT_ID: 
        log.error("CHAT_ID is missing. Cannot publish news.")
        return "❌ خطأ: لم تقم بإضافة CHAT_ID في إعدادات البيئة."
    try:
        ai_topics = [
            "topic:ai-agent", 
            "topic:llm", 
            "topic:generative-ai", 
            "autonomous-agent", 
            "multi-agent",
            "langchain",
            "crewai"
        ]
        selected_query = random.choice(ai_topics)
        repos = search_github(selected_query, limit=5)
        
        if not repos:
            return "⚠️ لم يتم العثور على أدوات جديدة في مستودعات GitHub حالياً."
            
        tools_info = ""
        for i, repo in enumerate(repos, 1):
            name = repo['name']
            desc = repo.get('description', 'لا يوجد وصف متوفر.')
            url = repo['html_url']
            stars = repo.get('stargazers_count', 0)
            tools_info += f"أداة رقم {i}:\nالاسم: {name}\nالوصف: {desc}\nالنجوم: {stars}\nالرابط: {url}\n\n"
        
        system_instruction = (
            "أنت خبير ذكاء اصطناعي ومبرمج عراقي. اكتب 'نشرة أخبار تقنية شاملة' لقناتك على تليكرام. "
            "المنشور يجب أن يستعرض *جميع* الأدوات في القائمة أدناه، اذكر اسم الأداة وفائدتها ورابطها. "
            "اكتب بلهجة عراقية تقنية وحماسية، استخدم نقاطاً ورموزاً تعبيرية لترتيب المنشور بشكل جميل واحترافي. "
            "تجنب الفصحى المعقدة والمقدمات الطويلة."
        )
        
        msg_content = ai_chat(system_instruction, tools_info, temp=0.7)
        safe_msg = msg_content[:4090]
        bot.send_message(CHAT_ID, safe_msg, parse_mode="Markdown")
        
        log.info(f"Published multiple news successfully. Topic: {selected_query}")
        return f"✅ تم بنجاح صيد ونشر نشرة إخبارية شاملة لـ 5 أدوات! (تصنيف البحث: {selected_query})"
    except Exception as e:
        log.error(f"Publisher Error: {e}")
        return f"❌ فشل نظام الصيد التلقائي: {str(e)}"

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
    except Exception as e:
        log.error(f"Failed to set commands: {e}")

@bot.message_handler(commands=["status"])
def handle_status(msg):
    bot.reply_to(msg, "✅ *حالة البوت: شغال ومستقر!*\n\nالخادم والمهام المجدولة تعمل بكفاءة عالية.")

@bot.message_handler(commands=["fetch"])
def handle_fetch(msg):
    bot.reply_to(msg, "📦 *أداة سحب المشاريع:*\nأرسل لي رابط أي مستودع GitHub وسأقوم بسحب الأكواد.")

@bot.message_handler(commands=["sendnews"])
def handle_sendnews(msg):
    bot.reply_to(msg, "⏳ جاري فحص مستودعات جيت هاب واقتناص أحدث 5 أدوات لبناء النشرة الإخبارية...")
    result = daily_channel_publisher()
    bot.reply_to(msg, result)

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

@bot.message_handler(func=lambda msg: msg.text and "github.com/" in msg.text and not msg.text.startswith("/"))
def handle_github_link(msg):
    bot.reply_to(msg, "⏳ جاري سحب الأكواد وهيكلية المستودع...")
    try:
        match = re.search(r"github\.com/([\w-]+/[\w.-]+)", msg.text)
        if match:
            repo_path = match.group(1)
            gitingest_url = f"https://gitingest.com/raw/{repo_path}"
            r = requests.get(gitingest_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            r.raise_for_status()
            file_stream = io.BytesIO(r.content)
            file_stream.name = f"{repo_path.replace('/', '_')}_source.txt"
            bot.send_document(msg.chat.id, document=file_stream, caption="✅ اكتمل السحب بنجاح! تفضل المشروع.")
        else:
            bot.reply_to(msg, "❌ رابط المستودع غير صالح.")
    except Exception as e:
        log.error(f"Fetch GitHub Error: {e}")
        bot.reply_to(msg, "❌ لم أتمكن من سحب المستودع.")

@bot.message_handler(content_types=['document'])
def handle_incoming_files(msg):
    bot.reply_to(msg, "⏳ جاري تحليل المستند...")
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
        log.error(f"File Parsing Error: {e}")
        bot.reply_to(msg, "⚠️ واجهت مشكلة بقراءة الملف.")

@bot.message_handler(content_types=['text', 'voice'])
def core_message_orchestrator(msg):
    if msg.content_type == 'text' and msg.text.startswith('/'):
        bot.reply_to(msg, "⚠️ عذراً، هذا الأمر غير صحيح.")
        return

    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")
    bot.send_chat_action(msg.chat.id, "typing")
    
    text = ""
    if msg.content_type == 'voice':
        bot.reply_to(msg, "⚠️ عذراً، تحليل الصوت تم إيقافه حالياً لعدم توفر مكتبة معالجة الصوت.")
        return
    else: 
        text = msg.text.strip()

    try:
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
                bot.reply_to(msg, f"🎙️ (مكتبة الصوت غير مفعلة):\n\n{ans}")
            USER_STATE[uid] = "chat"
            
        elif state == "compare":
            urls = re.findall(r'https?://[^\s]+', text)
            if len(urls) >= 2: bot.reply_to(msg, compare_repos(urls[0], urls[1]))
            else: bot.reply_to(msg, "⚠️ يرجى إرسال رابطين لمواقع أو مستودعات جيت هاب لأقارن بينهما.")
            USER_STATE[uid] = "chat"
            
        elif state == "search_tg":
            res = tg_dorks(text)
            bot.reply_to(msg, "🔍 *روابط قنوات تليكرام التي عثرت عليها:*\n\n" + "\n".join(res) if res else "لم أعثر على نتائج.")
            USER_STATE[uid] = "chat"
            
        else:
            if any(keyword in text for keyword in ["أداة", "اريد", "ابحث عن", "أريد أداة", "ابحثلي"]):
                mk = InlineKeyboardMarkup().add(InlineKeyboardButton("🔖 حفظ الأداة", callback_data=f"save_{uid}"))
                bot.reply_to(msg, semantic_tool_finder(text), reply_markup=mk)
            elif "http" in text:
                bot.reply_to(msg, ai_chat("أنت خبير اقتصادي ومستشار أتمتة عراقي، حلل هذا الرابط تجارياً واذكر كيف نستفاد منه لعمل دخل سلبي بلهجة عراقية.", read_web(text)))
            else:
                _add_mem(uid, "user", text)
                ans = ai_chat("أنت مستشار ذكاء اصطناعي وخبير أتمتة عراقي ذكي جداً وصارم. تجيب بلهجة عراقية عملية.", "\n".join([m['content'] for m in _get_mem(uid)]))
                _add_mem(uid, "assistant", ans)
                bot.reply_to(msg, ans)
    except Exception as e:
        log.error(f"Orchestrator Error: {e}")
        bot.reply_to(msg, "⚠️ حدث خطأ داخلي أثناء المعالجة.")

@bot.callback_query_handler(func=lambda c: c.data.startswith("save_"))
def save_tool_to_library(call):
    uid = int(call.data.split("_")[1])
    if uid not in USER_LIBRARY: USER_LIBRARY[uid] = []
    tool_title = call.message.text.split("\n")[0][:40]
    USER_LIBRARY[uid].append(f"- {tool_title} ({datetime.now().strftime('%Y-%m-%d')})")
    bot.answer_callback_query(call.id, "✅ تم حفظ الأداة بنجاح!")

# ─────────────────────── الخادم وتأمين الـ Threads ───────────────────────────

app = Flask(__name__)

@app.route("/")
def health_check(): 
    return "AI OS is completely live and running!", 200

@app.route("/webhook/<int:uid>", methods=['POST', 'GET'])
def incoming_webhook_catcher(uid):
    incoming_data = request.json or request.args
    try: 
        bot.send_message(uid, f"🪝 *وصلت بيانات جديدة:*\n\n```json\n{incoming_data}\n```")
    except Exception as e: log.error(f"Webhook Error: {e}")
    return "Captured Successfully", 200

@app.route("/trigger_news")
def trigger_news_manually():
    threading.Thread(target=daily_channel_publisher, daemon=True).start()
    return "تم إرسال أمر النشر بنجاح!", 200

def start_polling():
    """حماية الـ Polling من التوقف بسبب انقطاع الشبكة"""
    while True:
        try:
            log.info("Starting Telegram polling...")
            bot.infinity_polling(timeout=60, long_polling_timeout=60)
        except Exception as e:
            log.error(f"Polling crashed: {e}. Restarting in 5 seconds...")
            time.sleep(5)

if __name__ == "__main__":
    setup_menu()
    scheduler = BackgroundScheduler()
    scheduler.add_job(daily_channel_publisher, 'interval', hours=24)
    scheduler.start()
    
    try: bot.remove_webhook()
    except Exception as e: log.error(f"Remove webhook error: {e}")
    
    # تشغيل البوت مع نظام الحماية من التوقف
    threading.Thread(target=start_polling, daemon=True).start()
    
    # تشغيل الخادم
    port = int(os.environ.get("PORT", 7860))
    app.run(host="0.0.0.0", port=port)
