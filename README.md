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

- **Scheduled broadcasts:** Daily news (RSS), GitHub tools, ArXiv papers, HuggingFace trending models, Reddit AI deals — all summarised in Iraqi Arabic via multi-provider LLM failover.
- **On-demand commands:** `/sendnews`, `/sendtools`, `/senddeals`, `/sendpapers`, `/sendmodels`, `/breaking`.
- **Smart chat:** Conversational assistant with per-user memory (`/chat`).
- **Voice transcription:** Whisper via Groq API (falls back gracefully if Groq is unavailable).
- **Media download:** YouTube audio via Piped/Invidious/yt-dlp fallback chain (`/dl`).
- **GitHub repo fetch:** Sends full source as a text file via gitingest.com.
- **Deduplication:** SQLite database with URL + title normalisation; GitHub repos deduped by stable numeric repo ID. Never re-broadcasts an item across restarts.
- **Diagnostics:** `/dbstats` shows dedup row counts; `/providers` shows live LLM provider health in Iraqi Arabic.

## Architecture

Single-file monolith (`app.py`). All features live in one file to keep deployment simple.

| Layer | Description |
|-------|-------------|
| Database | Thread-safe SQLite (`check_same_thread=False` + `threading.Lock`); WAL mode |
| LLM | Multi-provider failover via unified OpenAI-compatible API; ordered by health + latency |
| Providers | Groq, Gemini AI Studio, OpenRouter, Cerebras, Mistral — all free tiers |
| Sources | RSS (feedparser), GitHub REST, Reddit JSON, ArXiv Atom, HuggingFace Hub |
| Publishers | One function per content type; mark-after-send dedup pattern |
| Scheduler | APScheduler BackgroundScheduler, UTC cron jobs + 4-hourly provider health check |
| Handlers | pyTelegramBotAPI long polling with auto-restart |

## Deployment on a VPS (systemd — live configuration)

The live bot runs as a **systemd service** (`aibot.service`) inside a Python virtualenv on a DigitalOcean VPS. This is the authoritative deployment method.

```
/opt/ai-bot/ai-news-bot/
├── app.py          ← entry point the service runs
├── .env            ← all secrets (EnvironmentFile= in the unit)
├── bot_env/        ← virtualenv (pip install -r requirements.txt here)
└── data/           ← SQLite dedup DB lives here (persists across restarts)
```

**`.env` schema** (place at `/opt/ai-bot/ai-news-bot/.env`):

```
TELEGRAM_TOKEN=<token from @BotFather>
CHAT_ID=<target channel or group ID>
GROQ_API_KEY=<from console.groq.com>
GEMINI_API_KEY=<optional – from aistudio.google.com>
OPENROUTER_API_KEY=<optional – from openrouter.ai>
CEREBRAS_API_KEY=<optional – from inference.cerebras.ai>
MISTRAL_API_KEY=<optional – from console.mistral.ai>
GITHUB_TOKEN=<optional PAT for higher GitHub rate limits>
BOT_DATA_DIR=/opt/ai-bot/ai-news-bot/data
```

**Example systemd unit** (`/etc/systemd/system/aibot.service`):

```ini
[Unit]
Description=AI News Telegram Bot
After=network.target

[Service]
User=root
WorkingDirectory=/opt/ai-bot/ai-news-bot
EnvironmentFile=/opt/ai-bot/ai-news-bot/.env
ExecStart=/opt/ai-bot/ai-news-bot/bot_env/bin/python app.py
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

After editing `.env` or `app.py`:

```bash
systemctl restart aibot.service
systemctl status aibot.service
journalctl -u aibot.service -n 40 --no-pager
```

Send `/dbstats` in Telegram after a restart to confirm dedup row counts survived.

---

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
  -e GEMINI_API_KEY=<your_gemini_key> \
  -e OPENROUTER_API_KEY=<your_openrouter_key> \
  -e CEREBRAS_API_KEY=<your_cerebras_key> \
  -e MISTRAL_API_KEY=<your_mistral_key> \
  -e CHAT_ID=<your_channel_id> \
  -e GITHUB_TOKEN=<optional_pat> \
  --name ai-news-bot \
  ai-news-bot
```

**Why the volume mount matters:** The SQLite dedup database lives at `/app/data/ai_os.sqlite3`. Without `-v /root/bot-data:/app/data` the file exists only inside the container and is lost on every `docker run` or rebuild, resetting dedup state and causing every item to be re-broadcast as "new".

After a restart, run `/dbstats` in your Telegram chat to confirm the row counts survived.

## Required Secrets / Environment Variables

At least one LLM provider key is required. The bot uses whichever providers you configure, in priority order, with automatic failover.

| Variable | Required | Description | Free tier |
|----------|----------|-------------|-----------|
| `TELEGRAM_TOKEN` | Yes | Bot token from [@BotFather](https://t.me/BotFather) | — |
| `CHAT_ID` | Yes | Target Telegram channel or chat ID | — |
| `GROQ_API_KEY` | Recommended | Priority 1 — LLM completions + Whisper transcription | console.groq.com |
| `GEMINI_API_KEY` | Optional | Priority 2 — Gemini 2.0 Flash via AI Studio | aistudio.google.com |
| `OPENROUTER_API_KEY` | Optional | Priority 3 — Llama 3.3 70B (`:free` tier) | openrouter.ai |
| `CEREBRAS_API_KEY` | Optional | Priority 4 — Llama 3.3 70B on Cerebras hardware | inference.cerebras.ai |
| `MISTRAL_API_KEY` | Optional | Priority 5 — Mistral Nemo (open weights, free tier) | console.mistral.ai |
| `GITHUB_TOKEN` | No | GitHub PAT — raises API rate limit from 10 to 30 req/min | — |
| `BOT_DATA_DIR` | No | Override data dir (default: `/app/data`) | — |

## Scheduled Jobs (UTC)

| Time | Job |
|------|-----|
| 09:00 | AI news bulletin (RSS) |
| 10:00 | New GitHub AI tools |
| 11:00 | ArXiv CS.AI papers |
| 12:00 | Free AI deals (Reddit) |
| 13:00 | Trending HuggingFace models |
| Every 4h | Provider health validation (revives dead nodes, pings active nodes) |

## Commands

| Command | Description |
|---------|-------------|
| `/start` | Start / welcome |
| `/status` | Bot health + active LLM provider IDs |
| `/dbstats` | Dedup DB row counts (verify persistence after restart) |
| `/providers` | Live LLM provider health: status, latency, rate-limit timers |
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

### For systemd deployments
1. **Single instance:** Run `ps aux | grep app.py` — only one process should appear. Two processes against the same token/DB cause duplicate posts.
2. **Verify persistence after any restart:** Send `/dbstats` — row counts should match pre-restart values.
3. **Add provider keys at your own pace:** Edit `.env` and `systemctl restart aibot.service`. Use `/providers` to confirm each key activated its node.
4. **Rotate leaked credentials (owner only — Claude cannot touch credential values):**
   - Telegram token: go to [@BotFather](https://t.me/BotFather), use `/revoke`, then update `TELEGRAM_TOKEN` in `.env`.
   - Groq key: revoke at [console.groq.com](https://console.groq.com), issue a new key, update `GROQ_API_KEY` in `.env`.
   - After updating `.env`: `systemctl restart aibot.service`.

### For Docker deployments
1. **Volume mount:** Always run with `-v /root/bot-data:/app/data` (see above).
2. **Single instance:** Confirm only one container runs against your bot token (`docker ps`). Two instances sharing one token cause double-posting.
3. **Verify persistence after any restart:** Send `/dbstats` — row counts should match pre-restart values.
4. **Add provider keys at your own pace:** The bot starts with just `GROQ_API_KEY`. Add the others as env vars when convenient — each adds a failover node. Use `/providers` to confirm they're active.

## License

Private repository.
