"""Telegram bot handlers for on-demand search and user interaction.

Handles incoming Telegram messages and provides real-time GitHub tool
search with Iraqi Arabic translation.
"""

import logging
import os

import telebot

from gemini_api import extract_search_qualifiers, translate_repo_results
from github_api import search_repos_by_query

logger = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")

bot: telebot.TeleBot | None = None


def get_bot() -> telebot.TeleBot:
    """Get or create the Telegram bot instance.

    Returns:
        Configured TeleBot instance.

    Raises:
        RuntimeError: If TELEGRAM_TOKEN is not set.
    """
    global bot
    if bot is None:
        if not TELEGRAM_TOKEN:
            raise RuntimeError("TELEGRAM_TOKEN environment variable is not set")
        bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
        _register_handlers(bot)
    return bot


def _register_handlers(bot_instance: telebot.TeleBot) -> None:
    """Register all message handlers on the bot instance.

    Args:
        bot_instance: The TeleBot instance to register handlers on.
    """

    @bot_instance.message_handler(
        commands=["start"], chat_types=["private", "group", "supergroup"]
    )
    def handle_start(message: telebot.types.Message) -> None:
        welcome_text = (
            "🤖 *مرحبا! أني بوت أخبار الذكاء الاصطناعي*\n\n"
            "أكدر أساعدك بالأشياء التالية:\n\n"
            "🔍 *البحث عن أدوات:* أرسلّي وصف الأداة اللي تريدها "
            "وأني أبحثلك بـ GitHub\n"
            "مثال: `أداة تحويل النص إلى صوت بالذكاء الاصطناعي`\n\n"
            "📰 *أخبار يومية:* أرسلّك تلقائياً أحدث أخبار AI كل يوم\n\n"
            "أرسلّي أي وصف لأداة وأني أبحثلك! 👇"
        )
        try:
            bot_instance.reply_to(message, welcome_text)
            logger.info("Start command from user %s", message.from_user.id)
        except Exception:
            logger.exception("Failed to send start message")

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
            "مثال: `text to speech AI tool`\n"
            "مثال: `أداة لتحليل الصور بالذكاء الاصطناعي`"
        )
        try:
            bot_instance.reply_to(message, help_text)
        except Exception:
            logger.exception("Failed to send help message")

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
        try:
            bot_instance.reply_to(message, status_text)
        except Exception:
            logger.exception("Failed to send status message")

    @bot_instance.message_handler(
        func=lambda message: True, chat_types=["private", "group", "supergroup"]
    )
    def handle_search(message: telebot.types.Message) -> None:
        """Handle free-text messages as tool search queries."""
        user_text = message.text
        if not user_text or len(user_text.strip()) < 3:
            try:
                bot_instance.reply_to(
                    message, "⚠️ الرجاء إرسال وصف أطول للأداة المطلوبة."
                )
            except Exception:
                logger.exception("Failed to send validation message")
            return

        logger.info("Search request from user %s: %s", message.from_user.id, user_text)

        try:
            bot_instance.send_chat_action(message.chat.id, "typing")
        except Exception:
            logger.warning("Failed to send typing action")

        # Step 1: Extract English keywords via Gemini
        print(f"[SEARCH] Step 1: Gemini extraction for: {user_text}")
        try:
            search_query = extract_search_qualifiers(user_text)
        except Exception as e:
            print(f"[SEARCH] Gemini EXCEPTION: {e}")
            bot_instance.reply_to(
                message,
                f"⚠️ خطأ بـ Gemini API.\n\n[Debug]: {e!s}",
            )
            return

        if not search_query:
            bot_instance.reply_to(
                message,
                "⚠️ ما كدرت أستخرج كلمات بحث إنجليزية. جرب مرة ثانية.",
            )
            return

        print(f"[SEARCH] Gemini Keywords: {search_query}")

        # Step 2: Search GitHub with English keywords only
        print(f"[SEARCH] Step 2: GitHub search for: {search_query}")
        try:
            repos = search_repos_by_query(search_query, max_results=3)
        except Exception as e:
            print(f"[SEARCH] GitHub EXCEPTION: {e}")
            bot_instance.reply_to(
                message,
                f"⚠️ خطأ بـ GitHub API.\n\n[Debug]: {e!s}",
            )
            return

        print(f"[SEARCH] Step 2 result: {len(repos)} repos found")

        if not repos:
            bot_instance.reply_to(
                message,
                f"😕 ما لكيت نتائج لهذا البحث. جرب وصف ثاني!\n\n"
                f"[Debug] Gemini keywords: {search_query}",
            )
            return

        # Prepare repo data for translation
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

        # Translate results to Iraqi Arabic
        try:
            translated = translate_repo_results(repo_dicts)
        except Exception as e:
            print(f"[SEARCH] Translation EXCEPTION: {e}")
            bot_instance.reply_to(
                message,
                f"⚠️ خطأ بالترجمة.\n\n[Debug]: {e!s}",
            )
            return

        header = f"🔍 *نتائج البحث عن:* `{user_text[:50]}`\n\n"
        bot_instance.reply_to(message, header + translated)
        logger.info("Sent %d results to user %s", len(repos), message.from_user.id)


def send_message(chat_id: str, text: str) -> bool:
    """Send a message to a specific chat.

    Args:
        chat_id: Telegram chat ID to send to.
        text: Message text (Markdown formatted).

    Returns:
        True if message was sent successfully.
    """
    try:
        bot_instance = get_bot()
        # Telegram has a 4096 char limit per message
        if len(text) > 4000:
            chunks = _split_message(text, 4000)
            for chunk in chunks:
                bot_instance.send_message(chat_id, chunk, parse_mode="Markdown")
        else:
            bot_instance.send_message(chat_id, text, parse_mode="Markdown")
        logger.info("Message sent to chat %s", chat_id)
        return True
    except Exception:
        logger.exception("Failed to send message to chat %s", chat_id)
        return False


def _split_message(text: str, max_length: int) -> list[str]:
    """Split a long message into chunks at line boundaries.

    Args:
        text: Text to split.
        max_length: Maximum length per chunk.

    Returns:
        List of text chunks.
    """
    chunks: list[str] = []
    lines = text.split("\n")
    current_chunk = ""

    for line in lines:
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
    """Start the Telegram bot polling loop.

    This blocks the current thread and listens for incoming messages.
    """
    bot_instance = get_bot()
    logger.info("Starting Telegram bot polling...")
    bot_instance.infinity_polling(timeout=60, long_polling_timeout=60)
