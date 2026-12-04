FROM python:3.12-slim

# Часовой пояс (TZ переопределяется из окружения в docker-compose)
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Europe/Moscow \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN pip install --no-cache-dir poetry==2.3.2

# Сначала только манифесты: слой с зависимостями кешируется
COPY pyproject.toml poetry.lock ./
RUN poetry config virtualenvs.create false \
    && poetry install --only main --no-interaction --no-ansi

COPY app ./app

# Секреты не запекаются в образ: BOT_TOKEN и OWNER_TELEGRAM_ID приходят из .env (N3)
CMD ["python", "-m", "app"]
