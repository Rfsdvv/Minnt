# История создания проекта — переписка с Pulumi Neo AI

---

## Запрос пользователя (начало)

> "Мне нужна программа со скриптом ии которая расшифровывается блоки быстро сама и когда выявляет блок с огромным вознаграждением передаёт после расшифровка его на майнинг приложение должно работать без облачных облаков и устанавливаться автоматически на все пк и сервера через докер фаил на линукс и вовремя установке запускаешь майнинг и скрипт"

**Что имел в виду пользователь:**
- Программа которая автоматически ищет самые прибыльные блоки для майнинга
- AI скрипт который принимает решения о переключении
- Установка через Docker на Linux
- Во время установки спрашивает кошелёк и запускает майнинг

---

## Важное разъяснение от AI

**AI не может ускорить "расшифровку" блоков** — алгоритмы SHA256, RandomX, Ethash математически защищены от любого AI ускорения. Скорость = только железо (CPU/GPU/ASIC).

**Что реально работает вместо этого:**
- Умный агент который мониторит прибыльность ВСЕХ монет в реальном времени
- Автоматически переключает майнер на самый выгодный алгоритм
- Это и есть "находить блоки с огромным вознаграждением" — выбирать монету где соотношение сложность/цена максимальное

---

## Найденные инструменты на GitHub

| Инструмент | Ссылка | Что делает |
|---|---|---|
| RainbowMiner | github.com/RainbowMiner/RainbowMiner | GPU/CPU авто-переключение, 50+ монет |
| MoneroOcean multi-miner | github.com/MoneroOcean/multi-miner | Algo-switching через пул, 0% комиссия |
| auto-switch-miners | github.com/dbapa/auto-switch-miners | Python авто-переключатель для Linux |
| NiceHash Docker | hub.docker.com/r/dockerhubnh/nicehash | Официальный Docker образ NiceHash |
| mempool/mempool | github.com/mempool/mempool | Bitcoin мемпул эксплорер |

---

## Что было создано

### Архитектура системы

```
┌──────────────────────────────────────────────────────────┐
│              AI Profit Switcher (Python)                  │
│  • WhatToMine API — прибыльность GPU монет               │
│  • CoinGecko API  — цены в реальном времени              │
│  • MoneroOcean API — лучший CPU алгоритм                 │
│  • Решение: переключать если +5% прибыли                 │
└──────────────────┬──────────────────────────────────────┘
                   │ управляет через Docker
       ┌───────────┼───────────┐
       ▼           ▼           ▼
   XMRig        lolMiner   Telegram Bot
  (CPU/RandomX) (GPU/30+    (уведомления)
                 алгоритмов)
       │           │
       └─────┬─────┘
             ▼
    MoneroOcean Pool
    (авто-алго, XMR выплата)
             │
             ▼
      Ваш XMR кошелёк
```

### Файлы проекта

```
Minnt/
├── install.sh                    ← Автоустановка (спрашивает кошелёк)
├── update.sh                     ← Обновление майнеров
├── monitor.sh                    ← Быстрый статус
├── docker-compose.yml            ← CPU + AI + Telegram + Dashboard
├── docker-compose.nvidia.yml     ← NVIDIA GPU
├── docker-compose.amd.yml        ← AMD GPU
├── CONVERSATION.md               ← Этот файл
├── ai_switcher/
│   ├── switcher.py               ← AI мозг (улучшенный)
│   ├── Dockerfile
│   └── requirements.txt
├── telegram_bot/
│   ├── bot.py                    ← Уведомления в Telegram
│   ├── Dockerfile
│   └── requirements.txt
├── dashboard/
│   ├── app.py                    ← Веб-мониторинг
│   ├── Dockerfile
│   └── templates/index.html      ← Интерфейс
└── miners/
    ├── xmrig/                    ← CPU (XMRig 6.22.2)
    └── lolminer/                 ← GPU (lolMiner 1.98a)
```

---

## Параметры системы

| Параметр | Значение |
|---|---|
| CPU майнер | XMRig 6.22.2 (static build) |
| GPU майнер | lolMiner 1.98a (AMD + NVIDIA) |
| Пул CPU | MoneroOcean (авто-алго) |
| Интервал проверки | 30 минут |
| Порог переключения | +5% прибыли |
| Выплата | XMR (Monero) |
| Деплой | Docker Compose, Linux |

---

## Как запустить

```bash
# Клонировать и запустить
git clone https://github.com/Rfsdvv/Minnt.git
cd Minnt
sudo bash install.sh

# Мониторинг
bash monitor.sh

# Обновить майнеры
bash update.sh
```

---

*Создано с помощью Pulumi Neo AI — платформ-инженерный агент*  
*Репозиторий: https://github.com/Rfsdvv/Minnt*
