#!/usr/bin/env python3
"""
AI Mining Profit Switcher
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Каждые N минут:
  1. Получает актуальную прибыльность монет (WhatToMine + CoinGecko)
  2. Определяет лучший алгоритм для CPU и GPU отдельно
  3. Если прибыль выросла >5% — переключает майнеры
  4. Пишет все решения в лог с объяснением

Пул по умолчанию: MoneroOcean (авто-алго, выплата XMR)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import os
import time
import logging
import requests
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional

# ─── Конфигурация ───────────────────────────────────────────────────────────
WALLET        = os.getenv("WALLET", "")
WORKER        = os.getenv("WORKER", "worker1")
GPU_TYPE      = os.getenv("GPU_TYPE", "none")        # none | nvidia | amd
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", 1800))  # секунды
# Минимальный выигрыш для переключения (5% = 0.05)
SWITCH_THRESHOLD = float(os.getenv("SWITCH_THRESHOLD", 0.05))
CONFIG_DIR    = Path(os.getenv("CONFIG_DIR", "/config"))

# Имена Docker-контейнеров (должны совпадать с docker-compose)
CPU_CONTAINER  = "mining-cpu"
NVIDIA_CONTAINER = "mining-nvidia"
AMD_CONTAINER    = "mining-amd"

# ─── Таблица GPU монет: {монета: алгоритм для lolMiner, пул, порт} ───────────
GPU_COINS = {
    "Ergo":              {"algo": "AUTOLYKOS2", "pool": "auto.moneroocean.stream", "port": 20128, "coin_id": "ergo"},
    "Ethereum Classic":  {"algo": "ETCHASH",    "pool": "auto.moneroocean.stream", "port": 20128, "coin_id": "ethereum-classic"},
    "Ravencoin":         {"algo": "KAWPOW",     "pool": "auto.moneroocean.stream", "port": 20128, "coin_id": "ravencoin"},
    "Kaspa":             {"algo": "KASPA",      "pool": "pool.acc.kz",             "port": 5555,  "coin_id": "kaspa"},
    "Alephium":          {"algo": "ALPH",       "pool": "auto.moneroocean.stream", "port": 20128, "coin_id": "alephium"},
}

# ─── Логирование ─────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("ai-switcher")

# ─── HTTP запросы ─────────────────────────────────────────────────────────────

def http_get(url: str, timeout: int = 15) -> Optional[dict]:
    """Безопасный GET запрос. Возвращает dict или None при ошибке."""
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "mining-ai-switcher/1.0"})
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        log.warning(f"HTTP ошибка [{url[:60]}]: {e}")
        return None
    except ValueError:
        log.warning(f"JSON ошибка [{url[:60]}]")
        return None


# ─── Данные о прибыльности ───────────────────────────────────────────────────

def get_coin_prices() -> dict:
    """Получает цены монет в USD с CoinGecko."""
    ids = "monero,ergo,ethereum-classic,ravencoin,kaspa,alephium,bitcoin"
    data = http_get(f"https://api.coingecko.com/api/v3/simple/price?ids={ids}&vs_currencies=usd")
    if not data:
        return {}
    return {k: v.get("usd", 0) for k, v in data.items()}


def get_whattomine_coins() -> dict:
    """
    Получает список монет с WhatToMine.
    Возвращает dict: {name: {btc_revenue, algo, ...}}
    """
    data = http_get("https://whattomine.com/coins.json")
    if not data:
        return {}
    return data.get("coins", {})


def get_moneroocean_algo_info() -> Optional[str]:
    """Текущий алгоритм который MoneroOcean назначил майнерам."""
    data = http_get("https://api.moneroocean.stream/info")
    if data:
        return data.get("algo", "rx/0")
    return "rx/0"


def get_moneroocean_profit(wallet: str) -> float:
    """Прибыль от MoneroOcean за последние 24ч (в XMR)."""
    if not wallet:
        return 0.0
    data = http_get(f"https://api.moneroocean.stream/miner/{wallet}/chart/profit/alltime")
    if data and isinstance(data, dict):
        values = list(data.values())
        if values:
            return float(values[-1]) / 1e12  # пикоXMR → XMR
    return 0.0


# ─── AI логика выбора лучшей монеты ──────────────────────────────────────────

def score_gpu_coins(wt_coins: dict, prices: dict) -> list:
    """
    Оценивает GPU монеты по прибыльности.
    Возвращает список [(монета, usd_day, алго_конфиг), ...] от лучшей к худшей.
    """
    results = []

    for coin_name, coin_cfg in GPU_COINS.items():
        coin_id = coin_cfg["coin_id"]

        # Ищем монету в WhatToMine
        wt_entry = None
        for wt_name, wt_data in wt_coins.items():
            if coin_id.lower() in wt_name.lower() or coin_name.lower() in wt_name.lower():
                wt_entry = wt_data
                break

        usd_day = 0.0

        if wt_entry:
            # WhatToMine даёт btc_revenue за 24ч на определённом железе
            btc_rev = float(wt_entry.get("btc_revenue", 0) or 0)
            btc_price = prices.get("bitcoin", 60000)
            usd_day = btc_rev * btc_price
        elif coin_id in prices and prices[coin_id] > 0:
            # Фолбэк: оцениваем по средней сложности
            usd_day = prices[coin_id] * 0.001  # грубая оценка

        if usd_day > 0:
            results.append((coin_name, usd_day, coin_cfg))

    # Сортируем по USD/день (убывание)
    results.sort(key=lambda x: x[1], reverse=True)
    return results


def score_cpu_via_moneroocean(prices: dict, wallet: str) -> float:
    """
    Оценивает CPU прибыль через MoneroOcean в USD/день.
    MoneroOcean сам переключает алгоритм — нам нужна только оценка.
    """
    xmr_per_day = get_moneroocean_profit(wallet)
    xmr_price = prices.get("monero", 150)
    if xmr_per_day > 0:
        return xmr_per_day * xmr_price
    # Если нет истории — возвращаем 0 (новый кошелёк)
    return 0.0


# ─── Управление контейнерами ─────────────────────────────────────────────────

def restart_container(name: str) -> bool:
    """Перезапускает Docker контейнер."""
    try:
        result = subprocess.run(
            ["docker", "restart", name],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0:
            log.info(f"  Контейнер {name} перезапущен")
            return True
        else:
            log.warning(f"  Не удалось перезапустить {name}: {result.stderr.strip()}")
            return False
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        log.warning(f"  Docker команда не выполнена: {e}")
        return False


def write_gpu_config(coin_name: str, coin_cfg: dict) -> None:
    """Записывает конфиг GPU майнера в shared volume."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config_path = CONFIG_DIR / "gpu_config.env"

    content = (
        f"# Автосгенерировано AI switcher {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"ALGO={coin_cfg['algo']}\n"
        f"POOL={coin_cfg['pool']}:{coin_cfg['port']}\n"
        f"COIN={coin_name}\n"
    )
    config_path.write_text(content)
    log.info(f"  Конфиг GPU обновлён: {config_path}")


def get_current_gpu_algo() -> Optional[str]:
    """Читает текущий алгоритм GPU майнера из файла конфига."""
    config_path = CONFIG_DIR / "gpu_config.env"
    if config_path.exists():
        for line in config_path.read_text().splitlines():
            if line.startswith("ALGO="):
                return line.split("=", 1)[1].strip()
    return None


# ─── Главный цикл анализа ────────────────────────────────────────────────────

class AISwitcher:
    def __init__(self):
        self.iteration        = 0
        self.current_gpu_coin: Optional[str]  = None
        self.current_gpu_usd:  float          = 0.0

    def analyze(self) -> None:
        """Один цикл анализа и принятия решений."""
        self.iteration += 1
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        log.info("━" * 60)
        log.info(f"  Анализ #{self.iteration}  |  {now}")
        log.info("━" * 60)

        # 1. Получаем данные
        log.info("Получаю данные о рынке...")
        prices    = get_coin_prices()
        wt_coins  = get_whattomine_coins()
        mo_algo   = get_moneroocean_algo_info()

        if not prices:
            log.warning("Цены не получены (нет интернета?). Пропускаю цикл.")
            return

        # 2. Отчёт о ценах
        xmr_price = prices.get("monero", 0)
        btc_price = prices.get("bitcoin", 0)
        log.info(f"Цены: XMR=${xmr_price:.2f}  BTC=${btc_price:,.0f}")

        # 3. CPU: MoneroOcean (всегда оптимален для CPU RandomX)
        cpu_usd = score_cpu_via_moneroocean(prices, WALLET)
        log.info(f"CPU  → MoneroOcean | алго: {mo_algo} | ~${cpu_usd:.4f}/день (24ч avg)")

        # 4. GPU: анализ монет
        if GPU_TYPE != "none":
            gpu_ranked = score_gpu_coins(wt_coins, prices)

            if gpu_ranked:
                log.info("GPU  → Рейтинг монет:")
                for i, (coin, usd, _) in enumerate(gpu_ranked[:5], 1):
                    marker = " ◀ ЛУЧШИЙ" if i == 1 else ""
                    log.info(f"       {i}. {coin:<22} ${usd:.4f}/день{marker}")

                best_coin, best_usd, best_cfg = gpu_ranked[0]

                # 5. Решение: переключать или нет?
                if self.current_gpu_coin is None:
                    # Первый запуск — просто записываем конфиг
                    log.info(f"РЕШЕНИЕ: Инициализация GPU → {best_coin} ({best_cfg['algo']})")
                    write_gpu_config(best_coin, best_cfg)
                    self._restart_gpu()
                    self.current_gpu_coin = best_coin
                    self.current_gpu_usd  = best_usd

                elif best_coin != self.current_gpu_coin:
                    improvement = (best_usd - self.current_gpu_usd) / max(self.current_gpu_usd, 0.001)

                    if improvement >= SWITCH_THRESHOLD:
                        log.info(
                            f"РЕШЕНИЕ: Переключаю GPU  {self.current_gpu_coin} → {best_coin}  "
                            f"(+{improvement*100:.1f}% прибыли)"
                        )
                        write_gpu_config(best_coin, best_cfg)
                        self._restart_gpu()
                        self.current_gpu_coin = best_coin
                        self.current_gpu_usd  = best_usd
                    else:
                        log.info(
                            f"РЕШЕНИЕ: Продолжаю {self.current_gpu_coin}  "
                            f"(переключение даст только +{improvement*100:.1f}%, порог {SWITCH_THRESHOLD*100:.0f}%)"
                        )
                else:
                    self.current_gpu_usd = best_usd
                    log.info(f"РЕШЕНИЕ: {self.current_gpu_coin} по-прежнему оптимален")
            else:
                log.warning("GPU: не удалось получить данные WhatToMine")
        else:
            log.info("GPU: не обнаружен, только CPU")

        # 6. Итог
        total_est = cpu_usd + (self.current_gpu_usd if GPU_TYPE != "none" else 0)
        log.info(f"Оценка суммарного дохода: ~${total_est:.4f}/день")
        log.info(f"Следующий анализ через {CHECK_INTERVAL // 60} мин")

    def _restart_gpu(self) -> None:
        """Перезапускает нужный GPU контейнер."""
        if GPU_TYPE == "nvidia":
            restart_container(NVIDIA_CONTAINER)
        elif GPU_TYPE == "amd":
            restart_container(AMD_CONTAINER)

    def run(self) -> None:
        """Основной бесконечный цикл."""
        log.info("=" * 60)
        log.info("  AI Mining Profit Switcher  запущен")
        log.info("=" * 60)
        log.info(f"  Кошелёк:  {WALLET[:10]}...{WALLET[-6:] if len(WALLET) > 16 else WALLET}")
        log.info(f"  GPU тип:  {GPU_TYPE}")
        log.info(f"  Интервал: {CHECK_INTERVAL // 60} мин")
        log.info(f"  Порог переключения: {SWITCH_THRESHOLD * 100:.0f}%")
        log.info("=" * 60)

        if not WALLET:
            log.error("WALLET не задан! Установите переменную окружения WALLET.")
            raise SystemExit(1)

        # Небольшая задержка при старте — ждём пока майнеры поднимутся
        log.info("Пауза 30с — ожидаю запуска майнеров...")
        time.sleep(30)

        while True:
            try:
                self.analyze()
            except KeyboardInterrupt:
                log.info("Остановка по Ctrl+C")
                break
            except Exception as exc:
                log.error(f"Ошибка в цикле анализа: {exc}", exc_info=True)

            time.sleep(CHECK_INTERVAL)


# ─── Точка входа ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    switcher = AISwitcher()
    switcher.run()
