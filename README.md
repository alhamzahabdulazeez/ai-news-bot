---
title: AI News Bot
emoji: 🤖
colorFrom: blue
colorTo: indigo
sdk: docker
pinned: false
---

# AI News Bot 🤖

AI and technology news aggregator for Telegram. The bot collects news and developer resources, then summarizes them in Iraqi Arabic dialect.

## Features

- Scheduled AI and technology news, GitHub projects, and other developer resources.
- On-demand commands for trending projects, daily news, launches, deals, papers, models, and more.
- Multi-provider LLM failover, with xAI (Grok) tried first whenever `XAI_API_KEY` is configured.
- `/providers` reports configured providers with live health and latency.
- Persistent SQLite state for saved items and deduplication.

## Project structure

| File or directory | Purpose |
|---|---|
| `app.py` | Main application entry point and bot orchestration |
| `deals.py` | Deal and offer discovery |
| `gemini_api.py` | Gemini summarization and translation integration |
| `github_api.py` | GitHub project discovery |
| `rss_parser.py` | RSS feed parsing |
| `scheduler.py` | Scheduled news aggregation jobs |
| `state_manager.py` | Persistent application state |
| `telegram_handlers.py` | Telegram command and message handlers |
| `tests/` | Unit tests |

## LLM providers

Providers are attempted in this order; unavailable or failing providers are skipped so the next configured provider can be used:

1. xAI / Grok (`XAI_API_KEY`)
2. Groq (`GROQ_API_KEY`)
3. Gemini (`GEMINI_API_KEY`)
4. OpenRouter (`OPENROUTER_API_KEY`)
5. Cerebras (`CEREBRAS_API_KEY`)
6. Mistral (`MISTRAL_API_KEY`)

Set `XAI_MODEL` to choose an xAI model. It defaults to `grok-3-mini`. The `/providers` command shows live provider health and latency.

## Deployment with Docker

Configure `TELEGRAM_TOKEN`, `CHAT_ID`, and at least one LLM provider key. For persistent state, mount a host directory at `/app/data`:

```bash
docker build -t ai-news-bot .
mkdir -p ./bot-data
docker run -d --restart unless-stopped \
  --name ai-news-bot \
  -v "$PWD/bot-data:/app/data" \
  -e TELEGRAM_TOKEN="your-telegram-token" \
  -e CHAT_ID="your-chat-id" \
  -e XAI_API_KEY="your-xai-key" \
  -e XAI_MODEL="grok-3-mini" \
  -e GROQ_API_KEY="your-groq-key" \
  -e GEMINI_API_KEY="your-gemini-key" \
  ai-news-bot
```

Add any other provider keys as needed to enable failover. The data volume preserves the SQLite database across container restarts and rebuilds.

To run directly with Python, install the packages in `requirements.txt`, set the same environment variables, and start the bot:

```bash
python app.py
```

## Useful commands

| Command | Description |
|---|---|
| `/status` | Show bot status and configured providers |
| `/providers` | Check live provider health and latency |
| `/daily_ai` | Send the daily AI news summary |
| `/trending` | Find trending AI repositories |
| `/launches` | Show recent tool launches |
| `/freebies` | Find free developer resources |
| `/free_apis` | Discover free model APIs |

## License

MIT License. See [`LICENSE`](LICENSE).
