# filepath: app.py
"""
Telegram AI OS — Production Grade (Webhook & RSS Proxy Edition)
"""
import logging, os, sys, time, re, io, requests, random
from urllib.parse import quote
from datetime import datetime
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, request
from groq import Groq

# استدعاءات آمنة للمكتبات
try: from gtts import gTTS
except ImportError: gTTS = None
try: import PyPDF2
except ImportError: PyPDF2 = None
try: from youtube_transcript_api import YouTubeTranscriptApi
except ImportError: YouTubeTranscriptApi = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ai-os")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
RENDER_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip()

if not TELEGRAM_TOKEN or not GROQ_API_KEY:
    log.critical("النظام متوقف: المفاتيح الأساسية (TELEGRAM_TOKEN أو GROQ_API_KEY) مفقودة.")
    sys.exit(1)

bot = telebot.TeleBot(TELEGRAM_TOKEN)
groq_client = Groq(api_key=GROQ_API_KEY)

# ─────────────────────────────── الاكتشاف التلقائي لنموذج Groq ───────────────────────────
def get_best_available_model():
    try:
        models = groq_client.models.list().data
        available_ids = [m.id for m in models]
        preferences = [
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
            "llama-3.1-70b-versatile",
            "mixtral-8x7b-32768",
            "gemma2-9b-it"
        ]
        for pref in preferences:
            if pref in available_ids: return pref
        if available_ids: return available_ids[0]
    except Exception as e:
        log.error(f"Failed to fetch models: {e}")
    return "llama-3.3-70b-versatile"

SELECTED_MODEL_NAME = get_best_available_model()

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
        response = groq_client.chat.completions.create(
            model=SELECTED_MODEL_NAME,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=temp,
            max_tokens=2500
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        return f"⚠️ حدث خطأ في محرك الذكاء الاصطناعي: {str(e)}"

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
    except Exception: 
        return "⚠️ خطأ في قراءة الرابط."

def search_github(query, limit=5):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"): headers["Authorization"] = f"Bearer {os.environ.get('GITHUB_TOKEN')}"
    try:
        clean_query = query.replace(",", " ").replace(".", "").replace('"', '').replace("keywords:", "").strip()
        r = requests.get(f"https://api.github.com/search/repositories?q={quote(clean_query)}&sort=stars&per_page={limit}", headers=headers, timeout=10)
        r.raise_for_status()
        return r.json().get("items", [])
    except Exception: return []

def tg_dorks(query):
    try:
        r = requests.get(f"https://www.google.com/search?q=site:t.me+{quote(query)}", headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        return list(set(re.findall(r'href="(https://t.me/[^"]+)"', r.text)))[:5]
    except Exception: return []

def semantic_tool_finder(user_problem):
    query = ai_chat("Return strictly 2 or 3 english keywords separated by space for a github search based on the user request. NO intro, NO extra text.", user_problem)
    repos = search_github(query, 3)
    if not repos: return ai_chat("أنت خبير أدوات ذكاء اصطناعي ومستشار تقني عراقي. اقترح أفضل الحلول المتاحة عالمياً واشرحها بلهجة عراقية عملية.", user_problem)
    info = "\n".join([f"{r['name']}: {r['description']} ({r['html_url']})" for r in repos])
    return ai_chat("أنت مستشار تقني عراقي. اشرح للمستخدم بلهجة عراقية كيف تحل أفضل أداة من هذه القائمة مشكلته بالضبط مع ذكر الرابط.", f"المشكلة: {user_problem}\nالأدوات المتاحة:\n{info}")

def debate_idea(idea):
    sys_prompt = "أنت 3 خبراء (مبرمج عبقري، مسوق محنك، ومستثمر بخيل). تناقشوا حول فكرة المشروع التالية بلهجة عراقية، كل خبير يطرح رأيه الصارم وانتقاده، وفي النهاية اعطني الخلاصة والقرار."
    return ai_chat(sys_prompt, idea, 0.5)

def compare_repos(url1, url2):
    r1, r2 = read_web(url1), read_web(url2)
    return ai_chat("قارن بين هاتين الأداتين من حيث الميزات، العيوب، وسهولة الاستخدام. أعطني رأيك النهائي.", f"أداة أولى: {r1[:3000]}\nأداة ثانية: {r2[:3000]}")

# ─────────────────────────────── نظام النشر التلقائي الذكي والأخبار ──────────────────
def daily_channel_publisher():
    if not CHAT_ID: return "❌ خطأ: لم تقم بإضافة CHAT_ID في إعدادات البيئة."
    try:
        ai_topics = ["topic:ai-agent", "topic:llm", "topic:generative-ai", "langchain", "crewai"]
        selected_query = random.choice(ai_topics)
        repos = search_github(selected_query, limit=5)
        if not repos: return "⚠️ لم يتم العثور على أدوات جديدة."
        tools_info = ""
        for i, repo in enumerate(repos, 1):
            tools_info += f"أداة {i}:\nالاسم: {repo['name']}\nالوصف: {repo.get('description', 'لا يوجد')}\nالرابط: {repo['html_url']}\n\n"
        system_instruction = "أنت خبير ذكاء اصطناعي ومبرمج عراقي. اكتب 'نشرة أخبار تقنية شاملة' لقناتك على تليكرام. المنشور يجب أن يستعرض جميع الأدوات، اذكر اسم الأداة وفائدتها ورابطها. اكتب بلهجة عراقية تقنية وحماسية. استخدم الرموز التعبيرية. ⚠️ ممنوع استخدام علامات النجمة أو الشارحة (Markdown)."
        msg_content = ai_chat(system_instruction, tools_info, temp=0.7)
        bot.send_message(CHAT_ID, msg_content[:4090]) 
        return f"✅ تم بنجاح صيد ونشر نشرة إخبارية لـ 5 أدوات! (التصنيف: {selected_query})"
    except Exception as e: return f"❌ فشل النشر التلقائي: {str(e)}"

# ─────────────────────────────── محرك صيد العروض (معمارية البروكسي الوسيط) ──────────────────
def deals_hunter_publisher():
    if not CHAT_ID: 
        return "❌ CHAT_ID مفقود."
    
    subreddits = ["softwaredeals", "freebies", "AppHookup"]
    selected_sub = random.choice(subreddits)
    
    # تحويل المعمارية: استخدام RSS وتمريره عبر Proxy لتجاوز جدار حماية Reddit وحظر الـ IP
    reddit_rss_url = f"https://www.reddit.com/r/{selected_sub}/new.rss"
    proxy_url = f"https://api.rss2json.com/v1/api.json?rss_url={quote(reddit_rss_url)}"
    
    try:
        response = requests.get(proxy_url, timeout=15)
        response.raise_for_status()
        
        data = response.json()
        if data.get("status") != "ok":
            return "⚠️ فشل جلب البيانات من البروكسي الوسيط."
            
        items = data.get("items", [])
        if not items: 
            return "⚠️ لم يتم العثور على بيانات في Reddit حالياً."
            
        deals_raw_text = ""
        for item in items[:10]:
            title = item.get("title", "")
            link = item.get("link", "")
            deals_raw_text += f"العنوان: {title}\nالرابط: {link}\n\n"
            
        system_instruction = (
            "أنت خبير تقني وصياد صفقات عراقي. استلمت قائمة من العروض. "
            "استخرج **فقط** العروض المجانية الحقيقية أو التخفيضات الممتازة الخاصة بالبرامج، "
            "الذكاء الاصطناعي، والاشتراكات التقنية. تجاهل الإعلانات الكاذبة وأي محتوى غير تقني تماماً. "
            "إذا وجدت عرضاً حقيقياً، اكتب منشوراً تنبيهياً لقناتك بلهجة عراقية صارمة تذكر فيه العرض والرابط. "
            "إذا لم تجد أي عرض تقني مجاني، أجب بكلمة 'NULL' فقط وبدون أي نص إضافي. "
            "⚠️ ممنوع استخدام علامات الماركداون للتنسيق."
        )
        
        filtered_deal_msg = ai_chat(system_instruction, deals_raw_text, temp=0.2)
        
        if filtered_deal_msg.strip() == "NULL": 
            return f"⚠️ لم يتم العثور على عروض تقنية حقيقية اليوم في قسم ({selected_sub})."
            
        bot.send_message(CHAT_ID, filtered_deal_msg[:4090])
        return f"✅ تم صيد ونشر عرض تقني مجاني في القناة بنجاح! ({selected_sub})"
        
    except Exception as e: 
        log.error(f"Deals Hunter Error: {e}")
        return f"❌ فشل محرك صيد العروض: {str(e)}"

# ─────────────────────────────── واجهة التليكرام والقائمة ─────────────────────────────
def setup_menu():
    try:
        bot.set_my_commands([
            BotCommand("start", "🚀 تشغيل النظام"), 
            BotCommand("status", "📊 حالة السيرفر"),
            BotCommand("sendnews", "📤 نشر الأخبار"),
            BotCommand("senddeals", "🎁 البحث عن عروض مجانية"),
            BotCommand("fetch", "📦 سحب مشروع"),
            BotCommand("blueprint", "⚙️ خريطة أتمتة"),
            BotCommand("prompt", "🎯 مهندس الأوامر"), 
            BotCommand("debate", "⚖️ نقاش المستشارين"),
            BotCommand("podcast", "🎙️ بودكاست صوتي"), 
            BotCommand("library", "🔖 مكتبتي"),
            BotCommand("compare", "📊 مقارنة أدوات"), 
            BotCommand("search_tg", "🔍 بحث تليكرام"),
            BotCommand("webhook", "🪝 رابط Webhook"), 
            BotCommand("chat", "💬 دردشة")
        ])
    except Exception: pass

@bot.message_handler(commands=["status"])
def handle_status(msg):
    bot.reply_to(msg, f"✅ حالة البوت: شغال ومستقر (عبر نظام Webhook)!\n\nمحرك الذكاء: {SELECTED_MODEL_NAME}\nمحرك الصفقات: نشط عبر البروكسي")

@bot.message_handler(commands=["fetch"])
def handle_fetch(msg):
    bot.reply_to(msg, "📦 أداة سحب المشاريع:\nأرسل لي رابط أي مستودع GitHub.")

@bot.message_handler(commands=["sendnews"])
def handle_sendnews(msg):
    bot.reply_to(msg, "⏳ جاري فحص GitHub لاقتناص الأدوات...")
    bot.reply_to(msg, daily_channel_publisher())

@bot.message_handler(commands=["senddeals"])
def handle_senddeals(msg):
    bot.reply_to(msg, "⏳ جاري مسح الويب وتفعيل محرك الذكاء لفلترة العروض والاشتراكات المجانية...")
    bot.reply_to(msg, deals_hunter_publisher())

@bot.message_handler(commands=["start", "blueprint", "prompt", "debate", "podcast", "library", "compare", "search_tg", "webhook", "chat"])
def cmd_handler(msg):
    uid = msg.from_user.id
    cmd = msg.text.split('@')[0].replace("/", "")
    USER_STATE[uid] = cmd
    if cmd == "library":
        saved = USER_LIBRARY.get(uid, [])
        bot.reply_to(msg, "🔖 الأدوات المحفوظة:\n\n" + "\n".join(saved) if saved else "مكتبتك فارغة.")
        USER_STATE[uid] = "chat"
    elif cmd == "webhook":
        bot.reply_to(msg, f"🪝 الـ Webhook الخاص بك (لاستقبال البيانات):\n{RENDER_URL}/catch/{uid}")
        USER_STATE[uid] = "chat"
    else:
        bot.reply_to(msg, f"⚙️ تم تفعيل وضع: {cmd.upper()}\nأرسل طلبك الآن.")

@bot.message_handler(func=lambda msg: msg.text and "github.com/" in msg.text and not msg.text.startswith("/"))
def handle_github_link(msg):
    bot.reply_to(msg, "⏳ جاري سحب الأكواد...")
    try:
        match = re.search(r"github\.com/([\w-]+/[\w.-]+)", msg.text)
        if match:
            repo_path = match.group(1)
            gitingest_url = f"https://gitingest.com/raw/{repo_path}"
            r = requests.get(gitingest_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            r.raise_for_status()
            file_stream = io.BytesIO(r.content)
            file_stream.name = f"{repo_path.replace('/', '_')}_source.txt"
            bot.send_document(msg.chat.id, document=file_stream, caption="✅ اكتمل السحب بنجاح!")
        else:
            bot.reply_to(msg, "❌ رابط غير صالح.")
    except Exception: bot.reply_to(msg, "❌ فشل سحب المستودع.")

@bot.message_handler(content_types=['document'])
def handle_incoming_files(msg):
    bot.reply_to(msg, "⏳ جاري التحليل...")
    try:
        file_info = bot.get_file(msg.document.file_id)
        downloaded = bot.download_file(file_info.file_path)
        text = ""
        if msg.document.file_name.endswith(".pdf") and PyPDF2:
            pdf = PyPDF2.PdfReader(io.BytesIO(downloaded))
            text = " ".join([p.extract_text() for p in pdf.pages])
        else:
            text = downloaded.decode('utf-8')
        bot.reply_to(msg, ai_chat("أنت محلل بيانات عراقي، اقرأ ولخص هذا الملف.", text[:8000]))
    except Exception: bot.reply_to(msg, "⚠️ مشكلة بقراءة الملف.")

@bot.message_handler(content_types=['text', 'voice'])
def core_message_orchestrator(msg):
    if msg.content_type == 'text' and msg.text.startswith('/'): return
    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")
    bot.send_chat_action(msg.chat.id, "typing")
    
    if msg.content_type == 'voice':
        bot.reply_to(msg, "⚠️ تحليل الصوت معطل حالياً.")
        return
    text = msg.text.strip()

    try:
        if state == "blueprint":
            md = ai_chat("You are an Automation Architect. Create an incredibly detailed, comprehensive, step-by-step technical blueprint for this idea using n8n or Make.com workflow nodes.", text)
            bot.send_document(msg.chat.id, io.BytesIO(md.encode('utf-8')), visible_file_name="Blueprint.txt")
            USER_STATE[uid] = "chat"
        elif state == "prompt":
            md = ai_chat("You are an expert Prompt Engineer. Convert the user's idea into a professional, advanced English Mega-Prompt optimized for Claude 3.5 Sonnet or GPT-4o.", text)
            bot.send_document(msg.chat.id, io.BytesIO(md.encode('utf-8')), visible_file_name="Prompt.txt")
            USER_STATE[uid] = "chat"
        elif state == "debate":
            bot.reply_to(msg, debate_idea(text))
            USER_STATE[uid] = "chat"
        elif state == "podcast":
            ans = ai_chat("أنت مذيع راديو، لخص النص كبودكاست عراقي قصير.", read_web(text) if "http" in text else text)
            if gTTS:
                tts = gTTS(text=ans, lang='ar')
                bio = io.BytesIO()
                tts.write_to_fp(bio)
                bio.name = 'podcast.ogg'
                bio.seek(0)
                bot.send_voice(msg.chat.id, bio)
            else: 
                bot.reply_to(msg, ans)
            USER_STATE[uid] = "chat"
        elif state == "compare":
            urls = re.findall(r'https?://[^\s]+', text)
            if len(urls) >= 2: bot.reply_to(msg, compare_repos(urls[0], urls[1]))
            else: bot.reply_to(msg, "⚠️ أرسل رابطين.")
            USER_STATE[uid] = "chat"
        elif state == "search_tg":
            res = tg_dorks(text)
            bot.reply_to(msg, "🔍 النتائج:\n\n" + "\n".join(res) if res else "لا يوجد نتائج.")
            USER_STATE[uid] = "chat"
        else:
            if any(k in text for k in ["أداة", "اريد", "ابحث عن"]):
                mk = InlineKeyboardMarkup().add(InlineKeyboardButton("🔖 حفظ", callback_data=f"save_{uid}"))
                bot.reply_to(msg, semantic_tool_finder(text), reply_markup=mk)
            elif "http" in text:
                bot.reply_to(msg, ai_chat("حلل هذا الرابط تجارياً بلهجة عراقية.", read_web(text)))
            else:
                _add_mem(uid, "user", text)
                ans = ai_chat("أنت مستشار ذكي بلهجة عراقية.", "\n".join([m['content'] for m in _get_mem(uid)]))
                _add_mem(uid, "assistant", ans)
                bot.reply_to(msg, ans)
    except Exception: bot.reply_to(msg, "⚠️ خطأ داخلي.")

@bot.callback_query_handler(func=lambda c: c.data.startswith("save_"))
def save_tool_to_library(call):
    uid = int(call.data.split("_")[1])
    if uid not in USER_LIBRARY: USER_LIBRARY[uid] = []
    tool_title = call.message.text.split("\n")[0][:40]
    USER_LIBRARY[uid].append(f"- {tool_title} ({datetime.now().strftime('%Y-%m-%d')})")
    bot.answer_callback_query(call.id, "✅ تم حفظ الأداة!")

# ─────────────────────── الخادم وتأمين الـ Webhook ───────────────────────────
app = Flask(__name__)

@app.route("/")
def health_check(): 
    return "AI OS Webhook is Active!", 200

@app.route("/catch/<int:uid>", methods=['POST', 'GET'])
def incoming_webhook_catcher(uid):
    incoming_data = request.json or request.args
    try: bot.send_message(uid, f"🪝 بيانات جديدة:\n{incoming_data}")
    except Exception: pass
    return "Captured", 200

@app.route(f"/{TELEGRAM_TOKEN}", methods=['POST'])
def telegram_webhook():
    if request.headers.get('content-type') == 'application/json':
        json_string = request.get_data().decode('utf-8')
        update = telebot.types.Update.de_json(json_string)
        bot.process_new_updates([update])
        return "OK", 200
    return "Forbidden", 403

if __name__ == "__main__":
    setup_menu()
    scheduler = BackgroundScheduler()
    scheduler.add_job(daily_channel_publisher, 'interval', hours=24)
    scheduler.add_job(deals_hunter_publisher, 'interval', hours=12)
    scheduler.start()
    
    try:
        bot.remove_webhook()
        time.sleep(1)
        if RENDER_URL:
            bot.set_webhook(url=f"{RENDER_URL}/{TELEGRAM_TOKEN}")
            log.info(f"✅ Webhook setup complete: {RENDER_URL}/{TELEGRAM_TOKEN}")
        else:
            log.error("⚠️ فشل ربط الـ Webhook لأن متغير RENDER_EXTERNAL_URL مفقود.")
    except Exception as e:
        log.error(f"Webhook Error: {e}")
    
    port = int(os.environ.get("PORT", 7860))
    app.run(host="0.0.0.0", port=port)
