#!/usr/bin/env python3
"""
AI Mining Profit Switcher — v2.0
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Улучшения v2.0:
  ✓ История прибыльности — 48 точек (24ч при интервале 30 мин)
  ✓ Анализ трендов — монета растёт или падает?
  ✓ Учёт стоимости электричества — чистая прибыль
  ✓ Чтение хешрейта из API майнеров (XMRig + lolMiner)
  ✓ Оценка стабильности монеты через σ волатильности
  ✓ События в /config/events.json — для Telegram бота
  ✓ Ежедневный отчёт в 09:00
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import os
import time
import math
import json
import logging
import subprocess
import statistics
from datetime import datetime, date
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

import requests

# ─── Конфигурация из окружения ───────────────────────────────────────────────
WALLET          = os.getenv("WALLET", "")
WORKER          = os.getenv("WORKER", "worker1")
GPU_TYPE        = os.getenv("GPU_TYPE", "none")
CHECK_INTERVAL  = int(os.getenv("CHECK_INTERVAL", 1800))
SWITCH_THRESHOLD = float(os.getenv("SWITCH_THRESHOLD", 0.05))   # 5%
CONFIG_DIR      = Path(os.getenv("CONFIG_DIR", "/config"))

# Электричество
POWER_CPU_WATTS      = float(os.getenv("POWER_CPU_WATTS", 65))    # Вт
POWER_GPU_WATTS      = float(os.getenv("POWER_GPU_WATTS", 150))   # Вт
ELECTRICITY_KWH_PRICE = float(os.getenv("ELECTRICITY_KWH_PRICE", 0.10))  # USD/кВт·ч

# Имена контейнеров
CPU_CONTAINER    = "mining-cpu"
NVIDIA_CONTAINER = "mining-nvidia"
AMD_CONTAINER    = "mining-amd"

# История: максимум 48 записей на монету (24ч при интервале 30 мин)
MAX_HISTORY      = 48

# ─── Таблица GPU монет ────────────────────────────────────────────────────────
GPU_COINS: dict[str, dict] = {
    "Ergo":              {"algo": "AUTOLYKOS2", "pool": "auto.moneroocean.stream:20128", "coin_id": "ergo"},
    "Ethereum Classic":  {"algo": "ETCHASH",    "pool": "auto.moneroocean.stream:20128", "coin_id": "ethereum-classic"},
    "Ravencoin":         {"algo": "KAWPOW",     "pool": "auto.moneroocean.stream:20128", "coin_id": "ravencoin"},
    "Kaspa":             {"algo": "KASPA",      "pool": "pool.acc.kz:5555",              "coin_id": "kaspa"},
    "Alephium":          {"algo": "ALPH",       "pool": "auto.moneroocean.stream:20128", "coin_id": "alephium"},
    "Flux":              {"algo": "ZELHASH",    "pool": "auto.moneroocean.stream:20128", "coin_id": "zelcash"},
    "Nexa":              {"algo": "NEXA",       "pool": "auto.moneroocean.stream:20128", "coin_id": "nexa"},
    "Ironfish":          {"algo": "IRONFISH",   "pool": "auto.moneroocean.stream:20128", "coin_id": "iron-fish"},
}

# ─── Логирование ─────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("ai-switcher")


# ─── Типы данных ─────────────────────────────────────────────────────────────

@dataclass
class ProfitRecord:
    """Одна запись прибыльности монеты."""
    timestamp: str        # ISO формат
    usd_gross: float      # USD/день до вычета электричества
    usd_net: float        # USD/день после вычета электричества
    btc_revenue: float    # BTC/день (из WhatToMine)


@dataclass
class MinerStats:
    """Статистика майнера из его HTTP API."""
    hashrate_h: float = 0.0      # хешрейт в H/s
    accepted_shares: int = 0
    rejected_shares: int = 0
    uptime_sec: int = 0
    error: Optional[str] = None


@dataclass
class CoinAnalysis:
    """Полный анализ монеты для принятия решения."""
    name: str
    algo: str
    usd_gross: float             # Валовая прибыль USD/день
    usd_net: float               # Чистая прибыль с учётом электричества
    electricity_cost: float      # Стоимость электричества USD/день
    trend_pct: float             # Тренд в % (>0 растёт, <0 падает)
    stability_score: float       # 0–1 (1 = стабильный)
    final_score: float           # Итоговый балл для сравнения
    history_points: int          # Количество исторических точек


@dataclass
class SwitcherState:
    """Постоянное состояние switcher'а между циклами."""
    current_gpu_coin: Optional[str] = None
    current_gpu_score: float = 0.0
    last_daily_report: Optional[str] = None   # дата последнего отчёта
    history: dict[str, list[dict]] = field(default_factory=dict)
    total_switches: int = 0
    start_time: str = field(default_factory=lambda: datetime.now().isoformat())


# ─── HTTP запросы ─────────────────────────────────────────────────────────────

def http_get(url: str, timeout: int = 15) -> Optional[dict]:
    """GET запрос. Возвращает dict или None при ошибке."""
    try:
        resp = requests.get(url, timeout=timeout,
                            headers={"User-Agent": "mining-ai-switcher/2.0"})
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]
    except Exception as e:
        log.debug(f"HTTP [{url[:55]}]: {e}")
        return None


# ─── Получение рыночных данных ────────────────────────────────────────────────

def get_coin_prices() -> dict[str, float]:
    """Цены монет в USD с CoinGecko."""
    ids = "monero,ergo,ethereum-classic,ravencoin,kaspa,alephium,zelcash,iron-fish,nexa,bitcoin"
    data = http_get(f"https://api.coingecko.com/api/v3/simple/price?ids={ids}&vs_currencies=usd")
    if not data:
        return {}
    return {k: float(v.get("usd", 0)) for k, v in data.items()}


def get_whattomine_coins() -> dict[str, dict]:
    """Прибыльность монет с WhatToMine."""
    data = http_get("https://whattomine.com/coins.json")
    if not data:
        return {}
    return data.get("coins", {})  # type: ignore[return-value]


def get_moneroocean_algo() -> str:
    """Текущий алгоритм MoneroOcean для CPU."""
    data = http_get("https://api.moneroocean.stream/info")
    if data:
        return str(data.get("algo", "rx/0"))
    return "rx/0"


def get_moneroocean_profit_xmr(wallet: str) -> float:
    """Прибыль CPU за последние 24ч в XMR."""
    if not wallet:
        return 0.0
    data = http_get(f"https://api.moneroocean.stream/miner/{wallet}/chart/profit/alltime")
    if data and isinstance(data, dict):
        values = [float(v) for v in data.values() if v]
        if values:
            # Последняя точка в пикоXMR → XMR
            return values[-1] / 1e12
    return 0.0


# ─── Статистика майнеров из их HTTP API ──────────────────────────────────────

def get_xmrig_stats() -> MinerStats:
    """Читает статистику из XMRig API (порт 13337)."""
    data = http_get("http://mining-cpu:13337/2/summary", timeout=5)
    if not data:
        return MinerStats(error="недоступен")
    try:
        hs = data.get("hashrate", {})
        hr = float(hs.get("total", [0])[0] or 0)
        res = data.get("results", {})
        return MinerStats(
            hashrate_h=hr,
            accepted_shares=int(res.get("shares_good", 0)),
            rejected_shares=int(res.get("shares_total", 0)) - int(res.get("shares_good", 0)),
            uptime_sec=int(data.get("uptime", 0)),
        )
    except Exception:
        return MinerStats(error="ошибка парсинга")


def get_lolminer_stats() -> MinerStats:
    """Читает статистику из lolMiner API (порт 16000)."""
    container = NVIDIA_CONTAINER if GPU_TYPE == "nvidia" else AMD_CONTAINER
    data = http_get(f"http://{container}:16000", timeout=5)
    if not data:
        return MinerStats(error="недоступен")
    try:
        session = data.get("Session", {})
        gpus = data.get("GPUs", [{}])
        total_hr = sum(float(g.get("Performance", {}).get("Hashrate [H/s]", 0)) for g in gpus)
        return MinerStats(
            hashrate_h=total_hr,
            accepted_shares=int(session.get("Accepted", 0)),
            rejected_shares=int(session.get("Rejected", 0)),
            uptime_sec=int(session.get("Uptime", 0)),
        )
    except Exception:
        return MinerStats(error="ошибка парсинга")


# ─── Электричество ────────────────────────────────────────────────────────────

def calc_electricity_cost(include_gpu: bool = False) -> float:
    """Стоимость электричества в USD/день."""
    watts = POWER_CPU_WATTS
    if include_gpu:
        watts += POWER_GPU_WATTS
    kwh_per_day = (watts / 1000.0) * 24.0
    return kwh_per_day * ELECTRICITY_KWH_PRICE


# ─── История и тренды ────────────────────────────────────────────────────────

def add_to_history(history: dict[str, list[dict]],
                   coin: str,
                   record: ProfitRecord) -> None:
    """Добавляет запись в историю монеты, удаляя старые."""
    if coin not in history:
        history[coin] = []
    history[coin].append(asdict(record))
    # Храним только последние MAX_HISTORY точек
    if len(history[coin]) > MAX_HISTORY:
        history[coin] = history[coin][-MAX_HISTORY:]


def calc_trend(records: list[dict]) -> float:
    """
    Вычисляет тренд прибыльности в %.
    Сравнивает среднее последних 25% записей с первыми 25%.
    Возвращает: >0 растёт, <0 падает.
    """
    if len(records) < 4:
        return 0.0
    values = [r["usd_net"] for r in records]
    quarter = max(1, len(values) // 4)
    old_avg = statistics.mean(values[:quarter])
    new_avg = statistics.mean(values[-quarter:])
    if old_avg <= 0:
        return 0.0
    return (new_avg - old_avg) / old_avg * 100.0


def calc_stability(records: list[dict]) -> float:
    """
    Оценка стабильности монеты 0–1.
    1 = стабильная, 0 = очень волатильная.
    Считается через коэффициент вариации (σ/μ).
    """
    if len(records) < 3:
        return 0.5   # нейтральная оценка при малом количестве данных
    values = [r["usd_net"] for r in records if r["usd_net"] > 0]
    if not values or statistics.mean(values) <= 0:
        return 0.0
    cv = statistics.stdev(values) / statistics.mean(values)
    # CV=0 → стабильность=1, CV=1 → стабильность≈0.37, CV=2 → стабильность≈0.14
    return float(math.exp(-cv))


def compute_final_score(usd_net: float,
                        trend_pct: float,
                        stability: float) -> float:
    """
    Итоговый балл монеты для сравнения.
    Формула: net_profit × (1 + trend_bonus) × stability_weight
    - trend_bonus: +3% к баллу за каждый процент роста тренда (макс +15%)
    - stability_weight: 0.85–1.0 (нестабильные монеты штрафуются)
    """
    trend_bonus   = min(max(trend_pct * 0.03, -0.15), 0.15)
    stability_w   = 0.85 + stability * 0.15
    return usd_net * (1.0 + trend_bonus) * stability_w


# ─── Анализ GPU монет ─────────────────────────────────────────────────────────

def analyze_gpu_coins(wt_coins: dict,
                      prices: dict[str, float],
                      history: dict[str, list[dict]]) -> list[CoinAnalysis]:
    """Полный анализ всех GPU монет. Возвращает список от лучшей к худшей."""
    elec = calc_electricity_cost(include_gpu=True)
    results: list[CoinAnalysis] = []

    for coin_name, coin_cfg in GPU_COINS.items():
        coin_id  = coin_cfg["coin_id"]
        btc_rev  = 0.0
        usd_gross = 0.0

        # Ищем монету в WhatToMine
        for wt_name, wt_data in wt_coins.items():
            if coin_id.lower() in wt_name.lower() or coin_name.lower() in wt_name.lower():
                btc_rev   = float(wt_data.get("btc_revenue", 0) or 0)
                btc_price = prices.get("bitcoin", 60000)
                usd_gross  = btc_rev * btc_price
                break

        # Фолбэк по цене монеты
        if usd_gross <= 0 and coin_id in prices and prices[coin_id] > 0:
            usd_gross = prices[coin_id] * 0.001

        usd_net = max(0.0, usd_gross - elec)

        # Тренд и стабильность из истории
        records   = history.get(coin_name, [])
        trend     = calc_trend(records)
        stability = calc_stability(records)
        score     = compute_final_score(usd_net, trend, stability)

        results.append(CoinAnalysis(
            name=coin_name,
            algo=coin_cfg["algo"],
            usd_gross=usd_gross,
            usd_net=usd_net,
            electricity_cost=elec,
            trend_pct=trend,
            stability_score=stability,
            final_score=score,
            history_points=len(records),
        ))

    results.sort(key=lambda x: x.final_score, reverse=True)
    return results


# ─── События для Telegram бота ────────────────────────────────────────────────

def push_event(event_type: str, message: str, extra: Optional[dict] = None) -> None:
    """
    Записывает событие в /config/events.json.
    Telegram бот читает этот файл и отправляет уведомления.
    """
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    events_path = CONFIG_DIR / "events.json"

    events: list[dict] = []
    if events_path.exists():
        try:
            events = json.loads(events_path.read_text())
        except Exception:
            events = []

    event: dict = {
        "type":      event_type,
        "timestamp": datetime.now().isoformat(),
        "message":   message,
    }
    if extra:
        event.update(extra)

    events.append(event)
    # Храним последние 100 событий
    events = events[-100:]
    events_path.write_text(json.dumps(events, ensure_ascii=False, indent=2))


# ─── Управление контейнерами ─────────────────────────────────────────────────

def restart_container(name: str) -> bool:
    """Перезапускает Docker контейнер."""
    try:
        r = subprocess.run(["docker", "restart", name],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            log.info(f"  Контейнер {name} перезапущен")
            return True
        log.warning(f"  Ошибка рестарта {name}: {r.stderr.strip()}")
        return False
    except Exception as e:
        log.warning(f"  Docker ошибка: {e}")
        return False


def write_gpu_config(coin_name: str, coin_cfg: dict) -> None:
    """Записывает конфиг GPU майнера в shared volume."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config = (
        f"# AI Switcher v2.0 — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"ALGO={coin_cfg['algo']}\n"
        f"POOL={coin_cfg['pool']}\n"
        f"COIN={coin_name}\n"
    )
    (CONFIG_DIR / "gpu_config.env").write_text(config)


def save_state(state: SwitcherState) -> None:
    """Сохраняет состояние в /config/state.json."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CONFIG_DIR / "state.json").write_text(
        json.dumps(asdict(state), ensure_ascii=False, indent=2)
    )


def load_state() -> SwitcherState:
    """Загружает состояние из файла или создаёт новое."""
    path = CONFIG_DIR / "state.json"
    if path.exists():
        try:
            data = json.loads(path.read_text())
            state = SwitcherState()
            state.current_gpu_coin  = data.get("current_gpu_coin")
            state.current_gpu_score = float(data.get("current_gpu_score", 0))
            state.last_daily_report = data.get("last_daily_report")
            state.history           = data.get("history", {})
            state.total_switches    = int(data.get("total_switches", 0))
            state.start_time        = data.get("start_time", datetime.now().isoformat())
            log.info(f"Состояние загружено (switches={state.total_switches})")
            return state
        except Exception as e:
            log.warning(f"Не удалось загрузить state.json: {e}")
    return SwitcherState()


# ─── Форматирование чисел ─────────────────────────────────────────────────────

def fmt_hr(h: float) -> str:
    """Форматирует хешрейт в читаемый вид."""
    if h >= 1e12:
        return f"{h/1e12:.2f} TH/s"
    if h >= 1e9:
        return f"{h/1e9:.2f} GH/s"
    if h >= 1e6:
        return f"{h/1e6:.2f} MH/s"
    if h >= 1e3:
        return f"{h/1e3:.2f} KH/s"
    return f"{h:.0f} H/s"


def fmt_trend(t: float) -> str:
    """Форматирует тренд со стрелкой."""
    if t > 1:
        return f"↑+{t:.1f}%"
    if t < -1:
        return f"↓{t:.1f}%"
    return f"→{t:.1f}%"


# ─── Главный класс ────────────────────────────────────────────────────────────

class AISwitcher:
    def __init__(self) -> None:
        self.state = load_state()

    # ── Один цикл анализа ──────────────────────────────────────────────────

    def analyze(self) -> None:
        now = datetime.now()
        log.info("━" * 62)
        log.info(f"  Анализ  |  {now.strftime('%Y-%m-%d %H:%M:%S')}")
        log.info("━" * 62)

        # 1. Рыночные данные
        log.info("Получаю рыночные данные...")
        prices   = get_coin_prices()
        wt_coins = get_whattomine_coins()
        mo_algo  = get_moneroocean_algo()

        if not prices:
            log.warning("Нет данных о ценах — пропускаю цикл")
            return

        xmr_price = prices.get("monero", 0)
        btc_price = prices.get("bitcoin", 0)
        log.info(f"Цены:  XMR=${xmr_price:.2f}  BTC=${btc_price:,.0f}")

        # 2. CPU статистика
        cpu_stats = get_xmrig_stats()
        cpu_usd   = get_moneroocean_profit_xmr(WALLET) * xmr_price
        cpu_elec  = calc_electricity_cost(include_gpu=False)
        cpu_net   = max(0.0, cpu_usd - cpu_elec)
        hr_str    = fmt_hr(cpu_stats.hashrate_h) if not cpu_stats.error else cpu_stats.error

        log.info(f"CPU  →  MoneroOcean  |  алго: {mo_algo}  |  хешрейт: {hr_str}  |  ~${cpu_net:.4f}/день (net)")

        # 3. GPU анализ
        if GPU_TYPE != "none":
            self._handle_gpu(wt_coins, prices, cpu_net)

        # Запись CPU истории
        add_to_history(self.state.history, "__cpu__", ProfitRecord(
            timestamp=now.isoformat(),
            usd_gross=cpu_usd,
            usd_net=cpu_net,
            btc_revenue=0.0,
        ))

        # 4. Ежедневный отчёт
        today_str = str(date.today())
        if self.state.last_daily_report != today_str and now.hour >= 9:
            self._daily_report(cpu_net, prices)
            self.state.last_daily_report = today_str

        log.info(f"Следующий анализ через {CHECK_INTERVAL // 60} мин")
        save_state(self.state)

    # ── GPU решение ───────────────────────────────────────────────────────

    def _handle_gpu(self,
                    wt_coins: dict,
                    prices: dict[str, float],
                    cpu_net: float) -> None:
        ranked = analyze_gpu_coins(wt_coins, prices, self.state.history)
        if not ranked:
            log.warning("GPU: нет данных WhatToMine")
            return

        # Статистика GPU майнера
        gpu_stats = get_lolminer_stats()
        hr_str    = fmt_hr(gpu_stats.hashrate_h) if not gpu_stats.error else gpu_stats.error
        log.info(f"GPU  →  {GPU_TYPE.upper()}  |  хешрейт: {hr_str}")

        # Вывод таблицы
        log.info("  ┌─────────────────────────────────────────────────────────┐")
        log.info("  │  Монета              Gross   Net/день  Тренд  Стаб.    │")
        log.info("  ├─────────────────────────────────────────────────────────┤")
        for i, c in enumerate(ranked[:6]):
            marker = "◀" if i == 0 else " "
            hist_note = f"({c.history_points}pt)" if c.history_points > 0 else "(нет ист.)"
            log.info(
                f"  │ {marker} {c.name:<20} ${c.usd_gross:.4f}  ${c.usd_net:.4f}/д  "
                f"{fmt_trend(c.trend_pct):<8}  {c.stability_score:.2f}  {hist_note:<9}│"
            )
        log.info("  └─────────────────────────────────────────────────────────┘")

        best = ranked[0]

        # Записываем в историю
        for c in ranked:
            add_to_history(self.state.history, c.name, ProfitRecord(
                timestamp=datetime.now().isoformat(),
                usd_gross=c.usd_gross,
                usd_net=c.usd_net,
                btc_revenue=0.0,
            ))

        # Принятие решения
        if self.state.current_gpu_coin is None:
            # Первый запуск
            self._switch_gpu(best, reason="инициализация")

        elif best.name != self.state.current_gpu_coin:
            improvement = 0.0
            if self.state.current_gpu_score > 0:
                improvement = (best.final_score - self.state.current_gpu_score) / self.state.current_gpu_score

            if improvement >= SWITCH_THRESHOLD:
                self._switch_gpu(best, reason=f"+{improvement*100:.1f}% прибыли")
            else:
                log.info(
                    f"РЕШЕНИЕ: остаёмся на {self.state.current_gpu_coin}  "
                    f"(выгода переключения только +{improvement*100:.1f}%, "
                    f"порог {SWITCH_THRESHOLD*100:.0f}%)"
                )
        else:
            self.state.current_gpu_score = best.final_score
            log.info(f"РЕШЕНИЕ: {best.name} по-прежнему лидер  |  ${best.usd_net:.4f}/день (net)")

        # Суммарная оценка дохода
        gpu_net   = ranked[0].usd_net if ranked else 0.0
        total_net = cpu_net + gpu_net
        log.info(f"Суммарный чистый доход: ~${total_net:.4f}/день")

    def _switch_gpu(self, coin: CoinAnalysis, reason: str) -> None:
        """Переключает GPU на новую монету."""
        old_coin = self.state.current_gpu_coin or "—"
        log.info(f"ПЕРЕКЛЮЧЕНИЕ: {old_coin} → {coin.name}  ({reason})")

        write_gpu_config(coin.name, GPU_COINS[coin.name])
        container = NVIDIA_CONTAINER if GPU_TYPE == "nvidia" else AMD_CONTAINER
        restart_container(container)

        self.state.current_gpu_coin  = coin.name
        self.state.current_gpu_score = coin.final_score
        self.state.total_switches   += 1

        push_event("switch", f"GPU: {old_coin} → {coin.name} ({reason})", {
            "from_coin":   old_coin,
            "to_coin":     coin.name,
            "reason":      reason,
            "usd_net_day": round(coin.usd_net, 6),
            "algo":        coin.algo,
        })

    # ── Ежедневный отчёт ─────────────────────────────────────────────────

    def _daily_report(self, cpu_net: float, prices: dict[str, float]) -> None:
        xmr_price = prices.get("monero", 0)
        log.info("=" * 62)
        log.info("  ЕЖЕДНЕВНЫЙ ОТЧЁТ")
        log.info("=" * 62)
        log.info(f"  Кошелёк:           {WALLET[:12]}...{WALLET[-6:]}")
        log.info(f"  Запущен:           {self.state.start_time[:19]}")
        log.info(f"  Переключений GPU:  {self.state.total_switches}")
        log.info(f"  CPU (net):         ~${cpu_net:.4f}/день")
        if self.state.current_gpu_coin:
            log.info(f"  GPU монета:        {self.state.current_gpu_coin}")
            log.info(f"  GPU балл:          {self.state.current_gpu_score:.6f}")
        log.info(f"  XMR цена:          ${xmr_price:.2f}")
        log.info(f"  Электричество:     ${calc_electricity_cost(GPU_TYPE != 'none'):.4f}/день")
        log.info(f"  Монитор:  https://moneroocean.stream/#/dashboard?addr={WALLET[:20]}...")
        log.info("=" * 62)

        push_event("daily_report", "Ежедневный отчёт", {
            "cpu_net_day":    round(cpu_net, 6),
            "gpu_coin":       self.state.current_gpu_coin,
            "total_switches": self.state.total_switches,
            "xmr_price_usd":  prices.get("monero", 0),
        })

    # ── Основной цикл ─────────────────────────────────────────────────────

    def run(self) -> None:
        log.info("=" * 62)
        log.info("  AI Mining Profit Switcher  v2.0")
        log.info("=" * 62)
        log.info(f"  Кошелёк:    {WALLET[:10]}...{WALLET[-6:] if len(WALLET) > 16 else WALLET}")
        log.info(f"  GPU тип:    {GPU_TYPE}")
        log.info(f"  Интервал:   {CHECK_INTERVAL // 60} мин")
        log.info(f"  Порог:      {SWITCH_THRESHOLD*100:.0f}% для переключения")
        log.info(f"  Элект-во:   ${ELECTRICITY_KWH_PRICE}/кВт·ч  |  CPU={POWER_CPU_WATTS}Вт  GPU={POWER_GPU_WATTS}Вт")
        log.info("=" * 62)

        if not WALLET:
            log.error("WALLET не задан!")
            raise SystemExit(1)

        push_event("start", "AI Switcher v2.0 запущен", {"gpu_type": GPU_TYPE})

        log.info("Пауза 30с — ожидаю запуска майнеров...")
        time.sleep(30)

        while True:
            try:
                self.analyze()
            except KeyboardInterrupt:
                log.info("Остановка")
                break
            except Exception as e:
                log.error(f"Ошибка цикла: {e}", exc_info=True)
                push_event("error", f"Ошибка: {e}")
            time.sleep(CHECK_INTERVAL)


# ─── Точка входа ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    AISwitcher().run()
