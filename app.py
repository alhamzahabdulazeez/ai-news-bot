"""
Telegram AI OS — The Ultimate Masterpiece (Full Version)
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

def get_best_available_model():
    try:
        models = groq_client.models.list().data
        available_ids = [m.id for m in models]
        preferences = ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "llama-3.1-70b-versatile", "mixtral-8x7b-32768"]
        for pref in preferences:
            if pref in available_ids: return pref
        if available_ids: return available_ids[0]
    except Exception: return "llama-3.3-70b-versatile"

SELECTED_MODEL_NAME = get_best_available_model()
USER_MEMORY, USER_STATE, USER_LIBRARY = {}, {}, {}

def _get_mem(uid):
    if uid not in USER_MEMORY: USER_MEMORY[uid] = []
    return USER_MEMORY[uid]

def _add_mem(uid, role, content):
    m = _get_mem(uid)
    m.append({"role": role, "content": content})
    if len(m) > 12: m.pop(0)

def ai_chat(system, user, temp=0.3):
    try:
        response = groq_client.chat.completions.create(
            model=SELECTED_MODEL_NAME,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=temp, max_tokens=2500
        )
        return response.choices[0].message.content.strip()
    except Exception as e: return f"⚠️ حدث خطأ في محرك الذكاء الاصطناعي: {str(e)}"

def transcribe_audio(file_bytes):
    try:
        transcription = groq_client.audio.transcriptions.create(
            file=("voice.ogg", file_bytes),
            model="whisper-large-v3",
            response_format="text", language="ar"
        )
        return transcription
    except Exception as e:
        log.error(f"Whisper Error: {e}")
        return None
def _extract_video_id(url: str) -> str:
    patterns = [r'(?:youtube\.com/watch\?v=)([^&\n?#]+)', r'(?:youtu\.be/)([^?\n]+)', r'(?:youtube\.com/embed/)([^?\n]+)', r'(?:youtube\.com/shorts/)([^?\n]+)']
    for pat in patterns:
        m = re.search(pat, url)
        if m: return m.group(1)
    if re.fullmatch(r'[A-Za-z0-9_-]{11}', url): return url
    raise ValueError(f"Cannot extract video ID from: {url}")

def is_youtube_url(url: str) -> bool:
    try: _extract_video_id(url); return True
    except ValueError: return False

PIPED_INSTANCES = ["https://pipedapi.kavin.rocks", "https://pipedapi.tokhmi.xyz", "https://pipedapi.moomoo.me", "https://pipedapi.syncpundit.io"]

def download_youtube_audio(url: str, output_path: str = "/app/data") -> str:
    out_dir = Path(output_path); out_dir.mkdir(parents=True, exist_ok=True)
    video_id = _extract_video_id(url)
    
    # محاولة Piped
    for instance in PIPED_INSTANCES:
        try:
            data = requests.get(f"{instance}/streams/{video_id}", timeout=8).json()
            audio = max(data.get("audioStreams", []), key=lambda x: x.get("bitrate", 0))
            filename = out_dir / f"{video_id}.m4a"
            with requests.get(audio.get("url"), stream=True, timeout=120) as r:
                with open(filename, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192): f.write(chunk)
            return str(filename)
        except Exception: continue
    
    # محاولة Cobalt
    try:
        resp = requests.post("https://api.cobalt.tools", json={"url": url, "aFormat": "m4a"}, timeout=15).json()
        if resp.get("status") == "success":
            out = out_dir / f"{video_id}.m4a"
            with requests.get(resp.get("url"), stream=True) as r:
                with open(out, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192): f.write(chunk)
            return str(out)
    except Exception: pass
    raise RuntimeError(f"All download strategies failed for: {url}")
def read_web(url):
    try:
        if is_youtube_url(url):
            audio_path = download_youtube_audio(url)
            with open(audio_path, "rb") as f: audio_bytes = f.read()
            os.remove(audio_path)
            return transcribe_audio(audio_bytes) or "⚠️ فشل التحويل."
        else:
            r = requests.get(url, timeout=10)
            return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', r.text))[:8000]
    except Exception: return "⚠️ خطأ في القراءة."

def daily_channel_publisher():
    try:
        repos = requests.get(f"https://api.github.com/search/repositories?q={random.choice(['topic:ai', 'llm'])}&sort=stars", timeout=10).json().get("items", [])
        tools_info = "".join([f"{r['name']}: {r['html_url']}\n" for r in repos[:5]])
        msg = ai_chat("اكتب نشرة تقنية باللهجة العراقية بدون ماركداون.", tools_info, temp=0.7)
        bot.send_message(CHAT_ID, msg[:4090])
    except Exception as e: return f"❌ فشل النشر: {str(e)}"

def deals_hunter_publisher():
    try:
        data = requests.get(f"https://api.pullpush.io/reddit/search/submission/?subreddit={random.choice(['AItools', 'freebies'])}&size=10", timeout=20).json().get("data", [])
        raw = "".join([f"{p.get('title')}: {p.get('url')}\n" for p in data])
        msg = ai_chat("استخرج أدوات AI مجانية 100%. أجب ب NULL إذا لا يوجد.", raw, temp=0.0)
        if msg.strip() != "NULL": bot.send_message(CHAT_ID, msg[:4090])
    except Exception: pass

@bot.message_handler(commands=["start", "status", "dl", "sendnews", "senddeals", "chat", "tldr", "build", "fetch", "prompt", "library"])
def cmd_handler(msg):
    uid = msg.from_user.id
    cmd = msg.text.split('@')[0].replace("/", "")
    USER_STATE[uid] = cmd
    if cmd == "start": bot.reply_to(msg, "🚀 النظام شغال.")
    elif cmd == "dl": bot.reply_to(msg, "📥 وضع التحميل مفعل.")
    elif cmd == "chat": bot.reply_to(msg, "💬 وضع الدردشة.")
    else: bot.reply_to(msg, f"⚙️ تفعيل: {cmd}")

@bot.message_handler(content_types=['text', 'voice'])
def core(msg):
    uid = msg.from_user.id
    state = USER_STATE.get(uid, "chat")
    text = msg.text.strip()
    if state == "dl":
        if is_youtube_url(text):
            try:
                audio_path = download_youtube_audio(text)
                with open(audio_path, 'rb') as f: bot.send_audio(CHAT_ID, f, caption="✅ تم التحميل.")
                os.remove(audio_path)
            except Exception as e: bot.reply_to(msg, f"❌ فشل: {e}")
        USER_STATE[uid] = "chat"
    else:
        ans = ai_chat("أنت مساعد ذكي باللهجة العراقية.", text)
        bot.reply_to(msg, ans)

if __name__ == "__main__":
    setup_menu()
    scheduler = BackgroundScheduler()
    scheduler.add_job(daily_channel_publisher, 'interval', hours=24)
    scheduler.add_job(deals_hunter_publisher, 'interval', hours=12)
    scheduler.start()
    bot.infinity_polling()
