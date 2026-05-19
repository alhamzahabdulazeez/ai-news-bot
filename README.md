---
title: AI News Bot
emoji: 🤖
colorFrom: blue
colorTo: indigo
sdk: docker
pinned: false
---

# AI News Bot 🤖

Autonomous Telegram bot for AI news aggregation and GitHub tool searching,
deployed on [Hugging Face Spaces](https://huggingface.co/spaces/halhdoshy/ai-news-bot).

## Features

- **Daily Pipeline:** Aggregates AI news from 8+ RSS feeds and GitHub trending repos,
  translates to Iraqi Arabic via Gemini 2.5 Flash, and posts to Telegram automatically.
- **On-Demand Search:** Send a tool description to the bot and get the top 3 GitHub
  results translated and summarized in Iraqi Arabic.
- **Dedup:** Tracks processed items in `history.json` to prevent duplicate posts.
- **Batching:** Groups 5-10 items per Gemini API call for rate-limit efficiency.

## Architecture

| Module | Responsibility |
|--------|---------------|
| `rss_parser.py` | Parses major AI/ML RSS feeds |
| `github_api.py` | GitHub REST API search |
| `gemini_api.py` | Batched translation/summarization via Gemini |
| `state_manager.py` | Thread-safe history tracking |
| `telegram_handlers.py` | Bot commands and search handler |
| `scheduler.py` | APScheduler 24h background pipeline |
| `app.py` | Entry point |

## Deployment

### Hugging Face Spaces (Docker)

Set these secrets in your Space settings:

| Secret | Description |
|--------|------------|
| `TELEGRAM_TOKEN` | Bot token from [@BotFather](https://t.me/BotFather) |
| `GEMINI_API_KEY` | Google AI Studio API key |
| `CHAT_ID` | Target Telegram chat ID |

The GitHub Actions workflow automatically syncs `main` to the HF Space on every push.

### Local Development

```bash
# Create .env with your secrets
echo "TELEGRAM_TOKEN=your_token" > .env
echo "GEMINI_API_KEY=your_key" >> .env
echo "CHAT_ID=your_chat_id" >> .env

# Run with Docker
docker build -t ai-news-bot .
docker run --env-file .env ai-news-bot
```

## License

Private repository.
