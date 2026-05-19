"""APScheduler-based daily pipeline for autonomous news aggregation.

Runs a background task every 24 hours to aggregate AI news and GitHub
repositories, translate them to Iraqi Arabic, and send to Telegram.
"""

import logging
import os
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from gemini_api import translate_and_summarize_batch
from github_api import search_recent_ai_repos
from rss_parser import filter_recent_articles, parse_feeds
from state_manager import (
    is_article_processed,
    is_repo_processed,
    mark_articles_processed,
    mark_repos_processed,
    update_last_run,
)
from telegram_handlers import send_message

logger = logging.getLogger(__name__)

CHAT_ID = os.environ.get("CHAT_ID", "")
BATCH_SIZE = 7


def _run_daily_pipeline() -> None:
    """Execute the full daily aggregation pipeline.

    Steps:
    1. Parse RSS feeds for AI news.
    2. Fetch recent AI repos from GitHub.
    3. Filter out already-processed items.
    4. Batch items and translate via Gemini.
    5. Send translated summaries to Telegram.
    6. Update state to prevent duplicates.
    """
    if not CHAT_ID:
        logger.error("CHAT_ID not set, skipping daily pipeline")
        return

    try:
        _execute_pipeline()
    except Exception:
        logger.exception("Daily pipeline failed — will retry next cycle")


def _execute_pipeline() -> None:
    """Inner pipeline logic, wrapped by _run_daily_pipeline for safety."""
    logger.info("=== Starting daily aggregation pipeline ===")

    # --- Phase 1: Collect RSS articles ---
    all_articles = parse_feeds()
    recent_articles = filter_recent_articles(all_articles, hours=24)
    new_articles = [
        a for a in recent_articles if not is_article_processed(a.article_id)
    ]
    logger.info("New articles to process: %d", len(new_articles))

    # --- Phase 2: Collect GitHub repos ---
    all_repos = search_recent_ai_repos(max_results=30)
    new_repos = [r for r in all_repos if not is_repo_processed(r.repo_id)]
    logger.info("New repos to process: %d", len(new_repos))

    # --- Phase 3: Process articles in batches ---
    if new_articles:
        article_batches = _create_batches(
            [
                {
                    "title": a.title,
                    "description": a.summary,
                    "url": a.link,
                }
                for a in new_articles
            ],
            BATCH_SIZE,
        )

        for batch_num, batch in enumerate(article_batches, 1):
            logger.info(
                "Processing article batch %d/%d", batch_num, len(article_batches)
            )
            header = f"📰 *أخبار الذكاء الاصطناعي - الدفعة {batch_num}*\n\n"
            translated = translate_and_summarize_batch(batch)
            if translated:
                send_message(CHAT_ID, header + translated)

        mark_articles_processed([a.article_id for a in new_articles])
    else:
        logger.info("No new articles to process")

    # --- Phase 4: Process repos in batches ---
    if new_repos:
        repo_batches = _create_batches(
            [
                {
                    "title": r.name,
                    "description": f"{r.description} | ⭐ {r.stars} | {r.language}",
                    "url": r.html_url,
                }
                for r in new_repos
            ],
            BATCH_SIZE,
        )

        for batch_num, batch in enumerate(repo_batches, 1):
            logger.info("Processing repo batch %d/%d", batch_num, len(repo_batches))
            header = f"🛠️ *أدوات GitHub جديدة - الدفعة {batch_num}*\n\n"
            translated = translate_and_summarize_batch(batch)
            if translated:
                send_message(CHAT_ID, header + translated)

        mark_repos_processed([r.repo_id for r in new_repos])
    else:
        logger.info("No new repos to process")

    # --- Phase 5: Update state ---
    update_last_run()

    total = len(new_articles) + len(new_repos)
    logger.info("=== Pipeline complete: processed %d items ===", total)

    if total == 0:
        send_message(
            CHAT_ID,
            "📭 *تحديث يومي:* ما كو أخبار أو أدوات جديدة اليوم.",
        )


def _create_batches(items: list[dict], batch_size: int) -> list[list[dict]]:
    """Split items into batches of a given size.

    Args:
        items: List of items to batch.
        batch_size: Maximum items per batch.

    Returns:
        List of batches.
    """
    return [items[i : i + batch_size] for i in range(0, len(items), batch_size)]


def start_scheduler() -> BackgroundScheduler:
    """Create and start the APScheduler background scheduler.

    The pipeline runs immediately on start, then every 24 hours.

    Returns:
        The running BackgroundScheduler instance.
    """
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        _run_daily_pipeline,
        trigger="interval",
        hours=24,
        id="daily_ai_pipeline",
        name="Daily AI News Aggregation Pipeline",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("Scheduler started: daily pipeline every 24 hours")

    # Schedule initial run 30s after startup so the bot is fully ready
    run_at = datetime.now(tz=timezone.utc) + timedelta(seconds=30)
    scheduler.add_job(
        _run_daily_pipeline,
        trigger="date",
        run_date=run_at,
        id="initial_pipeline_run",
        name="Initial Pipeline Run",
    )
    logger.info("Initial pipeline execution scheduled for %s", run_at.isoformat())

    return scheduler
