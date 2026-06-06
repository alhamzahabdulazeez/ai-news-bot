"""
Telegram AI OS — The Ultimate Masterpiece (Long Polling + 100% FREE AI Deals Only + YouTube Anti-Ban)
"""
import logging, os, sys, threading, time, re, io, requests, random, tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import quote
from datetime import datetime
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from apscheduler.schedulers.background import BackgroundScheduler
from groq import Groq
from downloader import UniversalDownloader

# Import yt-dlp for the anti-ban system
try: import yt_dlp
except ImportError: yt_dlp = None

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

if not TELEGRAM_TOKEN or not GROQ_API_KEY:
    log.critical("النظام متوقف: المفاتيح الأساسية مفقودة.")
    sys.exit(1)

bot = telebot.TeleBot(TELEGRAM_TOKEN)
groq_client = Groq(api_key=GROQ_API_KEY)

# ─────────────────────────────── الاكتشاف التلقائي للنماذج ───────────────────────────
def get_best_available_model():
    try:
        models = groq_client.models.list().data
        available_ids = [m.id for m in models]
        preferences = [
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
            "llama-3.1-70b-versatile",
            "mixtral-8x7b-32768"
        ]
        for pref in preferences:
            if pref in available_ids: return pref
        if available_ids: return available_ids[0]
    except Exception: return "llama-3.3-70b-versatile"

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

# ─────────────────────────────── محركات الذكاء (نص + صوت) ───────────────────────────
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

def transcribe_audio(file_bytes):
    try:
        transcription = groq_client.audio.transcriptions.create(
            file=("voice.ogg", file_bytes),
            model="whisper-large-v3",
            response_format="text",
            language="ar"
        )
        return transcription
    except Exception as e:
        log.error(f"Whisper Error: {e}")
        return None

# ─────────────────────────────── نظام سحب اليوتيوب المضاد للحظر (DeepSeek Anti-Ban) ──────────────────
def _extract_video_id(url: str) -> str:
    patterns = [
        r'(?:youtube\.com/watch\?v=)([^&\n?#]+)',
        r'(?:youtu\.be/)([^?\n]+)',
        r'(?:youtube\.com/embed/)([^?\n]+)',
        r'(?:youtube\.com/shorts/)([^?\n]+)',
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m: return m.group(1)
    if re.fullmatch(r'[A-Za-z0-9_-]{11}', url): return url
    raise ValueError(f"Cannot extract video ID from: {url}")

INVIDIOUS_INSTANCES = [
    "https://invidious.fdn.fr", "https://invidious.snopyta.org", "https://yewtu.be",
    "https://vid.puffyan.us", "https://inv.riverside.rocks", "https://invidious.namazso.eu",
    "https://yt.artemislena.eu", "https://invidious.flokinet.to",
]

def _find_working_invidious() -> Optional[str]:
    random.shuffle(INVIDIOUS_INSTANCES)
    for inst in INVIDIOUS_INSTANCES[:5]:
        try:
            r = requests.get(f"{inst}/api/v1/videos/jNQXAC9IVRw", timeout=3, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200: return inst
        except Exception: continue
    return None

def _download_invidious(video_id: str, out_dir: Path) -> Optional[str]:
    inst = _find_working_invidious()
    if not inst: return None
    try:
        info = requests.get(f"{inst}/api/v1/videos/{video_id}", timeout=10, headers={"User-Agent": "Mozilla/5.0"}).json()
    except Exception as e:
        log.warning(f"Invidious info fetch failed: {e}")
        return None

    adaptive = info.get("adaptiveFormats", []) + info.get("formatStreams", [])
    audio_fmts = [f for f in adaptive if f.get("type", "").startswith("audio/") or
                  "audio" in f.get("typeQualifier", "") or (f.get("container") in ("webm", "m4a", "opus"))]
    if not audio_fmts: return None
    best = max(audio_fmts, key=lambda f: f.get("bitrate", "0").replace("k", ""))
    stream_url = best.get("url")
    if not stream_url: return None

    title = re.sub(r'[<>:"/\\|?*]', '_', info.get("title", "audio"))
    ext = "m4a" if "m4a" in best.get("type", "") else "opus"
    filename = out_dir / f"{video_id}_{title}.{ext}"

    with requests.get(stream_url, stream=True, timeout=120, headers={"User-Agent": "Mozilla/5.0"}) as r:
        r.raise_for_status()
        with open(filename, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192): f.write(chunk)

    if ext in ("opus", "webm"):
        m4a_file = out_dir / f"{video_id}_{title}.m4a"
        os.system(f'ffmpeg -y -i "{filename}" -vn -c:a aac -b:a 128k "{m4a_file}" >/dev/null 2>&1')
        if m4a_file.exists() and m4a_file.stat().st_size > 0:
            os.remove(filename)
            filename = m4a_file
    return str(filename)

COBALT_API = "https://api.cobalt.tools"
def _download_cobalt(url: str, out_dir: Path) -> Optional[str]:
    try:
        headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
        payload = {"url": url, "audioOnly": True, "aFormat": "m4a", "filenameStyle": "basic"}
        resp = requests.post(COBALT_API, json=payload, headers=headers, timeout=15)
        if resp.status_code != 200: return None
        data = resp.json()
        if data.get("status") != "success": return None
        stream_url = data.get("url")
        if not stream_url: return None

        title = data.get("filename", "audio").rsplit(".", 1)[0]
        safe_title = re.sub(r'[<>:"/\\|?*]', '_', title)
        out_path = out_dir / f"{safe_title}.m4a"
        with requests.get(stream_url, stream=True, timeout=120, headers={"User-Agent": "Mozilla/5.0"}) as r:
            r.raise_for_status()
            with open(out_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=8192): f.write(chunk)
        return str(out_path)
    except Exception as e:
        log.warning(f"Cobalt download failed: {e}")
        return None

def _ytdlp_po_token_download(url: str, out_dir: Path) -> Optional[str]:
    po_token = os.environ.get("YT_PO_TOKEN")
    if not po_token:
        log.error("YT_PO_TOKEN not set – cannot use yt-dlp fallback.")
        return None

    ydl_opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "extractor_args": {"youtube": {"po_token": ["web.gvsx+" + po_token], "player_client": ["web", "ios"]}},
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}],
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filepath = ydl.prepare_filename(info)
            candidates = list(out_dir.glob(f"{info['id']}*.m4a"))
            if candidates: return str(candidates[0])
    except Exception as e:
        log.error(f"yt-dlp fallback failed: {e}")
    return None

def download_youtube_audio(url: str, output_path: str = "/app/data") -> str:
    out_dir = Path(output_path)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        vid_id = _extract_video_id(url)
        file_path = _download_invidious(vid_id, out_dir)
        if file_path: return file_path
    except Exception as e: pass

    file_path = _download_cobalt(url, out_dir)
    if file_path: return file_path

    file_path = _ytdlp_po_token_download(url, out_dir)
    if file_path: return file_path

    raise RuntimeError(f"All download strategies failed for: {url}")

# ─────────────────────────────── دوال القراءة والبحث ─────────────────────────────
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
    except Exception: return "⚠️ خطأ في قراءة الرابط."

def search_github(query, limit=5):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"): headers["Authorization"] = f"Bearer {os.environ.get('GITHUB_TOKEN')}"
    try:
        clean_query = query.replace(",", " ").replace(".", "").replace('"', '').replace("keywords:", "").strip()
        r = requests.get(f"https://api.github.com/search/repositories?q={quote(clean_query)}&sort=stars&per_page={limit}", headers=headers, timeout=10)
        r.raise_for_status()
        return r.json().get("items", [])
    except Exception: return []

# ─────────────────────────────── الأخبار ورادار العروض ───────────────────────────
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
        return f"✅ تم صيد ونشر النشرة اليومية! ({selected_query})"
    except Exception as e: return f"❌ فشل النشر: {str(e)}"

def deals_hunter_publisher():
    if not CHAT_ID: return "❌ CHAT_ID مفقود."
    
    subreddits = ["softwaredeals", "AItools", "freebies", "InternetIsBeautiful", "AppHookup"]
    selected_sub = random.choice(subreddits)
    api_url = f"https://api.pullpush.io/reddit/search/submission/?subreddit={selected_sub}&size=20"
    
    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AI-Hunter/6.0"}
        response = requests.get(api_url, headers=headers, timeout=20)
        
        try: data = response.json()
        except ValueError: return f"⚠️ المصدر أرجع بيانات غير مقروءة مؤقتاً."
            
        posts = data.get("data", [])
        if not posts: return f"⚠️ لم يتم العثور على منشورات في ({selected_sub})."
            
        deals_raw_text = ""
        for post in posts:
            deals_raw_text += f"العنوان: {post.get('title', '')}\nالرابط: {post.get('url', '')}\n\n"
            
        if not deals_raw_text.strip(): return "⚠️ لا توجد عروض قابلة للفلترة."

        system_instruction = (
            "أنت صياد صفقات عراقي متشدد جداً. استلمت قائمة من الروابط والمنشورات. "
            "مهمتك الوحيدة: استخراج المشاريع والأدوات التي توفر **(خدمات ذكاء اصطناعي AI) مجانية بالكامل 100% فقط**. "
            "⚠️ الممنوعات المطلقة (تجاهلها فوراً): "
            "1. أي تخفيض أو خصم على السعر (نريد المجاني فقط). "
            "2. النقاشات، الأخبار، المقالات، والأسئلة. "
            "3. الفيديوهات، الكورسات، أو دورات الماجستير. "
            "4. أي برنامج لا يعتمد على الذكاء الاصطناعي بشكل أساسي. "
            "إذا لم تجد أداة أو موقع ذكاء اصطناعي (مجاني 100%)، توقف فوراً وأجب بكلمة 'NULL' فقط. "
            "أما إذا وجدت عرضاً حقيقياً، اكتب تنبيهاً لقناتك بلهجة عراقية يحتوي على: اسم الأداة، شرح مبسط جداً لفائدتها، والرابط. "
            "⚠️ ممنوع استخدام علامات الماركداون للتنسيق."
        )
        
        filtered_deal_msg = ai_chat(system_instruction, deals_raw_text, temp=0.0) 
        
        if filtered_deal_msg.strip() == "NULL": 
            return f"⚠️ تم مسح ({selected_sub}) ولم أجد أدوات (AI) مجانية بالكامل اليوم. سأستمر بالبحث لاحقاً."
            
        bot.send_message(CHAT_ID, filtered_deal_msg[:4090])
        return f"✅ تم صيد ونشر أداة (AI) مجانية بالكامل! ({selected_sub})"
        
    except Exception as e: return f"❌ خطأ داخلي أثناء صيد العروض: {str(e)}"

# ─────────────────────────────── واجهة التليكرام والقائمة ─────────────────────────────
def setup_menu():
    try:
        bot.set_my_commands([
            BotCommand("start", "🚀 تشغيل النظام"), 
            BotCommand("status", "📊 حالة السيرفر"),
            BotCommand("dl", "📥 وضع التحميل"),
            BotCommand("sendnews", "📤 نشر الأدوات الجديدة"),
            BotCommand("senddeals", "🎁 صيد عروض مجانية 100%"),
            BotCommand("build", "🏗️ وضع هندسة المشاريع"),
            BotCommand("fetch", "📦 سحب كود مشروع"),
            BotCommand("prompt", "🎯 مهندس الأوامر"), 
            BotCommand("library", "🔖 مكتبتي"),
            BotCommand("webhook", "🪝 رابط Webhook"), 
            BotCommand("chat", "💬 وضع الدردشة العادية")
        ])
    except Exception: pass

@bot.message_handler(commands=["status", "fetch", "sendnews", "senddeals"])
def fast_commands(msg):
    cmd = msg.text.split('@')[0].replace("/", "")
    if cmd == "status":
        bot.reply_to(msg, f"✅ حالة البوت: شغال ومستقر (VPS Long Polling)\nمحرك الذكاء: {SELECTED_MODEL_NAME}\nالمستمع الصوتي: نشط 🎙️\nمهندس المشاريع: نشط 🏗️")
    elif cmd == "fetch": bot.reply_to(msg, "📦 أرسل لي رابط أي مستودع GitHub لسحبه.")
    elif cmd == "sendnews":
        bot.reply_to(msg, "⏳ جاري فحص GitHub لاقتناص الأدوات...")
        bot.reply_to(msg, daily_channel_publisher())
    elif cmd == "senddeals":
        bot.reply_to(msg, "⏳ جاري مسح الويب لفلترة الأدوات والاشتراكات المجانية بالكامل 100%...")
        bot.reply_to(msg, deals_hunter_publisher())

@bot.message_handler(commands=["start", "build", "prompt", "library", "webhook", "chat", "dl"])
def cmd_handler(msg):
    uid = msg.from_user.id
    cmd = msg.text.split('@')[0].replace("/", "")
    USER_STATE[uid] = cmd
    
    if cmd == "library":
        saved = USER_LIBRARY.get(uid, [])
        bot.reply_to(msg, "🔖 الأدوات المحفوظة:\n\n" + "\n".join(saved) if saved else "مكتبتك فارغة.")
        USER_STATE[uid] = "chat"
    elif cmd == "webhook":
        bot.reply_to(msg, "🪝 ميزة الـ Webhook معطلة حالياً. النظام يعمل بكفاءة بدونها.")
        USER_STATE[uid] = "chat"
    elif cmd == "build":
        bot.reply_to(msg, "🏗️ **وضع هندسة المشاريع:**\nاكتبلي فكرة مشروعك (أو دز بصمة)، وراح انطيك التقنيات المناسبة، خطة عمل، وطريقة الربح منه!")
    elif cmd == "dl":
        bot.reply_to(msg, "📥 **تم تفعيل وضع التحميل:**\nدزلي هسه أي رابط (يوتيوب، انستا، الخ..) وراح اسحبه الك مباشرة.\n(إذا تريد تلغي التحميل، اضغط /chat).")
    elif cmd == "start":
        bot.reply_to(msg, "🚀 أهلاً بك! النظام يعمل بصورة صحيحة ومستعد لتلقي الأوامر.")
        USER_STATE[uid] = "chat"
    elif cmd == "chat":
        bot.reply_to(msg, "💬 **تم تفعيل وضع الدردشة الذكية:**\nتفضل اسألني أي شي أو دزلي بصمة صوت.")
    else:
        bot.reply_to(msg, f"⚙️ تم تفعيل وضع: {cmd.upper()}\nأرسل طلبك الآن.")

@bot.message_handler(content_types=['document'])
def handle_incoming_files(msg):
    bot.reply_to(msg, "⏳ جاري قراءة الملف بعمق (Deep Research)...")
    try:
        file_info = bot.get_file(msg.document.file_id)
        downloaded = bot.download_file(file_info.file_path)
        text = ""
        if msg.document.file_name.endswith(".pdf") and PyPDF2:
            pdf = PyPDF2.PdfReader(io.BytesIO(downloaded))
            text = " ".join([p.extract_text() for p in pdf.pages])
        else:
            text = downloaded.decode('utf-8')
            
        sys_prompt = "أنت باحث ذكي. اقرأ هذا المستند بعمق واستخرج: 1. الخلاصة المفيدة. 2. النقاط القابلة للتطبيق العملي (كيف أستفيد منه الآن)."
        bot.reply_to(msg, ai_chat(sys_prompt, text[:15000]))
    except Exception: bot.reply_to(msg, "⚠️ مشكلة بقراءة الملف.")

@bot.message_handler(content_types=['text', 'voice'])
def core_message_orchestrator(msg):
    if msg.content_type == 'text' and msg.text.startswith('/'): return
    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")
    
    try: bot.send_chat_action(msg.chat.id, "typing")
    except Exception: pass
    
    text = ""
    if msg.content_type == 'voice':
        bot.reply_to(msg, "🎙️ جاري الاستماع وتحويل بصمتك إلى نص...")
        try:
            file_info = bot.get_file(msg.voice.file_id)
            downloaded = bot.download_file(file_info.file_path)
            voice_text = transcribe_audio(downloaded)
            if not voice_text: raise Exception("Whisper Failed")
            text = voice_text
            bot.reply_to(msg, f"📝 **سمعتك تكول:**\n{text}\n\n⏳ جاري تنفيذ الطلب...")
        except Exception:
            bot.reply_to(msg, "⚠️ عذراً، فشل تحويل الصوت لنص.")
            return
    else:
        text = msg.text.strip()

    try:
        if state == "dl":
            if not text.startswith("http"):
                bot.reply_to(msg, "⚠️ هذا مو رابط صحيح. دزلي رابط شغال، أو اضغط /chat حتى نلغي التحميل ونرجع نسولف.")
                return
                
            bot.reply_to(msg, "⏳ جاري التحليل والتحميل بوضع (تخطي الحظر)...")
            try:
                # التحقق إذا كان الرابط يوتيوب
                if any(x in text for x in ["youtube.com", "youtu.be"]):
                    audio_path = download_youtube_audio(text)
                    with open(audio_path, 'rb') as f:
                        bot.send_audio(CHAT_ID, f, caption="✅ تم تحميل الصوت بتخطي الحظر.")
                    os.remove(audio_path)
                    bot.reply_to(msg, "✅ تم رفع الملف لقناتك بنجاح.")
                else:
                    # الروابط الأخرى (غير اليوتيوب) تشتغل عبر UniversalDownloader
                    dl_engine = UniversalDownloader()
                    result = dl_engine.download_media(text)
                    
                    if result["type"] == "direct":
                        with open(result["path"], 'rb') as f:
                            bot.send_document(CHAT_ID, f, caption=f"✅ تم التحميل المباشر:\n{result['title']}")
                        os.remove(result["path"])
                        bot.reply_to(msg, "✅ تم رفع الملف لقناتك بنجاح.")
                    elif result["type"] == "link":
                        msg_text = f"📦 **ملف ضخم (تجاوز 50MB)**\n\n📌 الاسم: {result['title']}\n🔗 رابط التحميل السريع:\n{result['url']}"
                        bot.send_message(CHAT_ID, msg_text)
                        bot.reply_to(msg, "✅ الملف كبير، رفعتلك رابط التحميل المباشر بقناتك.")
            except Exception as e:
                bot.reply_to(msg, f"❌ فشل التحميل: {str(e)}")
            
            USER_STATE[uid] = "chat"

        elif state == "build":
            sys_prompt = "أنت مهندس برمجيات وخبير استراتيجي عراقي. طرح المستخدم فكرة مشروع. أعطه تقريراً عملياً يحتوي على: 1. التقنيات المجانية والأنسب (Tech Stack). 2. خطة تنفيذ من 3 إلى 5 خطوات واضحة. 3. استراتيجية ذكية للربح."
            bot.reply_to(msg, ai_chat(sys_prompt, text, 0.4))
            USER_STATE[uid] = "chat"
            
        elif state == "prompt":
            md = ai_chat("You are an expert Prompt Engineer. Convert the user's idea into a professional, advanced English Mega-Prompt optimized for Claude 3.5 Sonnet or GPT-4o.", text)
            bot.send_document(msg.chat.id, io.BytesIO(md.encode('utf-8')), visible_file_name="Prompt.txt")
            USER_STATE[uid] = "chat"
            
        else:
            if "github.com/" in text:
                bot.reply_to(msg, "⏳ جاري سحب الأكواد وتحليلها كخبير...")
                try:
                    match = re.search(r"github\.com/([\w-]+/[\w.-]+)", text)
                    if match:
                        repo_path = match.group(1)
                        gitingest_url = f"https://gitingest.com/raw/{repo_path}"
                        r = requests.get(gitingest_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
                        r.raise_for_status()
                        
                        code_content = r.text[:12000]
                        sys_prompt = "أنت مبرمج خبير. لخص هذا المستودع، اشرح فائدته، وكيف يمكنني استخدامه عملياً في مشاريعي خطوة بخطوة."
                        analysis = ai_chat(sys_prompt, code_content)
                        
                        file_stream = io.BytesIO(r.content)
                        file_stream.name = f"{repo_path.replace('/', '_')}_source.txt"
                        bot.send_document(msg.chat.id, document=file_stream, caption=f"✅ اكتمل السحب!\n\n💡 **تحليل سريع للمشروع:**\n{analysis[:800]}")
                    else: bot.reply_to(msg, "❌ رابط غير صالح.")
                except Exception: bot.reply_to(msg, "❌ فشل سحب وتحليل المستودع.")
            
            elif "http" in text and not any(k in text for k in ["أداة", "اريد", "ابحث عن"]):
                sys_prompt = "أنت محلل تقني. اقرأ هذا الرابط واستخرج أهم الأفكار منه وكيف أستفيد منه عملياً بمشاريعي."
                bot.reply_to(msg, ai_chat(sys_prompt, read_web(text)))
                
            elif any(k in text for k in ["أداة", "اريد", "ابحث عن", "شنو افضل"]):
                sys_prompt = "أنت مستشار تقني عراقي. اقترح أفضل أدوات الذكاء الاصطناعي لحل هذه المشكلة واشرحها باختصار."
                mk = InlineKeyboardMarkup().add(InlineKeyboardButton("🔖 حفظ النتيجة بمكتبتي", callback_data=f"save_{uid}"))
                bot.reply_to(msg, ai_chat(sys_prompt, text), reply_markup=mk)
                
            else:
                _add_mem(uid, "user", text)
                ans = ai_chat("أنت مساعد شخصي تقني ذكي وعملي بلهجة عراقية. تجيب على الأسئلة وتساعد في بناء المشاريع.", "\n".join([m['content'] for m in _get_mem(uid)]))
                _add_mem(uid, "assistant", ans)
                bot.reply_to(msg, ans)
    except Exception: bot.reply_to(msg, "⚠️ خطأ داخلي.")

@bot.callback_query_handler(func=lambda c: c.data.startswith("save_"))
def save_tool_to_library(call):
    uid = int(call.data.split("_")[1])
    if uid not in USER_LIBRARY: USER_LIBRARY[uid] = []
    tool_title = call.message.text.split("\n")[0][:40]
    USER_LIBRARY[uid].append(f"- {tool_title} ({datetime.now().strftime('%Y-%m-%d')})")
    bot.answer_callback_query(call.id, "✅ تم الحفظ في مكتبتك!")

# ─────────────────────── محرك التشغيل الرئيسي ───────────────────────────
if __name__ == "__main__":
    setup_menu()
    
    scheduler = BackgroundScheduler()
    scheduler.add_job(daily_channel_publisher, 'interval', hours=24)
    scheduler.add_job(deals_hunter_publisher, 'interval', hours=12)
    scheduler.start()
    
    try:
        bot.remove_webhook()
        time.sleep(1)
        log.info("✅ System Online: Long Polling Engine Started...")
        bot.infinity_polling(timeout=10, long_polling_timeout=5)
    except Exception as e:
        log.error(f"❌ System Crash: {e}")
