FROM python:3.11-slim

WORKDIR /app

# Copy and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app.py .
COPY rss_parser.py .
COPY github_api.py .
COPY gemini_api.py .
COPY state_manager.py .
COPY telegram_handlers.py .
COPY scheduler.py .

# Create a writable directory for history.json state persistence
RUN mkdir -p /app/data && chmod 777 /app/data

# Environment variables (set via HF Spaces secrets)
ENV TELEGRAM_TOKEN=""
ENV GEMINI_API_KEY=""
ENV CHAT_ID=""
ENV GITHUB_TOKEN=""
ENV BOT_DATA_DIR="/app/data"
ENV PYTHONUNBUFFERED=1

EXPOSE 7860

CMD ["python", "app.py"]
