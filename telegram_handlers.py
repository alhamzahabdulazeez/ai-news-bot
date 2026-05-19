"""Telegram bot handlers for on-demand search and user interaction.

Handles incoming Telegram messages and provides real-time GitHub tool
search with Iraqi Arabic translation.
"""

import logging
import os
import time

import telebot

from gemini_api import extract_search_qualifiers, translate_repo_results
from github_api import GitHubSearchError, search_repos_by_query

logger = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
_MAX_POLLING_RETRIES = 50
_POLLING_RETRY_DELAY = 5

bot: telebot.TeleBot | None = None


def _escape_markdown(text: str) -> str:
    """Escape Telegram Markdown V1 special characters.

    Args:
        text: Raw string that may contain Markdown characters.

    Returns:
        Escaped string safe for Telegram Markdown V1 parse mode.
    """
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
    """Send a reply that never raises exceptions.

    First tries with Markdown; if Telegram rejects the formatting,
    retries with plain text. Any remaining error is logged and
    swallowed — the bot must never crash from a failed reply.

    Args:
        bot_instance: The TeleBot instance.
        message: The original user message to reply to.
        text: Reply text.
        use_markdown: Whether to try Markdown first.
    """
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
    """Send a message that never raises exceptions.

    Args:
        bot_instance: The TeleBot instance.
        chat_id: Telegram chat ID.
        text: Message text.
        use_markdown: Whether to try Markdown first.

    Returns:
        True if the message was sent successfully.
    """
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
    """Get or create the Telegram bot instance.

    Returns:
        Configured TeleBot instance.

    Raises:
        RuntimeError: If TELEGRAM_TOKEN is not set.
    """
    global bot  # noqa: PLW0603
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
            "مثال: `text to speech AI tool`\n"
            "مثال: `أداة لتحليل الصور بالذكاء الاصطناعي`"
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

    @bot_instance.message_handler(
        func=lambda message: True, chat_types=["private", "group", "supergroup"]
    )
    def handle_search(message: telebot.types.Message) -> None:
        """Handle free-text messages as tool search queries.

        Entire handler is wrapped in a top-level guard so that no
        exception — from Gemini, GitHub, Telegram, or Python itself —
        can ever crash the polling thread.
        """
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

    # Step 1: Extract English keywords via Gemini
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

    # Step 2: Search GitHub with English keywords only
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

    # Step 3: Translate results to Iraqi Arabic
    print(f"[SEARCH] Step 3: Translating {len(repos)} results")
    translated = translate_repo_results(repo_dicts)

    escaped_user_text = _escape_markdown(user_text[:50])
    header = f"🔍 *نتائج البحث عن:* `{escaped_user_text}`\n\n"
    _safe_reply(bot_instance, message, header + translated)
    logger.info("Sent %d results to user %s", len(repos), message.from_user.id)


def send_message(chat_id: str, text: str) -> bool:
    """Send a message to a specific chat.

    Args:
        chat_id: Telegram chat ID to send to.
        text: Message text (Markdown formatted).

    Returns:
        True if message was sent successfully.
    """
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
    """Split a long message into chunks at line boundaries.

    Args:
        text: Text to split.
        max_length: Maximum length per chunk.

    Returns:
        List of text chunks, each at most max_length characters.
    """
    chunks: list[str] = []
    lines = text.split("\n")
    current_chunk = ""

    for line in lines:
        # If a single line exceeds the limit, hard-split it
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
    """Start the Telegram bot polling loop with automatic restarts.

    If polling crashes, it will retry up to ``_MAX_POLLING_RETRIES``
    times with a short delay between attempts. This ensures transient
    Telegram API issues do not permanently kill the bot.
    """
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
            # infinity_polling returned normally (shouldn't happen)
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
