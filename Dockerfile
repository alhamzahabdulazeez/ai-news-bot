FROM python:3.11-slim

WORKDIR /app

# System deps: ffmpeg is needed by yt-dlp as a fallback merger
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code (single-file monolith)
COPY app.py .

# Data dir — MUST be mounted from the host to survive container restarts.
# Without a host volume the SQLite dedup DB resets on every restart,
# causing every item to look "new" and be re-broadcast.
# Correct run command:
#   docker run -d --restart unless-stopped \
#     -v /root/bot-data:/app/data \
#     --env-file .env ai-news-bot
RUN mkdir -p /app/data
VOLUME /app/data

ENV TELEGRAM_TOKEN=""
ENV GROQ_API_KEY=""
ENV CHAT_ID=""
ENV GITHUB_TOKEN=""
ENV BOT_DATA_DIR="/app/data"
ENV PYTHONUNBUFFERED=1

CMD ["python", "app.py"]
