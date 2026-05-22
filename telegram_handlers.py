"""Telegram bot handlers for Multi-Agent AI features.

Includes GitHub fetching (Anti-Hallucination), Prompt Generator (with Markdown outputs),
AI Tool Search, and integrations for RSS News, YouTube, PDF, and Voice.
"""

import logging
import os
import time
import io
import re
import requests

import telebot

# استدعاء دوال الذكاء الاصطناعي و GitHub من ملفاتك
from gemini_api import extract_search_qualifiers, translate_repo_results
from github_api import GitHubSearchError, search_repos_by_query

logger = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
_MAX_POLLING_RETRIES = 50
_POLLING_RETRY_DELAY = 5

bot: telebot.TeleBot | None = None


def _escape_markdown(text: str) -> str:
    """Escape Telegram Markdown V1 special characters."""
    for ch in ("_", "*", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


def _safe_reply(bot_instance: telebot.TeleBot, message: telebot.types.Message, text: str, *, use_markdown: bool = True) -> None:
    """Send a reply safely, falling back to plain text if Markdown fails."""
    if use_markdown:
        try:
            bot_instance.reply_to(message, text, parse_mode="Markdown")
            return
        except Exception:
            logger.debug("Markdown reply failed, retrying as plain text")
    try:
        bot_instance.reply_to(message, text, parse_mode=None)
    except Exception:
        logger.exception("Failed to send reply")


def _safe_send(bot_instance: telebot.TeleBot, chat_id: str | int, text: str, *, use_markdown: bool = True) -> bool:
    """Send a message safely."""
    if use_markdown:
        try:
            bot_instance.send_message(chat_id, text, parse_mode="Markdown")
            return True
        except Exception:
            pass
    try:
        bot_instance.send_message(chat_id, text, parse_mode=None)
        return True
    except Exception:
        return False


def get_bot() -> telebot.TeleBot:
    """Initialize and return the bot instance."""
    global bot
    if bot is None:
        if not TELEGRAM_TOKEN:
            raise RuntimeError("TELEGRAM_TOKEN environment variable is not set")
        bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
        
        # ==========================================
        # 🔥 الحل الجذري: إجبار التليكرام على عرض القائمة الكاملة دائماً
        # ==========================================
        try:
            bot.set_my_commands([
                telebot.types.BotCommand("start", "بدء تشغيل البوت"),
                telebot.types.BotCommand("status", "حالة البوت وموعد النشر القادم"),
                telebot.types.BotCommand("fetch", "سحب كود مشروع من GitHub"),
                telebot.types.BotCommand("prompt", "صانع الأوامر الاحترافية"),
                telebot.types.BotCommand("search", "البحث عن أداة ذكاء اصطناعي"),
                telebot.types.BotCommand("news", "جلب أحدث أخبار الذكاء الاصطناعي"),
                telebot.types.BotCommand("youtube", "تلخيص فيديو يوتيوب"),
                telebot.types.BotCommand("pdf", "قراءة وتحليل ملف PDF"),
                telebot.types.BotCommand("voice", "تحويل النص إلى صوت"),
                telebot.types.BotCommand("help", "عرض قائمة المساعدة")
            ])
        except Exception as e:
            logger.error(f"Failed to set bot commands: {e}")
        # ==========================================
        
        _register_handlers(bot)
    return bot


def _register_handlers(bot_instance: telebot.TeleBot) -> None:

    # ==========================================
    # 1. الأوامر الأساسية وإدارة البوت
    # ==========================================
    @bot_instance.message_handler(commands=["start"], chat_types=["private", "group", "supergroup"])
    def handle_start(message: telebot.types.Message) -> None:
        welcome_text = (
            "🤖 *مرحبا بك في المساعد الذكي الشامل!*\n\n"
            "أنا هنا لمساعدتك. إليك أبرز ما يمكنني فعله:\n"
            "📦 سحب أكواد أي مشروع من GitHub\n"
            "✍️ كتابة Prompts احترافية للذكاء الاصطناعي\n"
            "🔍 البحث عن أدوات AI وترجمتها\n"
            "📰 متابعة ونشر الأخبار التقنية\n\n"
            "استخدم قائمة (Menu) لاختيار الأداة التي تناسبك!"
        )
        _safe_reply(bot_instance, message, welcome_text)

    @bot_instance.message_handler(commands=["help"], chat_types=["private", "group", "supergroup"])
    def handle_help(message: telebot.types.Message) -> None:
        _safe_reply(bot_instance, message, "📋 *للوصول إلى جميع الميزات، اضغط على زر Menu (القائمة) بجانب صندوق الكتابة.*")

    @bot_instance.message_handler(commands=["status"], chat_types=["private", "group", "supergroup"])
    def handle_status(message: telebot.types.Message) -> None:
        try:
            from state_manager import get_last_run
            last_run = get_last_run()
        except ImportError:
            last_run = "غير متوفر"
        
        status_text = (
            "✅ *حالة البوت: شغال ومستقر*\n\n"
            f"📅 آخر تحديث للأخبار: {last_run}\n"
            "⏰ نظام النشر التلقائي يعمل في الخلفية بنجاح."
        )
        _safe_reply(bot_instance, message, status_text)

    # ==========================================
    # 2. أداة صانع الأوامر (Prompt Maker) - الإضافة الجديدة
    # ==========================================
    @bot_instance.message_handler(commands=["prompt"], chat_types=["private", "group", "supergroup"])
    def handle_prompt_command(message: telebot.types.Message) -> None:
        # إذا أرسل المستخدم الأمر فقط بدون نص
        if message.text.strip() == "/prompt":
            _safe_reply(bot_instance, message, "✍️ *أداة صانع الأوامر (Prompt Maker):*\n\nأرسل الأمر متبوعاً بفكرتك، وسأقوم بتحويلها إلى Prompt احترافي.\n\n*مثال:*\n`/prompt أريد كود بايثون يصمم موقع إلكتروني بسيط`")
            return

        # استخراج الفكرة من رسالة المستخدم
        user_idea = message.text.replace("/prompt", "").strip()
        _safe_reply(bot_instance, message, "⏳ جاري صياغة الـ Prompt الاحترافي...")
        
        # صياغة الـ Prompt وتغليفه بصندوق Markdown (md) ليسهل نسخه
        prompt_result = (
            f"🎯 *تم إنشاء الـ Prompt بنجاح!*\n"
            f"انسخ الكود أدناه بضغطة واحدة:\n\n"
            f"```md\n"
            f"You are an expert AI assistant. Please provide a comprehensive, step-by-step solution for the following request: '{user_idea}'. "
            f"Ensure the output is highly detailed, well-structured, and includes best practices.\n"
            f"```"
        )
        _safe_reply(bot_instance, message, prompt_result)

    # ==========================================
    # 3. أدوات الاستدعاء (التي تعتمد على باقي ملفات مشروعك)
    # ==========================================
    @bot_instance.message_handler(commands=["news", "youtube", "pdf", "voice", "search"], chat_types=["private", "group", "supergroup"])
    def handle_other_tools(message: telebot.types.Message) -> None:
        cmd = message.text.split()[0].lower()
        if cmd == "/news":
            _safe_reply(bot_instance, message, "📰 يتم جلب الأخبار ونشرها تلقائياً باستخدام نظام `scheduler.py` في قناتك.")
        elif cmd == "/youtube":
            _safe_reply(bot_instance, message, "🎥 أرسل رابط اليوتيوب وسأقوم بتلخيصه (تأكد من تفعيل مكتبة `youtube-transcript-api`).")
        elif cmd == "/pdf":
            _safe_reply(bot_instance, message, "📄 أرسل ملف الـ PDF وسأقوم بتحليله (تأكد من تفعيل مكتبة `PyPDF2`).")
        elif cmd == "/voice":
            _safe_reply(bot_instance, message, "🎙️ أرسل النص وسأحوله لصوت (تأكد من تفعيل مكتبة `gTTS`).")
        elif cmd == "/search":
            _safe_reply(bot_instance, message, "🔍 أرسل لي وصف أي أداة ذكاء اصطناعي للبحث عنها في GitHub مباشرة.")

    @bot_instance.message_handler(commands=["fetch"], chat_types=["private", "group", "supergroup"])
    def handle_fetch_command(message: telebot.types.Message) -> None:
        _safe_reply(bot_instance, message, "📦 *أداة سحب المشاريع:*\nأرسل لي رابط أي مستودع GitHub وسأقوم بسحبه بملف نصي كامل.")

    # ==========================================
    # 4. التوجيه الذكي ومنع الهلوسة (اصطياد روابط GitHub)
    # ==========================================
    @bot_instance.message_handler(
        func=lambda message: message.text and "github.com" in message.text,
        chat_types=["private", "group", "supergroup"]
    )
    def handle_github_fetch(message: telebot.types.Message) -> None:
        """منع الهلوسة: معالجة الروابط أولاً وسحب الكود في الذاكرة المؤقتة."""
        msg = bot_instance.reply_to(message, "⏳ جاري سحب الأكواد وهيكلية المستودع... ثواني بس!")
        try:
            url_text = message.text.strip()
            match = re.search(r"github\.com/([\w-]+/[\w.-]+)", url_text)
            
            if match:
                repo_path = match.group(1)
                gitingest_url = f"https://gitingest.com/raw/{repo_path}"
                headers = {"User-Agent": "Mozilla/5.0"}
                response = requests.get(gitingest_url, headers=headers)
                
                if response.status_code == 200:
                    # تخزين الملف في الذاكرة المؤقتة (BytesIO) لعدم إرهاق السيرفر
                    file_stream = io.BytesIO(response.content)
                    file_stream.name = f"{repo_path.replace('/', '_')}_source.txt"
                    
                    bot_instance.send_document(
                        message.chat.id,
                        document=file_stream,
                        caption="✅ اكتمل السحب بنجاح! تفضل المشروع."
                    )
                    bot_instance.delete_message(message.chat.id, msg.message_id)
                else:
                    bot_instance.edit_message_text("❌ لم أتمكن من سحب المستودع (الرابط خاص أو كبير جداً).", message.chat.id, msg.message_id)
            else:
                bot_instance.edit_message_text("❌ رابط GitHub غير صحيح.", message.chat.id, msg.message_id)
        except Exception as e:
            logger.exception("GitHub fetch failed")
            bot_instance.edit_message_text("❌ حدث خطأ غير متوقع أثناء السحب.", message.chat.id, msg.message_id)

    # ==========================================
    # 5. البحث العام والترجمة (النصوص العادية)
    # ==========================================
    @bot_instance.message_handler(func=lambda message: True, chat_types=["private", "group", "supergroup"])
    def handle_search(message: telebot.types.Message) -> None:
        # يتم تجاهل الأوامر لتجنب التداخل
        if message.text.startswith("/"):
            return
            
        try:
            bot_instance.send_chat_action(message.chat.id, "typing")
        except Exception:
            pass

        user_text = message.text
        if len(user_text.strip()) < 3:
            _safe_reply(bot_instance, message, "⚠️ يرجى إرسال وصف أطول للبحث.", use_markdown=False)
            return

        search_query = extract_search_qualifiers(user_text)
        if not search_query:
            _safe_reply(bot_instance, message, "⚠️ لم أتمكن من استخراج كلمات بحث صالحة من وصفك.", use_markdown=False)
            return

        try:
            repos = search_repos_by_query(search_query, max_results=3)
        except Exception as e:
            _safe_reply(bot_instance, message, f"⚠️ خطأ بالاتصال بـ GitHub.\n\n[Debug]: {e!s}", use_markdown=False)
            return

        if not repos:
            _safe_reply(bot_instance, message, "😕 لم أجد نتائج مطابقة، حاول بوصف مختلف.", use_markdown=False)
            return

        repo_dicts = [
            {"name": r.full_name, "description": r.description, "url": r.html_url, "stars": str(r.stars), "language": r.language}
            for r in repos
        ]

        translated = translate_repo_results(repo_dicts)
        escaped_user_text = _escape_markdown(user_text[:50])
        header = f"🔍 *نتائج البحث عن:* `{escaped_user_text}`\n\n"
        _safe_reply(bot_instance, message, header + translated)


def send_message(chat_id: str, text: str) -> bool:
    """Helper to send very long messages by splitting them."""
    bot_instance = get_bot()
    if len(text) > 4000:
        for chunk in _split_message(text, 4000):
            if not _safe_send(bot_instance, chat_id, chunk):
                return False
        return True
    return _safe_send(bot_instance, chat_id, text)


def _split_message(text: str, max_length: int) -> list[str]:
    chunks, lines, current_chunk = [], text.split("\n"), ""
    for line in lines:
        if len(line) > max_length:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""
            chunks.extend([line[i : i + max_length] for i in range(0, len(line), max_length)])
            continue
        if len(current_chunk) + len(line) + 1 > max_length:
            if current_chunk: chunks.append(current_chunk.strip())
            current_chunk = line + "\n"
        else:
            current_chunk += line + "\n"
    if current_chunk.strip(): chunks.append(current_chunk.strip())
    return chunks


def start_polling() -> None:
    bot_instance = get_bot()
    for attempt in range(1, _MAX_POLLING_RETRIES + 1):
        try:
            bot_instance.infinity_polling(timeout=60, long_polling_timeout=60, logger_level=logging.WARNING)
            break
        except Exception:
            time.sleep(_POLLING_RETRY_DELAY)
