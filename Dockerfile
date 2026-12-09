FROM python:3.11-slim

WORKDIR /app

# System deps: ffmpeg is needed by yt-dlp as a fallback merger
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code (single-file monolith)
COPY app.py .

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

CMD ["python", "app.py"]
