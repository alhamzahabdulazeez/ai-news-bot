---
title: AI News Bot
emoji: 🤖
colorFrom: blue
colorTo: indigo
sdk: docker
pinned: false
---

# AI News Bot 🤖

Autonomous Telegram bot that aggregates AI news and broadcasts it to a Telegram channel in Iraqi Arabic dialect. Runs as a single-process Python app on a VPS (Docker).

## Features

- **Scheduled broadcasts:** Daily news (RSS), GitHub tools, ArXiv papers, HuggingFace trending models, Reddit AI deals — all summarised in Iraqi Arabic via Groq LLM.
- **On-demand commands:** `/sendnews`, `/sendtools`, `/senddeals`, `/sendpapers`, `/sendmodels`, `/breaking`.
- **Smart chat:** Conversational assistant with per-user memory (`/chat`).
- **Voice transcription:** Whisper via Groq API.
- **Media download:** YouTube audio via Piped/Invidious/yt-dlp fallback chain (`/dl`).
- **GitHub repo fetch:** Sends full source as a text file via gitingest.com.
- **Deduplication:** SQLite database with URL + title normalisation; GitHub repos deduped by stable numeric repo ID. Never re-broadcasts an item across restarts.
- **Diagnostics:** `/dbstats` shows current row counts per dedup table and DB path.

## Architecture

Single-file monolith (`app.py`). All features live in one file to keep deployment simple.

| Layer | Description |
|-------|-------------|
| Database | Thread-safe SQLite (`check_same_thread=False` + `threading.Lock`) |
| LLM | Groq API with ordered model failover (resolved against live model list) |
| Sources | RSS (feedparser), GitHub REST, Reddit JSON, ArXiv Atom, HuggingFace Hub |
| Publishers | One function per content type; mark-after-send dedup pattern |
| Scheduler | APScheduler BackgroundScheduler, UTC cron jobs |
| Handlers | pyTelegramBotAPI long polling with auto-restart |

## Deployment on a VPS (Docker) — Recommended

```bash
# 1. Build the image
docker build -t ai-news-bot .

# 2. Create the host data directory (survives container rebuilds)
mkdir -p /root/bot-data

# 3. Run — the volume mount is REQUIRED for dedup persistence
docker run -d --restart unless-stopped \
  -v /root/bot-data:/app/data \
  -e TELEGRAM_TOKEN=<your_token> \
  -e GROQ_API_KEY=<your_groq_key> \
  -e CHAT_ID=<your_channel_id> \
  -e GITHUB_TOKEN=<optional_pat> \
  --name ai-news-bot \
  ai-news-bot
```

**Why the volume mount matters:** The SQLite dedup database lives at `/app/data/ai_os.sqlite3`. Without `-v /root/bot-data:/app/data` the file exists only inside the container and is lost on every `docker run` or rebuild, resetting dedup state and causing every item to be re-broadcast as "new".

After a restart, run `/dbstats` in your Telegram chat to confirm the row counts survived.

## Required Secrets / Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `TELEGRAM_TOKEN` | Yes | Bot token from [@BotFather](https://t.me/BotFather) |
| `GROQ_API_KEY` | Yes | Groq API key (LLM completions + Whisper transcription) |
| `CHAT_ID` | Yes | Target Telegram channel or chat ID |
| `GITHUB_TOKEN` | No | GitHub PAT — raises API rate limit from 10 to 30 req/min |
| `BOT_DATA_DIR` | No | Override data dir (default: `/app/data`) |

## Scheduled Jobs (UTC)

| Time | Job |
|------|-----|
| 09:00 | AI news bulletin (RSS) |
| 10:00 | New GitHub AI tools |
| 11:00 | ArXiv CS.AI papers |
| 12:00 | Free AI deals (Reddit) |
| 13:00 | Trending HuggingFace models |

## Commands

| Command | Description |
|---------|-------------|
| `/start` | Start / welcome |
| `/status` | Bot health + active LLM models |
| `/dbstats` | Dedup DB row counts (verify persistence after restart) |
| `/chat` | Conversational AI mode |
| `/dl` | Download YouTube audio or media |
| `/build` | Project architecture advisor |
| `/prompt` | Professional prompt engineering |
| `/fetch` | Fetch GitHub repo as text file |
| `/library` | Your saved items |
| `/sendnews` | Trigger news broadcast now |
| `/sendtools` | Trigger GitHub tools broadcast now |
| `/senddeals` | Trigger deals broadcast now |
| `/sendpapers` | Trigger ArXiv papers broadcast now |
| `/sendmodels` | Trigger trending models broadcast now |
| `/breaking` | Breaking AI Agents / LLM news |

## Owner Actions Required

1. **Volume mount:** Always run with `-v /root/bot-data:/app/data` (see above).
2. **Single instance:** Confirm only one container runs against your bot token (`docker ps`). Two instances sharing one token cause double-posting.
3. **Verify persistence after any restart:** Send `/dbstats` — row counts should match pre-restart values.

## License

Private repository.
