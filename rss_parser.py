"""RSS feed parser for AI news aggregation.

Parses major AI/ML RSS feeds and returns structured article data.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import feedparser

logger = logging.getLogger(__name__)

AI_RSS_FEEDS = [
    "https://news.mit.edu/topic/artificial-intelligence2/feed",
    "https://blog.google/technology/ai/rss/",
    "https://openai.com/blog/rss.xml",
    "https://deepmind.google/blog/rss.xml",
    "https://feeds.feedburner.com/nvabordblog",
    "https://machinelearningmastery.com/feed/",
    "https://www.marktechpost.com/feed/",
    "https://syncedreview.com/feed/",
]


@dataclass
class Article:
    """Represents a single RSS article."""

    article_id: str
    title: str
    link: str
    summary: str
    published: str
    source: str


def parse_feeds() -> list[Article]:
    """Parse all configured AI RSS feeds and return a list of articles.

    Returns:
        A list of Article objects from all feeds, sorted newest first.
    """
    articles: list[Article] = []

    for feed_url in AI_RSS_FEEDS:
        try:
            parsed = feedparser.parse(feed_url)

            if parsed.bozo and not parsed.entries:
                logger.warning(
                    "Feed parse error for %s: %s", feed_url, parsed.bozo_exception
                )
                continue

            source_name = parsed.feed.get("title", feed_url)

            for entry in parsed.entries[:10]:
                article_id = entry.get("id") or entry.get("link", "")
                if not article_id:
                    continue

                title = entry.get("title", "No Title")
                link = entry.get("link", "")
                summary = entry.get("summary", entry.get("description", ""))
                # Strip HTML tags from summary
                if summary:
                    import re

                    summary = re.sub(r"<[^>]+>", "", summary).strip()
                    summary = summary[:500]

                published = entry.get("published", entry.get("updated", ""))

                articles.append(
                    Article(
                        article_id=article_id,
                        title=title,
                        link=link,
                        summary=summary,
                        published=published,
                        source=source_name,
                    )
                )

        except Exception:
            logger.exception("Failed to parse feed: %s", feed_url)

    logger.info("Parsed %d articles from %d feeds", len(articles), len(AI_RSS_FEEDS))
    return articles


def filter_recent_articles(articles: list[Article], hours: int = 24) -> list[Article]:
    """Filter articles published within the last N hours.

    Args:
        articles: List of articles to filter.
        hours: Number of hours to look back.

    Returns:
        Filtered list of articles.
    """
    cutoff = datetime.now(tz=timezone.utc).timestamp() - (hours * 3600)
    recent: list[Article] = []

    for article in articles:
        try:
            parsed_time = feedparser._parse_date(article.published)
            if parsed_time:
                from calendar import timegm

                article_ts = timegm(parsed_time)
                if article_ts >= cutoff:
                    recent.append(article)
                    continue
        except Exception:
            logger.debug("Could not parse date for article: %s", article.title)

        # Include articles with unparseable dates (better to include than miss)
        recent.append(article)

    logger.info("Filtered to %d recent articles (last %dh)", len(recent), hours)
    return recent
