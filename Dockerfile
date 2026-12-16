FROM python:3.11-slim

WORKDIR /app

# System deps: ffmpeg is needed by yt-dlp as a fallback merger
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code (main entry + modules)
COPY app.py deals.py ./
# Optional modular helpers (present in repo; safe if unused)
COPY gemini_api.py github_api.py rss_parser.py scheduler.py state_manager.py telegram_handlers.py ./

# Fix broken Arabic UTF-8 encoding in app.py if needed
RUN pip install --no-cache-dir ftfy && python -c "import pathlib, ftfy; p = pathlib.Path('app.py'); p.write_text(ftfy.fix_encoding(p.read_text(encoding='utf-8')), encoding='utf-8')"

# Data dir — on Railway, attach a Railway Volume mounted at /app/data so the
# SQLite dedup DB survives restarts and redeploys. (Docker VOLUME instructions
# are not supported by Railway.)
# For plain Docker use: docker run -v /root/bot-data:/app/data ...
RUN mkdir -p /app/data

ENV TELEGRAM_TOKEN=""
ENV GROQ_API_KEY=""
ENV CHAT_ID=""
ENV GITHUB_TOKEN=""
ENV BOT_DATA_DIR="/app/data"
ENV PYTHONUNBUFFERED=1
ENV PYTHONIOENCODING=utf-8

CMD ["python", "app.py"]
