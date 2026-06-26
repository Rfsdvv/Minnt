# Mining Auto-Setup — AI Profit Switcher

Автоматический майнинг с AI переключением на самую прибыльную монету.  
Работает на любом Linux с Docker. CPU + GPU (NVIDIA и AMD).

## Быстрый старт

```bash
git clone https://github.com/Rfsdvv/Minnt.git
cd Minnt
sudo bash install.sh
```

Скрипт установки:
- Устанавливает Docker (если нет)
- Определяет тип GPU (NVIDIA / AMD / нет)
- Спрашивает адрес кошелька
- Запускает майнинг

## Как работает AI Switcher

Каждые 30 минут:
1. Получает данные с WhatToMine и CoinGecko
2. Сравнивает прибыльность всех GPU монет
3. Если найдена монета прибыльнее на 5%+ — переключает майнер автоматически

**CPU** → MoneroOcean (пул сам переключает алгоритм, выплата в XMR)  
**GPU** → lolMiner с авто-выбором: Ergo, ETC, Ravencoin, Kaspa, Alephium

## Мониторинг

```bash
# AI решения
docker logs -f mining-ai-switcher

# CPU майнер
docker logs -f mining-cpu

# GPU майнер
docker logs -f mining-nvidia   # или mining-amd

# Все сразу
docker compose ps
```

## Остановить

```bash
docker compose down
```

## Обновить

```bash
git pull && docker compose build && docker compose up -d
```
