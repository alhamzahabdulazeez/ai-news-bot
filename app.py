"""
Telegram AI OS — The Ultimate Masterpiece (Long Polling + 100% FREE AI Deals Only + YouTube Anti-Ban)
"""
import logging
import os
import sys
import threading
import time
import re
import io
import requests
import random
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import quote
from datetime import datetime

import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from apscheduler.schedulers.background import BackgroundScheduler
from groq import Groq
from downloader import UniversalDownloader

# yt-dlp import (only used as last resort)
try:
    import yt_dlp
except ImportError:
    yt_dlp = None

# Optional libraries
try:
    from gtts import gTTS
except ImportError:
    gTTS = None
try:
    import PyPDF2
except ImportError:
    PyPDF2 = None
try:
    from youtube_transcript_api import YouTubeTranscriptApi
except ImportError:
    YouTubeTranscriptApi = None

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

# ─────────────── نموذج الذكاء الإفتراضي ───────────────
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
            if pref in available_ids:
                return pref
        if available_ids:
            return available_ids[0]
    except Exception:
        return "llama-3.3-70b-versatile"

SELECTED_MODEL_NAME = get_best_available_model()

USER_MEMORY = {}
USER_STATE = {}
USER_LIBRARY = {}

def _get_mem(uid):
    if uid not in USER_MEMORY:
        USER_MEMORY[uid] = []
    return USER_MEMORY[uid]

def _add_mem(uid, role, content):
    m = _get_mem(uid)
    m.append({"role": role, "content": content})
    if len(m) > 12:
        m.pop(0)

# ─────────────── محركات الذكاء (نص + صوت) ───────────────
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

# ─────────────── استخراج ID فيديو يوتيوب ───────────────
def _extract_video_id(url: str) -> str:
    patterns = [
        r'(?:youtube\.com/watch\?v=)([^&\n?#]+)',
        r'(?:youtu\.be/)([^?\n]+)',
        r'(?:youtube\.com/embed/)([^?\n]+)',
        r'(?:youtube\.com/shorts/)([^?\n]+)',
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    if re.fullmatch(r'[A-Za-z0-9_-]{11}', url):
        return url
    raise ValueError(f"Cannot extract video ID from: {url}")

def is_youtube_url(url: str) -> bool:
    try:
        _extract_video_id(url)
        return True
    except ValueError:
        return False
# ─────────────── نظام التحميل المضاد للحظر (Piped → Cobalt → Invidious → yt‑dlp android) ───────────────
PIPED_INSTANCES = [
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.tokhmi.xyz",
    "https://pipedapi.moomoo.me",
    "https://pipedapi.syncpundit.io",
    "https://pipedapi.lunar.icu",
]

def _download_piped(video_id: str, out_dir: Path) -> Optional[str]:
    random.shuffle(PIPED_INSTANCES)
    for instance in PIPED_INSTANCES[:4]:
        try:
            api_url = f"{instance}/streams/{video_id}"
            resp = requests.get(api_url, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code != 200:
                continue
            data = resp.json()
            audio_streams = data.get("audioStreams", [])
            if not audio_streams:
                continue
            best = max(audio_streams, key=lambda x: x.get("bitrate", 0) if isinstance(x.get("bitrate"), (int, float)) else 0)
            stream_url = best.get("url")
            if not stream_url:
                continue
            title = re.sub(r'[<>:"/\\|?*]', '_', data.get("title", "audio"))
            ext = best.get("format", "m4a")
            if ext not in ("m4a", "webm", "opus", "mp3", "aac"):
                ext = "m4a"
            filename = out_dir / f"{video_id}_{title}.{ext}"
            with requests.get(stream_url, stream=True, timeout=120, headers={"User-Agent": "Mozilla/5.0"}) as r:
                r.raise_for_status()
                with open(filename, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192):
                        f.write(chunk)
            # convert to m4a if needed
            if ext in ("opus", "webm"):
                m4a_file = out_dir / f"{video_id}_{title}.m4a"
                os.system(f'ffmpeg -y -i "{filename}" -vn -c:a aac -b:a 128k "{m4a_file}" >/dev/null 2>&1')
                if m4a_file.exists() and m4a_file.stat().st_size > 0:
                    os.remove(filename)
                    filename = m4a_file
            return str(filename)
        except Exception as e:
            log.warning(f"Piped download failed for {instance}: {e}")
            continue
    return None

COBALT_INSTANCES = [
    "https://api.cobalt.tools",
    "https://co.wuk.sh/api/json",
]

def _download_cobalt(url: str, out_dir: Path) -> Optional[str]:
    for api_base in COBALT_INSTANCES:
        try:
            headers = {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "X-Requested-With": "XMLHttpRequest",
            }
            for aformat in ("mp3", "m4a"):
                payload = {
                    "url": url,
                    "aFormat": aformat,
                    "filenameStyle": "basic",
                }
                resp = requests.post(api_base, json=payload, headers=headers, timeout=15)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                if data.get("status") != "success":
                    continue
                stream_url = data.get("url")
                if not stream_url:
                    continue
                title = data.get("filename", "audio").rsplit(".", 1)[0]
                safe_title = re.sub(r'[<>:"/\\|?*]', '_', title)
                out_path = out_dir / f"{safe_title}.{aformat}"
                with requests.get(stream_url, stream=True, timeout=120, headers={"User-Agent": "Mozilla/5.0"}) as r:
                    r.raise_for_status()
                    with open(out_path, "wb") as f:
                        for chunk in r.iter_content(chunk_size=8192):
                            f.write(chunk)
                return str(out_path)
        except Exception as e:
            log.warning(f"Cobalt download failed for {api_base}: {e}")
            continue
    return None

INVIDIOUS_INSTANCES = [
    "https://inv.nadeko.net",
    "https://iv.ggtyler.dev",
    "https://invidious.lunar.icu",
    "https://yt.artemislena.eu",
    "https://vid.puffyan.us",
    "https://invidious.snopyta.org",
    "https://invidious.fdn.fr",
    "https://invidious.flokinet.to",
]

def _download_invidious(video_id: str, out_dir: Path) -> Optional[str]:
    random.shuffle(INVIDIOUS_INSTANCES)
    for inst in INVIDIOUS_INSTANCES[:5]:
        try:
            info = requests.get(f"{inst}/api/v1/videos/{video_id}", timeout=10,
                                headers={"User-Agent": "Mozilla/5.0"}).json()
            adaptive = info.get("adaptiveFormats", []) + info.get("formatStreams", [])
            audio_fmts = [f for f in adaptive if f.get("type", "").startswith("audio/") or
                          "audio" in f.get("typeQualifier", "") or (f.get("container") in ("webm", "m4a", "opus"))]
            if not audio_fmts:
                continue
            best = max(audio_fmts, key=lambda f: f.get("bitrate", "0").replace("k", ""))
            stream_url = best.get("url")
            if not stream_url:
                continue
            title = re.sub(r'[<>:"/\\|?*]', '_', info.get("title", "audio"))
            ext = "m4a" if "m4a" in best.get("type", "") else "opus"
            filename = out_dir / f"{video_id}_{title}.{ext}"
            with requests.get(stream_url, stream=True, timeout=120, headers={"User-Agent": "Mozilla/5.0"}) as r:
                r.raise_for_status()
                with open(filename, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192):
                        f.write(chunk)
            if ext in ("opus", "webm"):
                m4a_file = out_dir / f"{video_id}_{title}.m4a"
                os.system(f'ffmpeg -y -i "{filename}" -vn -c:a aac -b:a 128k "{m4a_file}" >/dev/null 2>&1')
                if m4a_file.exists() and m4a_file.stat().st_size > 0:
                    os.remove(filename)
                    filename = m4a_file
            return str(filename)
        except Exception as e:
            log.warning(f"Invidious {inst} failed: {e}")
            continue
    return None

def _ytdlp_android_fallback(url: str, out_dir: Path) -> Optional[str]:
    if not yt_dlp:
        return None
    ydl_opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "geo_bypass": True,
        "extractor_args": {"youtube": {"player_client": ["android"]}},
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}],
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filepath = ydl.prepare_filename(info)
            candidates = list(out_dir.glob(f"{info['id']}*.m4a"))
            if candidates:
                return str(candidates[0])
    except Exception as e:
        log.error(f"yt-dlp android fallback failed: {e}")
    return None

def download_youtube_audio(url: str, output_path: str = "/app/data") -> str:
    out_dir = Path(output_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    video_id = _extract_video_id(url)

    path = _download_piped(video_id, out_dir)
    if path:
        log.info("Downloaded via Piped")
        return path

    path = _download_cobalt(url, out_dir)
    if path:
        log.info("Downloaded via Cobalt")
        return path

    path = _download_invidious(video_id, out_dir)
    if path:
        log.info("Downloaded via Invidious")
        return path

    path = _ytdlp_android_fallback(url, out_dir)
    if path:
        log.info("Downloaded via yt-dlp android")
        return path

    raise RuntimeError(f"All download strategies failed for: {url}")

# ─────────────── دوال القراءة والبحث ───────────────
def read_web(url):
    try:
        if is_youtube_url(url):
            try:
                audio_path = download_youtube_audio(url)
                with open(audio_path, "rb") as f:
                    audio_bytes = f.read()
                os.remove(audio_path)
                transcript = transcribe_audio(audio_bytes)
                if transcript:
                    return transcript[:8000]
                else:
                    return "⚠️ فشل تحويل صوت الفيديو إلى نص."
            except Exception as e:
                log.error(f"YouTube read_web failed: {e}")
                return f"⚠️ خطأ أثناء معالجة فيديو يوتيوب: {str(e)}"
        else:
            r = requests.get(url, timeout=10)
            return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', r.text))[:8000]
    except Exception:
        return "⚠️ خطأ في قراءة الرابط."

def search_github(query, limit=5):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ.get('GITHUB_TOKEN')}"
    try:
        clean_query = query.replace(",", " ").replace(".", "").replace('"', '').replace("keywords:", "").strip()
        r = requests.get(
            f"https://api.github.com/search/repositories?q={quote(clean_query)}&sort=stars&per_page={limit}",
            headers=headers,
            timeout=10
        )
        r.raise_for_status()
        return r.json().get("items", [])
    except Exception:
        return []
# ─────────────── جدولة النشرات اليومية ───────────────
def daily_channel_publisher():
    if not CHAT_ID:
        return "❌ خطأ: لم تقم بإضافة CHAT_ID في إعدادات البيئة."
    try:
        ai_topics = ["topic:ai-agent", "topic:llm", "topic:generative-ai", "langchain", "crewai"]
        selected_query = random.choice(ai_topics)
        repos = search_github(selected_query, limit=5)
        if not repos:
            return "⚠️ لم يتم العثور على أدوات جديدة."
        tools_info = ""
        for i, repo in enumerate(repos, 1):
            tools_info += f"أداة {i}:\nالاسم: {repo['name']}\nالوصف: {repo.get('description', 'لا يوجد')}\nالرابط: {repo['html_url']}\n\n"
        system_instruction = (
            "أنت خبير ذكاء اصطناعي ومبرمج عراقي. اكتب 'نشرة أخبار تقنية شاملة' لقناتك على تليكرام. "
            "المنشور يجب أن يستعرض جميع الأدوات، اذكر اسم الأداة وفائدتها ورابطها. اكتب بلهجة عراقية تقنية وحماسية. "
            "استخدم الرموز التعبيرية. ⚠️ ممنوع استخدام علامات النجمة أو الشارحة (Markdown)."
        )
        msg_content = ai_chat(system_instruction, tools_info, temp=0.7)
        bot.send_message(CHAT_ID, msg_content[:4090])
        return f"✅ تم صيد ونشر النشرة اليومية! ({selected_query})"
    except Exception as e:
        return f"❌ فشل النشر: {str(e)}"

def deals_hunter_publisher():
    if not CHAT_ID:
        return "❌ CHAT_ID مفقود."
    subreddits = ["softwaredeals", "AItools", "freebies", "InternetIsBeautiful", "AppHookup"]
    selected_sub = random.choice(subreddits)
    api_url = f"https://api.pullpush.io/reddit/search/submission/?subreddit={selected_sub}&size=20"
    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AI-Hunter/6.0"}
        response = requests.get(api_url, headers=headers, timeout=20)
        try:
            data = response.json()
        except ValueError:
            return f"⚠️ المصدر أرجع بيانات غير مقروءة مؤقتاً."
        posts = data.get("data", [])
        if not posts:
            return f"⚠️ لم يتم العثور على منشورات في ({selected_sub})."
        deals_raw_text = ""
        for post in posts:
            deals_raw_text += f"العنوان: {post.get('title', '')}\nالرابط: {post.get('url', '')}\n\n"
        if not deals_raw_text.strip():
            return "⚠️ لا توجد عروض قابلة للفلترة."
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
    except Exception as e:
        return f"❌ خطأ داخلي أثناء صيد العروض: {str(e)}"

# ─────────────── واجهة التليكرام والقائمة ───────────────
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
    except Exception:
        pass

@bot.message_handler(commands=["status", "fetch", "sendnews", "senddeals"])
def fast_commands(msg):
    cmd = msg.text.split('@')[0].replace("/", "")
    if cmd == "status":
        bot.reply_to(msg, f"✅ حالة البوت: شغال ومستقر (VPS Long Polling)\nمحرك الذكاء: {SELECTED_MODEL_NAME}\nالمستمع الصوتي: نشط 🎙️\nمهندس المشاريع: نشط 🏗️")
    elif cmd == "fetch":
        bot.reply_to(msg, "📦 أرسل لي رابط أي مستودع GitHub لسحبه.")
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
        if saved:
            bot.reply_to(msg, "🔖 الأدوات المحفوظة:\n\n" + "\n".join(saved))
        else:
            bot.reply_to(msg, "مكتبتك فارغة.")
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
    elif cmd == "prompt":
        bot.reply_to(msg, "🎯 **وضع مهندس الأوامر:**\nأرسل لي الآن الفكرة أو النص الذي تريد تحويله إلى أمر (Prompt) احترافي ودقيق.")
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
            text = " ".join([p.extract_text() for p in pdf.pages if p.extract_text()])
        else:
            text = downloaded.decode('utf-8')
        sys_prompt = "أنت باحث ذكي. اقرأ هذا المستند بعمق واستخرج: 1. الخلاصة المفيدة. 2. النقاط القابلة للتطبيق العملي (كيف أستفيد منه الآن)."
        bot.reply_to(msg, ai_chat(sys_prompt, text[:15000]))
    except Exception:
        bot.reply_to(msg, "⚠️ مشكلة بقراءة الملف.")

@bot.message_handler(content_types=['text', 'voice'])
def core_message_orchestrator(msg):
    if msg.content_type == 'text' and msg.text.startswith('/'):
        return
    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")

    try:
        bot.send_chat_action(msg.chat.id, "typing")
    except Exception:
        pass

    text = ""
    if msg.content_type == 'voice':
        bot.reply_to(msg, "🎙️ جاري الاستماع وتحويل بصمتك إلى نص...")
        try:
            file_info = bot.get_file(msg.voice.file_id)
            downloaded = bot.download_file(file_info.file_path)
            voice_text = transcribe_audio(downloaded)
            if not voice_text:
                raise Exception("Whisper Failed")
            text = voice_text
            bot.reply_to(msg, f"📝 **سمعتك تكول:**\n{text}\n\n⏳ جاري تنفيذ الطلب...")
        except Exception:
            bot.reply_to(msg, "⚠️ عذراً، فشل تحويل الصوت لنص.")
            return
    else:
        text = msg.text.strip()

    # ═══════ أوضاع مختلفة ═══════
    if state == "dl":
        if not text.startswith("http"):
            bot.reply_to(msg, "⚠️ هذا مو رابط صحيح. دزلي رابط شغال، أو اضغط /chat حتى نلغي التحميل ونرجع نسولف.")
            return
        bot.reply_to(msg, "⏳ جاري التحليل والتحميل بوضع (تخطي الحظر)...")
        if is_youtube_url(text):
            try:
                audio_path = download_youtube_audio(text)
                with open(audio_path, 'rb') as f:
                    bot.send_audio(CHAT_ID, f, caption="✅ تم تحميل الصوت بتخطي الحظر.")
                os.remove(audio_path)
                bot.reply_to(msg, "✅ تم رفع الملف لقناتك بنجاح.")
            except Exception as e:
                bot.reply_to(msg, f"❌ فشل تحميل اليوتيوب: {str(e)}")
        else:
            try:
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

    elif state == "build":
        if not text:
            bot.reply_to(msg, "⚠️ أرسل فكرة مشروعك لو سمحت.")
            return
        system_prompt = (
            "أنت مهندس برمجيات ومستشار تقني عراقي. سأعطيك فكرة مشروع، وأريد منك:\n"
            "1. تلخيص الفكرة بجملتين.\n"
            "2. التقنيات والأدوات المقترحة (مع ذكر السبب).\n"
            "3. خطة عمل خطوة بخطوة (من الصفر حتى الإطلاق).\n"
            "4. طرق الربح الممكنة.\n"
            "اكتب كل شيء بلهجة عراقية محترفة ومشوقة، مع رموز تعبيرية مناسبة. ⚠️ ممنوع استخدام علامات الماركداون."
        )
        reply = ai_chat(system_prompt, text, temp=0.5)
        bot.reply_to(msg, reply)

    elif state == "prompt":
        if not text:
            bot.reply_to(msg, "⚠️ أرسل النص أو الفكرة التي تريد تحويلها إلى Prompt.")
            return
        system_prompt = (
            "أنت مهندس أوامر (Prompt Engineer) محترف. سأعطيك وصفاً غامضاً أو فكرة، وأريدك أن تحولها إلى أمر (Prompt) دقيق وواضح جداً يمكن استخدامه مع نماذج الذكاء الاصطناعي مباشرة. "
            "الـ Prompt يجب أن يحتوي على:\n"
            "- تحديد دور النموذج.\n"
            "- المهمة المطلوبة بالتفصيل.\n"
            "- التنسيق المطلوب.\n"
            "- القيود (إن وجدت).\n"
            "اكتبه باللغة العربية الفصحى أو الإنجليزية حسب الحاجة، مع شرح بسيط عن كيفية استخدامه. ⚠️ ممنوع الماركداون."
        )
        reply = ai_chat(system_prompt, text, temp=0.4)
        bot.reply_to(msg, reply)

    elif state == "fetch":
        if not text.startswith("http"):
            bot.reply_to(msg, "⚠️ أرسل رابط مستودع GitHub (مثل https://github.com/user/repo).")
            return
        zip_url = text.rstrip('/') + "/archive/refs/heads/main.zip"
        bot.reply_to(msg, f"📦 رابط تحميل المستودع بصيغة ZIP:\n{zip_url}\n\n(إذا كان الفرع الرئيسي اسمه main)")

    else:  # chat (الحالة الافتراضية)
        if not text:
            bot.reply_to(msg, "⚠️ لم أستطع فهم الرسالة.")
            return
        _add_mem(uid, "user", text)
        history = _get_mem(uid)
        conversation = [{"role": "system", "content": "أنت مساعد ذكي ومبرمج عراقي خبير. أجب بدقة وبلهجة عراقية لطيفة، مع أمثلة عملية إذا أمكن."}]
        conversation.extend(history)
        try:
            response = groq_client.chat.completions.create(
                model=SELECTED_MODEL_NAME,
                messages=conversation,
                temperature=0.7,
                max_tokens=2500
            )
            reply = response.choices[0].message.content.strip()
            _add_mem(uid, "assistant", reply)
            bot.reply_to(msg, reply)
        except Exception as e:
            bot.reply_to(msg, f"⚠️ خطأ في المحادثة: {str(e)}")

# ─────────────── المشغّل اليومي ───────────────
scheduler = BackgroundScheduler()
scheduler.add_job(daily_channel_publisher, 'cron', hour=9, minute=0)
scheduler.add_job(deals_hunter_publisher, 'cron', hour=12, minute=0)
scheduler.start()

if __name__ == '__main__':
    setup_menu()
    log.info("🚀 AI OS starting with Long Polling...")
    while True:
        try:
            bot.infinity_polling(timeout=10, long_polling_timeout=5)
        except Exception as e:
            log.error(f"Polling crashed: {e}")
            time.sleep(5)