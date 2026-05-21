"""Telegram bot handlers for on-demand search and user interaction.

Handles incoming Telegram messages and provides real-time GitHub tool
search with Iraqi Arabic translation, plus full repository code fetching.
"""

import logging
import os
import time
import io
import re
import requests

import telebot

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


def _safe_reply(
    bot_instance: telebot.TeleBot,
    message: telebot.types.Message,
    text: str,
    *,
    use_markdown: bool = True,
) -> None:
    """Send a reply that never raises exceptions."""
    if use_markdown:
        try:
            bot_instance.reply_to(message, text, parse_mode="Markdown")
            return
        except Exception:
            logger.debug("Markdown reply failed, retrying as plain text")

    try:
        bot_instance.reply_to(message, text, parse_mode=None)
    except Exception:
        logger.exception("Failed to send reply (even plain text)")


def _safe_send(
    bot_instance: telebot.TeleBot,
    chat_id: str | int,
    text: str,
    *,
    use_markdown: bool = True,
) -> bool:
    """Send a message that never raises exceptions."""
    if use_markdown:
        try:
            bot_instance.send_message(chat_id, text, parse_mode="Markdown")
            return True
        except Exception:
            logger.debug("Markdown send failed, retrying as plain text")

    try:
        bot_instance.send_message(chat_id, text, parse_mode=None)
        return True
    except Exception:
        logger.exception("Failed to send message to chat %s", chat_id)
        return False


def get_bot() -> telebot.TeleBot:
    """Get or create the Telegram bot instance."""
    global bot  # noqa: PLW0603
    if bot is None:
        if not TELEGRAM_TOKEN:
            raise RuntimeError("TELEGRAM_TOKEN environment variable is not set")
        bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
        _register_handlers(bot)
    return bot


def _register_handlers(bot_instance: telebot.TeleBot) -> None:
    """Register all message handlers on the bot instance."""

    @bot_instance.message_handler(
        commands=["start"], chat_types=["private", "group", "supergroup"]
    )
    def handle_start(message: telebot.types.Message) -> None:
        welcome_text = (
            "🤖 *مرحبا! أني بوت أخبار الذكاء الاصطناعي*\n\n"
            "أكدر أساعدك بالأشياء التالية:\n\n"
            "🔍 *البحث عن أدوات:* أرسلّي وصف الأداة اللي تريدها وأني أبحثلك بـ GitHub\n"
            "📦 *سحب المشاريع:* أرسلّي رابط أي مشروع من GitHub وأسحبلك الكود مالته بالكامل بملف واحد!\n"
            "📰 *أخبار يومية:* أرسلّك تلقائياً أحدث أخبار AI كل يوم\n\n"
            "أرسلّي أي وصف أو رابط وأني جاهز! 👇"
        )
        _safe_reply(bot_instance, message, welcome_text)
        logger.info("Start command from user %s", message.from_user.id)

    @bot_instance.message_handler(
        commands=["help"], chat_types=["private", "group", "supergroup"]
    )
    def handle_help(message: telebot.types.Message) -> None:
        help_text = (
            "📋 *الأوامر المتاحة:*\n\n"
            "/start - بدء البوت\n"
            "/help - عرض المساعدة\n"
            "/status - حالة البوت\n\n"
            "🔍 *للبحث:* أرسل وصف الأداة اللي تريدها مباشرة\n"
            "📦 *لسحب الأكواد:* أرسل رابط المستودع (مثال: `https://github.com/user/repo`)"
        )
        _safe_reply(bot_instance, message, help_text)

    @bot_instance.message_handler(
        commands=["status"], chat_types=["private", "group", "supergroup"]
    )
    def handle_status(message: telebot.types.Message) -> None:
        from state_manager import get_last_run

        last_run = get_last_run()
        status_text = (
            "✅ *حالة البوت: شغال*\n\n"
            f"📅 آخر تشغيل للأخبار: {last_run or 'لسه ما شغل'}\n"
            "⏰ الأخبار تنرسل كل 24 ساعة تلقائياً"
        )
        _safe_reply(bot_instance, message, status_text)

    # --------------------------------------------------------
    # الدالة الجديدة: سحب مشاريع GitHub (يجب أن تكون قبل دالة البحث)
    # --------------------------------------------------------
    @bot_instance.message_handler(
        func=lambda message: message.text and "github.com" in message.text,
        chat_types=["private", "group", "supergroup"]
    )
    def handle_github_fetch(message: telebot.types.Message) -> None:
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
                    file_stream = io.BytesIO(response.content)
                    file_stream.name = f"{repo_path.replace('/', '_')}_source.txt"
                    
                    bot_instance.send_document(
                        message.chat.id,
                        document=file_stream,
                        caption="✅ اكتمل السحب! تفضل هذا كود المشروع بالكامل."
                    )
                    bot_instance.delete_message(message.chat.id, msg.message_id)
                else:
                    bot_instance.edit_message_text(
                        "❌ عذراً، لم أتمكن من سحب المستودع (قد يكون خاصاً أو كبير جداً).",
                        message.chat.id, msg.message_id
                    )
            else:
                bot_instance.edit_message_text(
                    "❌ الرابط غير صحيح.",
                    message.chat.id, msg.message_id
                )
        except Exception as e:
            logger.exception("GitHub fetch failed")
            bot_instance.edit_message_text(
                "❌ حدث خطأ أثناء سحب الملف.",
                message.chat.id, msg.message_id
            )

    # --------------------------------------------------------
    # دالة البحث العام (يجب أن تبقى في النهاية لتلتقط باقي الرسائل)
    # --------------------------------------------------------
    @bot_instance.message_handler(
        func=lambda message: True, chat_types=["private", "group", "supergroup"]
    )
    def handle_search(message: telebot.types.Message) -> None:
        """Handle free-text messages as tool search queries."""
        try:
            _handle_search_inner(bot_instance, message)
        except Exception:
            logger.exception(
                "Unhandled exception in search handler for user %s",
                message.from_user.id if message.from_user else "unknown",
            )
            _safe_reply(
                bot_instance,
                message,
                "⚠️ صار خطأ غير متوقع. جرب مرة ثانية.",
                use_markdown=False,
            )


def _handle_search_inner(
    bot_instance: telebot.TeleBot,
    message: telebot.types.Message,
) -> None:
    """Core search logic, called inside a crash-proof wrapper."""
    user_text = message.text
    if not user_text or len(user_text.strip()) < 3:
        _safe_reply(
            bot_instance,
            message,
            "⚠️ الرجاء إرسال وصف أطول للأداة المطلوبة.",
            use_markdown=False,
        )
        return

    logger.info("Search request from user %s: %s", message.from_user.id, user_text)

    try:
        bot_instance.send_chat_action(message.chat.id, "typing")
    except Exception:
        logger.debug("Failed to send typing action")

    print(f"[SEARCH] Step 1: Gemini extraction for: {user_text}")
    search_query = extract_search_qualifiers(user_text)

    if not search_query:
        _safe_reply(
            bot_instance,
            message,
            "⚠️ ما كدرت أستخرج كلمات بحث إنجليزية من وصفك. جرب مرة ثانية بوصف مختلف.",
            use_markdown=False,
        )
        return

    print(f"[SEARCH] Gemini Keywords: {search_query}")

    print(f"[SEARCH] Step 2: GitHub search for: {search_query}")
    try:
        repos = search_repos_by_query(search_query, max_results=3)
    except GitHubSearchError as e:
        print(f"[SEARCH] GitHub error: {e}")
        _safe_reply(
            bot_instance,
            message,
            f"⚠️ خطأ بـ GitHub API.\n\n[Debug]: {e!s}",
            use_markdown=False,
        )
        return
    except Exception as e:
        print(f"[SEARCH] GitHub EXCEPTION: {e}")
        _safe_reply(
            bot_instance,
            message,
            f"⚠️ خطأ بالاتصال بـ GitHub.\n\n[Debug]: {e!s}",
            use_markdown=False,
        )
        return

    print(f"[SEARCH] Step 2 result: {len(repos)} repos found")

    if not repos:
        _safe_reply(
            bot_instance,
            message,
            f"😕 ما لكيت نتائج لهذا البحث. جرب وصف ثاني!\n\n"
            f"[Debug] Gemini keywords: {search_query}",
            use_markdown=False,
        )
        return

    repo_dicts = [
        {
            "name": repo.full_name,
            "description": repo.description,
            "url": repo.html_url,
            "stars": str(repo.stars),
            "language": repo.language,
        }
        for repo in repos
    ]

    print(f"[SEARCH] Step 3: Translating {len(repos)} results")
    translated = translate_repo_results(repo_dicts)

    escaped_user_text = _escape_markdown(user_text[:50])
    header = f"🔍 *نتائج البحث عن:* `{escaped_user_text}`\n\n"
    _safe_reply(bot_instance, message, header + translated)
    logger.info("Sent %d results to user %s", len(repos), message.from_user.id)


def send_message(chat_id: str, text: str) -> bool:
    """Send a message to a specific chat."""
    bot_instance = get_bot()

    if len(text) > 4000:
        chunks = _split_message(text, 4000)
        ok = True
        for chunk in chunks:
            if not _safe_send(bot_instance, chat_id, chunk):
                ok = False
        return ok

    return _safe_send(bot_instance, chat_id, text)


def _split_message(text: str, max_length: int) -> list[str]:
    """Split a long message into chunks at line boundaries."""
    chunks: list[str] = []
    lines = text.split("\n")
    current_chunk = ""

    for line in lines:
        if len(line) > max_length:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""
            for i in range(0, len(line), max_length):
                chunks.append(line[i : i + max_length])
            continue

        if len(current_chunk) + len(line) + 1 > max_length:
            if current_chunk:
                chunks.append(current_chunk.strip())
            current_chunk = line + "\n"
        else:
            current_chunk += line + "\n"

    if current_chunk.strip():
        chunks.append(current_chunk.strip())

    return chunks


def start_polling() -> None:
    """Start the Telegram bot polling loop with automatic restarts."""
    bot_instance = get_bot()
    logger.info("Starting Telegram bot polling...")

    for attempt in range(1, _MAX_POLLING_RETRIES + 1):
        try:
            logger.info("Polling attempt %d/%d", attempt, _MAX_POLLING_RETRIES)
            bot_instance.infinity_polling(
                timeout=60,
                long_polling_timeout=60,
                logger_level=logging.WARNING,
            )
            break
        except Exception:
            logger.exception(
                "Polling crashed (attempt %d/%d), restarting in %ds",
                attempt,
                _MAX_POLLING_RETRIES,
                _POLLING_RETRY_DELAY,
            )
            time.sleep(_POLLING_RETRY_DELAY)

    logger.critical("Polling exhausted all %d retries", _MAX_POLLING_RETRIES)
