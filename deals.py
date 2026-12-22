"""
AI-only Free Offers & Geo-Restricted Promos Radar
+ Lightweight Morning Digest

Designed for ultra-low resource usage on free/cheap hosting (Railway etc.)
and strict free-tier LLM quotas.
"""
from __future__ import annotations

import html
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests
import telebot
import xml.etree.ElementTree as ET

log = logging.getLogger("personal-ops-bot.deals")

HTTP_TIMEOUT = 25

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0",
]

AI_KEYWORDS = re.compile(
    r"\b(chatgpt|openai|claude|anthropic|gemini|perplexity|cursor|windsurf|copilot|llm|ai\b|api credits?|pro\b|plus\b|go\b)\b",
    re.I,
)
PROMO_KEYWORDS = re.compile(
    r"\b(free|promo|offer|trial|months?|redeem|code|student|partner|india|mexico|indonesia|brazil|rappi|revolut|airtel|jio|gift|giveaway|100%|gratis|مجاني)\b",
    re.I,
)

DEAL_SEARCH_QUERIES = [
    "ChatGPT free OR promo OR trial OR Go OR Plus (India OR Mexico OR Indonesia OR Brazil OR Rappi OR Revolut)",
    "Claude free OR promo OR student OR credits",
    "Perplexity Pro free OR trial OR promo",
    "Cursor free OR pro trial OR student",
    "Gemini Advanced free OR promo OR student",
    "GitHub Copilot free OR student OR promo",
]


def _headers() -> dict:
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "application/rss+xml, application/json, text/html",
    }


def format_bidi_arabic(text: str) -> str:
    """Zero-dependency BiDi sanitizer for mixed Arabic/English Telegram messages.

    For every line that contains Arabic characters:
      1. Protect URLs so no invisible chars touch them.
      2. Wrap Latin/technical spans with LRI...PDI.
      3. Prepend RLM so Telegram renders the line RTL.
      4. Restore URLs.
    Pure English / URL-only lines are left untouched.
    """
    if not text:
        return text

    ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
    # Spans that contain at least one Latin letter (repo names, CVE ids, models, …)
    LATIN_SPAN_RE = re.compile(
        r"(?<!\u2066)"
        r"((?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9/_\-.+]*"
        r"(?:\s+(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9/_\-.+]*)*)"
    )
    URL_RE = re.compile(r"https?://\S+")

    LRI = "\u2066"  # Left-to-Right Isolate
    PDI = "\u2069"  # Pop Directional Isolate
    RLM = "\u200f"  # Right-to-Left Mark

    def _ph(i: int) -> str:
        # Private-use placeholder with no Latin letters so LATIN_SPAN_RE ignores it
        return f"\uE000{i}\uE001"

    def _process_line(line: str) -> str:
        if not ARABIC_RE.search(line):
            return line

        urls: list[str] = []

        def _save_url(m: re.Match) -> str:
            urls.append(m.group(0))
            return _ph(len(urls) - 1)

        protected = URL_RE.sub(_save_url, line)

        def _wrap_latin(m: re.Match) -> str:
            return f"{LRI}{m.group(1)}{PDI}"

        wrapped = LATIN_SPAN_RE.sub(_wrap_latin, protected)

        if not wrapped.startswith(RLM):
            wrapped = RLM + wrapped

        for i, u in enumerate(urls):
            wrapped = wrapped.replace(_ph(i), u)

        return wrapped

    return "\n".join(_process_line(ln) for ln in text.split("\n"))


def fetch_ai_deals_candidates(max_items: int = 25) -> list[dict]:
    """Collect candidates from Reddit Search RSS + HN Algolia. Zero LLM tokens."""
    candidates = []
    seen_urls: set[str] = set()

    # 1. Reddit Search RSS (more tolerant than old JSON endpoints)
    for q in DEAL_SEARCH_QUERIES[:4]:
        try:
            url = f"https://www.reddit.com/search.rss?q={requests.utils.quote(q)}&sort=new&limit=15"
            r = requests.get(url, headers=_headers(), timeout=HTTP_TIMEOUT)
            if not r.ok:
                continue
            root = ET.fromstring(r.content)
            for item in root.findall(".//item")[:8]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                desc = (item.findtext("description") or "").strip()
                if not link or link in seen_urls:
                    continue
                text = f"{title} {desc}"
                if AI_KEYWORDS.search(text) and PROMO_KEYWORDS.search(text):
                    seen_urls.add(link)
                    candidates.append({"title": title, "url": link, "summary": desc[:400]})
        except Exception as e:
            log.warning("Reddit RSS error: %s", e)

    # 2. Hacker News Algolia (very reliable, never blocks cloud IPs)
    try:
        hn_url = "https://hn.algolia.com/api/v1/search_by_date"
        params = {
            "tags": "story",
            "query": "ChatGPT OR Claude OR Perplexity OR Cursor free OR promo OR trial OR student",
            "hitsPerPage": 20,
        }
        r = requests.get(hn_url, params=params, headers=_headers(), timeout=HTTP_TIMEOUT)
        if r.ok:
            for hit in r.json().get("hits", []):
                title = hit.get("title") or ""
                link = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
                if not link or link in seen_urls:
                    continue
                text = f"{title} {hit.get('story_text', '')}"
                if AI_KEYWORDS.search(text) and PROMO_KEYWORDS.search(text):
                    seen_urls.add(link)
                    candidates.append({
                        "title": title,
                        "url": link,
                        "summary": (hit.get("story_text") or "")[:400],
                    })
    except Exception as e:
        log.warning("HN Algolia error: %s", e)

    return candidates[:max_items]


def extract_ai_deals_batch(llm, candidates: list[dict]) -> list[dict]:
    """One single LLM call for up to 8 candidates. Returns only validated AI deals."""
    if not candidates:
        return []

    batch = candidates[:8]
    lines = []
    for i, c in enumerate(batch, 1):
        lines.append(
            f"{i}. Title: {c['title']}\nURL: {c['url']}\nSummary: {c['summary'][:300]}"
        )

    prompt = f"""You are extracting ONLY real, current free/promotional offers for AI tools
(ChatGPT, Claude, Gemini, Perplexity, Cursor, Copilot, etc.).

Return a pure JSON array. For each item that is a real AI free/promo offer include:
- is_valid_ai_deal: true/false
- tool_name: short name (e.g. \"ChatGPT Go\", \"Perplexity Pro\")
- country: normalized English (\"India\", \"Mexico\", \"Indonesia\", \"Brazil\", \"Global\", \"Students\", \"Latin America\")
- title_ar: short clear headline in polite Iraqi Arabic
- activation_ar: 1-2 lines in polite Iraqi Arabic explaining how to claim it
- expiry_hint: short note (e.g. \"محدود بوقت\" or specific date if mentioned)
- url: the original url

Ignore rumors, questions, non-AI deals, and expired offers.
Candidates:
{chr(10).join(lines)}

Return ONLY the JSON array, nothing else."""

    raw = llm.complete(prompt, max_tokens=1800)
    if not raw:
        return []

    raw = raw.strip()
    if "```" in raw:
        m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
        raw = m.group(1) if m else ""
    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            return []
        valid = []
        for item in data:
            if item.get("is_valid_ai_deal") and item.get("url") and item.get("tool_name"):
                valid.append(item)
        return valid
    except Exception as e:
        log.warning("deals JSON parse error: %s", e)
        return []


def ensure_deals_schema(db) -> None:
    """Add deals table if missing. Safe to call multiple times."""
    with db._lock:
        db._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS deals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                tool        TEXT,
                title       TEXT,
                country     TEXT,
                activation  TEXT,
                expiry      TEXT,
                url         TEXT UNIQUE,
                created_at  TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_deals_country ON deals(country);
            CREATE INDEX IF NOT EXISTS idx_deals_created ON deals(created_at);
            """
        )
        db._conn.commit()


def save_deal(db, tool: str, title: str, country: str, activation: str, expiry: str, url: str) -> Optional[int]:
    with db._lock:
        try:
            cur = db._conn.execute(
                """INSERT OR IGNORE INTO deals
                   (tool, title, country, activation, expiry, url, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (tool, title, country, activation, expiry, url, db._now()),
            )
            db._conn.commit()
            if cur.rowcount == 0:
                return None
            return int(cur.lastrowid)
        except Exception as e:
            log.warning("save_deal error: %s", e)
            return None


def get_deals(db, country: Optional[str] = None, limit: int = 10) -> list[dict]:
    with db._lock:
        if country:
            rows = db._conn.execute(
                """SELECT id, tool, title, country, activation, expiry, url, created_at
                   FROM deals
                   WHERE LOWER(country) LIKE ?
                   ORDER BY id DESC LIMIT ?""",
                (f"%{country.lower().strip()}%", limit),
            ).fetchall()
        else:
            rows = db._conn.execute(
                """SELECT id, tool, title, country, activation, expiry, url, created_at
                   FROM deals
                   ORDER BY id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
    return [
        {
            "id": r[0], "tool": r[1], "title": r[2], "country": r[3],
            "activation": r[4], "expiry": r[5], "url": r[6], "created_at": r[7],
        }
        for r in rows
    ]


def count_new_deals(db, hours: int = 24) -> int:
    cutoff = (datetime.now(tz=timezone.utc) - timedelta(hours=hours)).isoformat()
    with db._lock:
        return db._conn.execute(
            "SELECT COUNT(*) FROM deals WHERE created_at >= ?", (cutoff,),
        ).fetchone()[0]


def job_deals(bot: telebot.TeleBot, db, llm, target_chat_fn, card_keyboard_fn, pref_score_fn) -> None:
    """Scheduled scan every 6 hours."""
    log.info("Starting deals scan...")
    ensure_deals_schema(db)

    candidates = fetch_ai_deals_candidates()
    filtered = []
    for c in candidates:
        if db.is_seen(c["url"]):
            continue
        score = pref_score_fn(db, c["title"] + " " + c.get("summary", ""))
        if score <= -2:
            continue
        filtered.append(c)

    if not filtered:
        log.info("No new deal candidates")
        return

    deals = extract_ai_deals_batch(llm, filtered)
    chat_id = target_chat_fn(db, "deals")

    for d in deals:
        url = (d.get("url") or "").strip()
        if not url or db.is_seen(url):
            continue

        deal_id = save_deal(
            db,
            tool=d.get("tool_name", "AI Tool"),
            title=d.get("title_ar", d.get("tool_name", "")),
            country=d.get("country", "Global"),
            activation=d.get("activation_ar", ""),
            expiry=d.get("expiry_hint", "غير محدد"),
            url=url,
        )
        if not deal_id:
            continue

        db.mark_seen(url, "deal")

        item_id = db.save_item(
            kind="deal",
            title=d.get("title_ar", ""),
            url=url,
            summary=d.get("activation_ar", ""),
            meta={
                "tool": d.get("tool_name"),
                "country": d.get("country"),
                "expiry": d.get("expiry_hint"),
            },
        )

        # Multi-line layout: badge, tool name, stats, Arabic text, URL on own lines
        text = (
            f"🎁 عرض ذكاء اصطناعي جديد\n\n"
            f"🛠 {d.get('tool_name', '')}\n"
            f"🌍 الدولة: {d.get('country', 'Global')}\n"
            f"📅 {d.get('expiry_hint', '')}\n\n"
            f"{d.get('title_ar', '')}\n\n"
            f"{d.get('activation_ar', '')}\n\n"
            f"🔗 {url}"
        )
        text = format_bidi_arabic(text)
        try:
            bot.send_message(
                chat_id,
                text,
                reply_markup=card_keyboard_fn(item_id),
                disable_web_page_preview=True,
            )
        except Exception as e:
            log.warning("send deal failed: %s", e)

    log.info("Deals scan finished — %d new deals", len(deals))


def job_morning_digest(bot: telebot.TeleBot, db, get_owner_id_fn) -> None:
    """Zero-LLM morning digest at 05:30 UTC."""
    owner = get_owner_id_fn(db)
    if not owner:
        return

    ensure_deals_schema(db)
    new_count = count_new_deals(db, 24)
    recent = get_deals(db, limit=5)
    pages = db.list_pages()

    lines = ["🌅 صباح الخير — ملخص سريع\n"]
    if new_count:
        lines.append(f"🎁 عروض ذكاء اصطناعي جديدة آخر 24 ساعة: {new_count}")
        for d in recent[:3]:
            lines.append(f"• {d['tool']} ({d['country']})")
    else:
        lines.append("🎁 ماكو عروض جديدة آخر 24 ساعة")

    lines.append(f"\n👁 الصفحات المراقبة: {len(pages)}")
    lines.append("\nأوامر مفيدة:\n/deals — كل العروض\n/deals mexico — حسب الدولة\n/trending")

    text = format_bidi_arabic("\n".join(lines))
    try:
        bot.send_message(owner, text)
    except Exception as e:
        log.warning("morning digest failed: %s", e)


def register_deals_handlers(bot: telebot.TeleBot, db, is_owner_fn, send_long_fn) -> None:
    """Register /deals command."""

    @bot.message_handler(commands=["deals"])
    def cmd_deals(message: telebot.types.Message):
        if not is_owner_fn(message):
            return
        ensure_deals_schema(db)
        parts = (message.text or "").split(maxsplit=1)
        country = parts[1].strip() if len(parts) > 1 else None

        deals = get_deals(db, country=country, limit=12)
        if not deals:
            bot.reply_to(
                message,
                format_bidi_arabic(
                    "حالياً ماكو عروض محفوظة" + (f" لـ {country}" if country else "")
                ),
            )
            return

        lines = [
            f"🎁 عروض الذكاء الاصطناعي"
            + (f" — {country}" if country else "")
            + "\n"
        ]
        for d in deals:
            lines.append(
                f"• {d['tool']} ({d['country']})\n"
                f"  {d['title']}\n"
                f"  {(d['activation'] or '')[:120]}\n"
                f"  🔗 {d['url']}\n"
            )
        send_long_fn(bot, message.chat.id, "\n".join(lines))
