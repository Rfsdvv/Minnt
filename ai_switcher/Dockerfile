FROM python:3.11-slim

# Нужен docker CLI для рестарта майнеров при переключении алгоритма
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && curl -fsSL https://get.docker.com | sh \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY switcher.py .

# Запускаем без буферизации чтобы логи были видны сразу
CMD ["python", "-u", "switcher.py"]
