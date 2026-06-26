#!/usr/bin/env python3
"""
AI Mining Profit Switcher — v3.0
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
v3.0 — Полная интеграция ML:
  ✓ LinearPredictor   — решения принимаются по прогнозу 2ч вперёд
  ✓ MomentumAnalyzer  — бонус ускоряющимся трендам
  ✓ VolatilityEngine  — адаптивный интервал (10–60 мин)
  ✓ AnomalyDetector   — Z-score детектор падения хешрейта
  ✓ EfficiencyRanker  — ранжирование по USD/Ватт
  ✓ CoinCorrelation   — матрица корреляций между монетами
  ✓ PoolOptimizer     — выбор пула с наименьшей латентностью
  ✓ Adaptive interval — рынок нестабилен → чаще, стабилен → реже
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import json
import logging
import math
import os
import statistics
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import requests

from ml_engine import MLEngine
from pool_optimizer import PoolOptimizer

# ─── Конфигурация ────────────────────────────────────────────────────────────
WALLET            = os.getenv("WALLET", "")
WORKER            = os.getenv("WORKER", "worker1")
GPU_TYPE          = os.getenv("GPU_TYPE", "none")
CHECK_INTERVAL    = int(os.getenv("CHECK_INTERVAL", 1800))
SWITCH_THRESHOLD  = float(os.getenv("SWITCH_THRESHOLD", 0.05))
CONFIG_DIR        = Path(os.getenv("CONFIG_DIR", "/config"))

POWER_CPU_WATTS       = float(os.getenv("POWER_CPU_WATTS", 65))
POWER_GPU_WATTS       = float(os.getenv("POWER_GPU_WATTS", 150))
ELECTRICITY_KWH_PRICE = float(os.getenv("ELECTRICITY_KWH_PRICE", 0.10))

CPU_CONTAINER    = "mining-cpu"
NVIDIA_CONTAINER = "mining-nvidia"
AMD_CONTAINER    = "mining-amd"
MAX_HISTORY      = 48

# ─── GPU монеты ──────────────────────────────────────────────────────────────
GPU_COINS: dict[str, dict] = {
    "Ergo":             {"algo": "AUTOLYKOS2", "coin_id": "ergo"},
    "Ethereum Classic": {"algo": "ETCHASH",    "coin_id": "ethereum-classic"},
    "Ravencoin":        {"algo": "KAWPOW",     "coin_id": "ravencoin"},
    "Kaspa":            {"algo": "KASPA",      "coin_id": "kaspa"},
    "Alephium":         {"algo": "ALPH",       "coin_id": "alephium"},
    "Flux":             {"algo": "ZELHASH",    "coin_id": "zelcash"},
    "Nexa":             {"algo": "NEXA",       "coin_id": "nexa"},
    "Ironfish":         {"algo": "IRONFISH",   "coin_id": "iron-fish"},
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
    timestamp: str
    usd_gross: float
    usd_net:   float
    btc_revenue: float


@dataclass
class MinerStats:
    hashrate_h:       float = 0.0
    accepted_shares:  int   = 0
    rejected_shares:  int   = 0
    uptime_sec:       int   = 0
    error: Optional[str]    = None


@dataclass
class CoinAnalysis:
    name:              str
    algo:              str
    usd_gross:         float
    usd_net:           float
    electricity_cost:  float
    trend_pct:         float
    stability_score:   float
    final_score:       float    # v3: ML-enhanced score
    history_points:    int
    # v3 новые поля
    predicted_usd_2h:  float = 0.0
    pred_confidence:   float = 0.0
    pred_direction:    str   = "stable"
    momentum_accel:    bool  = False
    usd_per_watt:      float = 0.0


@dataclass
class SwitcherState:
    current_gpu_coin:   Optional[str]  = None
    current_gpu_score:  float          = 0.0
    last_daily_report:  Optional[str]  = None
    history:            dict[str, list[dict]] = field(default_factory=dict)
    total_switches:     int            = 0
    start_time:         str            = field(default_factory=lambda: datetime.now().isoformat())
    cpu_hr_history:     list[float]    = field(default_factory=list)
    gpu_hr_history:     list[float]    = field(default_factory=list)


# ─── HTTP запросы ─────────────────────────────────────────────────────────────

def http_get(url: str, timeout: int = 15) -> Optional[dict]:
    try:
        resp = requests.get(url, timeout=timeout,
                            headers={"User-Agent": "mining-ai-switcher/3.0"})
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]
    except Exception as e:
        log.debug(f"HTTP [{url[:55]}]: {e}")
        return None


# ─── Рыночные данные ─────────────────────────────────────────────────────────

def get_coin_prices() -> dict[str, float]:
    ids = "monero,ergo,ethereum-classic,ravencoin,kaspa,alephium,zelcash,iron-fish,nexa,bitcoin"
    data = http_get(f"https://api.coingecko.com/api/v3/simple/price?ids={ids}&vs_currencies=usd")
    if not data:
        return {}
    return {k: float(v.get("usd", 0)) for k, v in data.items()}


def get_whattomine_coins() -> dict[str, dict]:
    data = http_get("https://whattomine.com/coins.json")
    if not data:
        return {}
    return data.get("coins", {})  # type: ignore[return-value]


def get_moneroocean_algo() -> str:
    data = http_get("https://api.moneroocean.stream/info")
    return str(data.get("algo", "rx/0")) if data else "rx/0"


def get_moneroocean_profit_xmr(wallet: str) -> float:
    if not wallet:
        return 0.0
    data = http_get(f"https://api.moneroocean.stream/miner/{wallet}/chart/profit/alltime")
    if data and isinstance(data, dict):
        values = [float(v) for v in data.values() if v]
        if values:
            return values[-1] / 1e12
    return 0.0


# ─── Статистика майнеров ──────────────────────────────────────────────────────

def get_xmrig_stats() -> MinerStats:
    data = http_get("http://mining-cpu:13337/2/summary", timeout=5)
    if not data:
        return MinerStats(error="недоступен")
    try:
        hs  = data.get("hashrate", {})
        hr  = float((hs.get("total") or [0])[0] or 0)
        res = data.get("results", {})
        acc = int(res.get("shares_good", 0))
        tot = int(res.get("shares_total", 0))
        return MinerStats(hashrate_h=hr, accepted_shares=acc,
                          rejected_shares=max(0, tot - acc),
                          uptime_sec=int(data.get("uptime", 0)))
    except Exception:
        return MinerStats(error="ошибка парсинга")


def get_lolminer_stats() -> MinerStats:
    container = NVIDIA_CONTAINER if GPU_TYPE == "nvidia" else AMD_CONTAINER
    data = http_get(f"http://{container}:16000", timeout=5)
    if not data:
        return MinerStats(error="недоступен")
    try:
        gpus    = data.get("GPUs", [{}])
        total   = sum(float(g.get("Performance", {}).get("Hashrate [H/s]", 0)) for g in gpus)
        session = data.get("Session", {})
        return MinerStats(hashrate_h=total,
                          accepted_shares=int(session.get("Accepted", 0)),
                          rejected_shares=int(session.get("Rejected", 0)),
                          uptime_sec=int(session.get("Uptime", 0)))
    except Exception:
        return MinerStats(error="ошибка парсинга")


# ─── Электричество ────────────────────────────────────────────────────────────

def calc_electricity_cost(include_gpu: bool = False) -> float:
    watts = POWER_CPU_WATTS + (POWER_GPU_WATTS if include_gpu else 0)
    return (watts / 1000.0) * 24.0 * ELECTRICITY_KWH_PRICE


# ─── История ──────────────────────────────────────────────────────────────────

def add_to_history(history: dict[str, list[dict]],
                   coin: str, record: ProfitRecord) -> None:
    if coin not in history:
        history[coin] = []
    history[coin].append(asdict(record))
    if len(history[coin]) > MAX_HISTORY:
        history[coin] = history[coin][-MAX_HISTORY:]


def calc_trend(records: list[dict]) -> float:
    if len(records) < 4:
        return 0.0
    values = [r["usd_net"] for r in records]
    q = max(1, len(values) // 4)
    old = statistics.mean(values[:q])
    new = statistics.mean(values[-q:])
    return (new - old) / old * 100.0 if old > 0 else 0.0


def calc_stability(records: list[dict]) -> float:
    if len(records) < 3:
        return 0.5
    values = [r["usd_net"] for r in records if r["usd_net"] > 0]
    if not values or statistics.mean(values) <= 0:
        return 0.0
    cv = statistics.stdev(values) / statistics.mean(values)
    return float(math.exp(-cv))


# ─── ML-Enhanced Scoring (v3) ─────────────────────────────────────────────────

def compute_score_v3(analysis: CoinAnalysis) -> float:
    """
    Итоговый балл монеты v3 с учётом ML-предсказания.

    Формула:
      base     = текущая net прибыль
      ml_blend = 30% base + 70% предсказание 2ч (если уверенность > 0.3)
      score    = ml_blend
               × (1 + trend_bonus)       ← тренд ±15%
               × stability_weight         ← стабильность 0.85–1.0
               × momentum_bonus           ← +5% если тренд ускоряется
               × efficiency_weight        ← бонус за высокий USD/Ватт
    """
    # База
    base = analysis.usd_net

    # ML предсказание (блендируем текущее и прогноз)
    if analysis.pred_confidence > 0.3 and analysis.predicted_usd_2h > 0:
        ml_blend = 0.30 * base + 0.70 * analysis.predicted_usd_2h
        ml_blend *= (0.70 + 0.30 * analysis.pred_confidence)
    else:
        ml_blend = base

    # Тренд: ±15%
    trend_bonus = min(max(analysis.trend_pct * 0.03, -0.15), 0.15)

    # Стабильность: 0.85–1.0
    stability_w = 0.85 + analysis.stability_score * 0.15

    # Импульс: +5% если ускоряется
    momentum_bonus = 1.05 if analysis.momentum_accel else 1.0

    # Эффективность: мягкий бонус за высокий USD/кВт
    # USD/Ватт·день нормализуем: 0.001 → +0%, 0.01 → +10%
    eff_bonus = 1.0 + min(analysis.usd_per_watt * 10.0, 0.15)

    return ml_blend * (1.0 + trend_bonus) * stability_w * momentum_bonus * eff_bonus


# ─── Анализ GPU монет с ML ────────────────────────────────────────────────────

def analyze_gpu_coins_v3(
    wt_coins:    dict,
    prices:      dict[str, float],
    history:     dict[str, list[dict]],
    ml:          MLEngine,
    pool_opt:    PoolOptimizer,
) -> list[CoinAnalysis]:
    """Полный ML-enhanced анализ GPU монет."""
    elec    = calc_electricity_cost(include_gpu=True)
    results: list[CoinAnalysis] = []

    # Словарь значений для ML
    coin_values: dict[str, list[float]] = {}
    for coin_name in GPU_COINS:
        recs = history.get(coin_name, [])
        coin_values[coin_name] = [r["usd_net"] for r in recs]

    for coin_name, coin_cfg in GPU_COINS.items():
        coin_id   = coin_cfg["coin_id"]
        btc_rev   = 0.0
        usd_gross = 0.0

        for wt_name, wt_data in wt_coins.items():
            if coin_id.lower() in wt_name.lower() or coin_name.lower() in wt_name.lower():
                btc_rev   = float(wt_data.get("btc_revenue", 0) or 0)
                usd_gross = btc_rev * prices.get("bitcoin", 60000)
                break

        if usd_gross <= 0 and coin_id in prices and prices[coin_id] > 0:
            usd_gross = prices[coin_id] * 0.001

        usd_net   = max(0.0, usd_gross - elec)
        records   = history.get(coin_name, [])
        values    = coin_values[coin_name]
        trend     = calc_trend(records)
        stability = calc_stability(records)

        # ML: предсказание 2ч вперёд
        pred = ml.predictor.predict(values, CHECK_INTERVAL, hours_ahead=2.0)
        pred_usd  = pred.predicted_usd  if pred else usd_net
        pred_conf = pred.confidence     if pred else 0.0
        pred_dir  = pred.trend_dir      if pred else "stable"

        # ML: импульс
        mom = ml.momentum.analyze(values)
        is_accel = mom.is_accelerating if mom else False

        # Эффективность USD/Ватт·день
        usd_per_watt = usd_net / POWER_GPU_WATTS if POWER_GPU_WATTS > 0 else 0.0

        analysis = CoinAnalysis(
            name=coin_name, algo=coin_cfg["algo"],
            usd_gross=usd_gross, usd_net=usd_net,
            electricity_cost=elec, trend_pct=trend,
            stability_score=stability, final_score=0.0,
            history_points=len(records),
            predicted_usd_2h=pred_usd, pred_confidence=pred_conf,
            pred_direction=pred_dir, momentum_accel=is_accel,
            usd_per_watt=usd_per_watt,
        )
        analysis.final_score = compute_score_v3(analysis)
        results.append(analysis)

    results.sort(key=lambda x: x.final_score, reverse=True)
    return results


# ─── Контейнеры и конфиг ─────────────────────────────────────────────────────

def restart_container(name: str) -> bool:
    try:
        r = subprocess.run(["docker", "restart", name],
                           capture_output=True, text=True, timeout=30)
        ok = r.returncode == 0
        if ok:
            log.info(f"  Контейнер {name} перезапущен")
        else:
            log.warning(f"  Ошибка рестарта {name}: {r.stderr.strip()}")
        return ok
    except Exception as e:
        log.warning(f"  Docker: {e}")
        return False


def write_gpu_config(coin_name: str, coin_cfg: dict, pool_str: str) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config = (
        f"# AI Switcher v3.0 — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"ALGO={coin_cfg['algo']}\n"
        f"POOL={pool_str}\n"
        f"COIN={coin_name}\n"
    )
    (CONFIG_DIR / "gpu_config.env").write_text(config)


def push_event(event_type: str, message: str, extra: Optional[dict] = None) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    path = CONFIG_DIR / "events.json"
    events: list[dict] = []
    if path.exists():
        try:
            events = json.loads(path.read_text())
        except Exception:
            events = []
    event: dict = {"type": event_type,
                   "timestamp": datetime.now().isoformat(),
                   "message": message}
    if extra:
        event.update(extra)
    events = (events + [event])[-100:]
    path.write_text(json.dumps(events, ensure_ascii=False, indent=2))


def save_state(state: SwitcherState) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CONFIG_DIR / "state.json").write_text(
        json.dumps(asdict(state), ensure_ascii=False, indent=2))


def load_state() -> SwitcherState:
    path = CONFIG_DIR / "state.json"
    if path.exists():
        try:
            d = json.loads(path.read_text())
            s = SwitcherState()
            s.current_gpu_coin  = d.get("current_gpu_coin")
            s.current_gpu_score = float(d.get("current_gpu_score", 0))
            s.last_daily_report = d.get("last_daily_report")
            s.history           = d.get("history", {})
            s.total_switches    = int(d.get("total_switches", 0))
            s.start_time        = d.get("start_time", datetime.now().isoformat())
            s.cpu_hr_history    = [float(x) for x in d.get("cpu_hr_history", [])]
            s.gpu_hr_history    = [float(x) for x in d.get("gpu_hr_history", [])]
            log.info(f"Состояние загружено (switches={s.total_switches})")
            return s
        except Exception as e:
            log.warning(f"state.json: {e}")
    return SwitcherState()


# ─── Форматирование ───────────────────────────────────────────────────────────

def fmt_hr(h: float) -> str:
    for unit, div in [("TH/s", 1e12), ("GH/s", 1e9), ("MH/s", 1e6), ("KH/s", 1e3)]:
        if h >= div:
            return f"{h/div:.2f} {unit}"
    return f"{h:.0f} H/s" if h > 0 else "—"


def fmt_trend(t: float) -> str:
    if t > 1:
        return f"↑+{t:.1f}%"
    if t < -1:
        return f"↓{t:.1f}%"
    return f"→{t:.1f}%"


def fmt_pred(c: CoinAnalysis) -> str:
    arrow = {"up": "↑", "down": "↓", "stable": "→"}.get(c.pred_direction, "→")
    if c.pred_confidence > 0.3:
        return f"{arrow}${c.predicted_usd_2h:.5f} (c={c.pred_confidence:.2f})"
    return "нет данных"


# ─── Главный класс ────────────────────────────────────────────────────────────

class AISwitcher:
    def __init__(self) -> None:
        self.state            = load_state()
        self.ml               = MLEngine(interval_sec=CHECK_INTERVAL)
        self.pool_opt         = PoolOptimizer(config_dir=CONFIG_DIR)
        self.current_interval = CHECK_INTERVAL   # адаптивный интервал

    # ── Один цикл анализа ──────────────────────────────────────────────────

    def analyze(self) -> None:
        now = datetime.now()
        log.info("━" * 66)
        log.info(f"  AI Mining Switcher v3.0  |  {now.strftime('%Y-%m-%d %H:%M:%S')}")
        log.info("━" * 66)

        # 1. Данные рынка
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

        # 2. CPU статистика + аномалия
        cpu_stats = get_xmrig_stats()
        cpu_usd   = get_moneroocean_profit_xmr(WALLET) * xmr_price
        cpu_elec  = calc_electricity_cost(include_gpu=False)
        cpu_net   = max(0.0, cpu_usd - cpu_elec)
        hr_str    = fmt_hr(cpu_stats.hashrate_h) if not cpu_stats.error else cpu_stats.error

        log.info(f"CPU  →  MoneroOcean  |  алго: {mo_algo}  |  {hr_str}  |  ~${cpu_net:.5f}/день")

        # Аномалия CPU хешрейта
        if cpu_stats.hashrate_h > 0:
            self.state.cpu_hr_history.append(cpu_stats.hashrate_h)
            self.state.cpu_hr_history = self.state.cpu_hr_history[-48:]
            if len(self.state.cpu_hr_history) > 5:
                a = self.ml.detect_miner_anomaly(
                    cpu_stats.hashrate_h, self.state.cpu_hr_history[:-1])
                if a.is_anomaly:
                    log.warning(f"⚠ АНОМАЛИЯ CPU: хешрейт -{a.drop_pct:.1f}%  "
                                f"(ожидалось {fmt_hr(a.expected_hr)}, Z={a.z_score:.1f}σ)")
                    push_event("anomaly",
                               f"CPU хешрейт упал на {a.drop_pct:.1f}%",
                               {"drop_pct": a.drop_pct, "z_score": a.z_score})

        # 3. GPU анализ
        if GPU_TYPE != "none":
            self._handle_gpu(wt_coins, prices, cpu_net)

        # 4. Адаптивный интервал
        all_values: dict[str, list[float]] = {}
        for k, v in self.state.history.items():
            if k != "__cpu__" and v:
                all_values[k] = [r["usd_net"] for r in v]
        new_interval = self.ml.get_adaptive_interval(all_values)
        if new_interval != self.current_interval:
            log.info(f"Адаптивный интервал: {self.current_interval//60} мин "
                     f"→ {new_interval//60} мин")
            self.current_interval = new_interval

        # 5. Корреляции (раз в 3 цикла при достаточной истории)
        total_pts = sum(len(v) for v in all_values.values())
        if total_pts > 20 and self.state.total_switches % 3 == 0:
            corrs = self.ml.get_correlations(all_values)
            if corrs:
                log.info("Корреляции монет:")
                for c in corrs[:3]:
                    log.info(f"  {c.coin_a} ↔ {c.coin_b}: r={c.correlation:+.2f}")

        # 6. CPU история
        add_to_history(self.state.history, "__cpu__", ProfitRecord(
            timestamp=now.isoformat(), usd_gross=cpu_usd,
            usd_net=cpu_net, btc_revenue=0.0))

        # 7. Ежедневный отчёт в 09:00
        today = str(date.today())
        if self.state.last_daily_report != today and now.hour >= 9:
            self._daily_report(cpu_net, prices)
            self.state.last_daily_report = today

        log.info(f"Следующий анализ через {self.current_interval // 60} мин")
        save_state(self.state)

    # ── GPU анализ и переключение ──────────────────────────────────────────

    def _handle_gpu(self, wt_coins: dict, prices: dict[str, float],
                    cpu_net: float) -> None:

        # Pool optimizer: тестируем пулы периодически
        if self.pool_opt.should_retest():
            log.info("Pool Optimizer: запускаю тест латентности...")
            self.pool_opt.run_full_test(list(GPU_COINS.keys()))
            log.info("Pool Optimizer: отчёт\n" + self.pool_opt.latency_report())

        # GPU статистика + аномалия
        gpu_stats = get_lolminer_stats()
        hr_str    = fmt_hr(gpu_stats.hashrate_h) if not gpu_stats.error else gpu_stats.error
        log.info(f"GPU  →  {GPU_TYPE.upper()}  |  {hr_str}")

        if gpu_stats.hashrate_h > 0:
            self.state.gpu_hr_history.append(gpu_stats.hashrate_h)
            self.state.gpu_hr_history = self.state.gpu_hr_history[-48:]
            if len(self.state.gpu_hr_history) > 5:
                a = self.ml.detect_miner_anomaly(
                    gpu_stats.hashrate_h, self.state.gpu_hr_history[:-1])
                if a.is_anomaly:
                    log.warning(f"⚠ АНОМАЛИЯ GPU: хешрейт -{a.drop_pct:.1f}%  "
                                f"(Z={a.z_score:.1f}σ)")
                    push_event("anomaly",
                               f"GPU хешрейт упал на {a.drop_pct:.1f}%",
                               {"drop_pct": a.drop_pct, "z_score": a.z_score})

        # ML-enhanced анализ монет
        ranked = analyze_gpu_coins_v3(
            wt_coins, prices, self.state.history, self.ml, self.pool_opt)

        if not ranked:
            log.warning("GPU: нет данных WhatToMine")
            return

        # Таблица
        log.info("  ┌──────────────────────────────────────────────────────────────────┐")
        log.info("  │  Монета              Net/д    Прогноз 2ч     Тренд  Стаб  Балл  │")
        log.info("  ├──────────────────────────────────────────────────────────────────┤")
        for i, c in enumerate(ranked[:7]):
            mark   = "◀" if i == 0 else " "
            accel  = "⚡" if c.momentum_accel else " "
            log.info(
                f"  │{mark} {c.name:<20} ${c.usd_net:.5f}  "
                f"{fmt_pred(c):<22}  {fmt_trend(c.trend_pct):<8}  "
                f"{c.stability_score:.2f}  {c.final_score:.6f} {accel}│"
            )
        log.info("  └──────────────────────────────────────────────────────────────────┘")

        # Efficiency ranking
        coins_net = {c.name: c.usd_net for c in ranked if c.usd_net > 0}
        eff_rank  = self.ml.rank_by_efficiency(coins_net, POWER_GPU_WATTS)
        if eff_rank:
            top_eff = eff_rank[0]
            log.info(f"Эффективность: лучший USD/Ватт → {top_eff.coin} "
                     f"(${top_eff.usd_per_watt_day:.6f}/кВт·ч·день)")

        # Обновляем историю
        for c in ranked:
            add_to_history(self.state.history, c.name, ProfitRecord(
                timestamp=datetime.now().isoformat(),
                usd_gross=c.usd_gross, usd_net=c.usd_net, btc_revenue=0.0))

        # AI инсайты для топ-3 монет
        log.info("AI инсайты:")
        for c in ranked[:3]:
            values = [r["usd_net"] for r in self.state.history.get(c.name, [])]
            self.ml.log_insights(c.name, values, CHECK_INTERVAL)

        best = ranked[0]

        # Решение
        if self.state.current_gpu_coin is None:
            self._switch_gpu(best, "инициализация")

        elif best.name != self.state.current_gpu_coin:
            improvement = 0.0
            if self.state.current_gpu_score > 0:
                improvement = ((best.final_score - self.state.current_gpu_score)
                               / self.state.current_gpu_score)

            if improvement >= SWITCH_THRESHOLD:
                self._switch_gpu(best, f"+{improvement*100:.1f}% балл ML")
            else:
                log.info(
                    f"РЕШЕНИЕ: остаёмся на {self.state.current_gpu_coin}  "
                    f"(разница +{improvement*100:.1f}%, порог {SWITCH_THRESHOLD*100:.0f}%)"
                )
        else:
            self.state.current_gpu_score = best.final_score
            log.info(f"РЕШЕНИЕ: {best.name} по-прежнему лидер  |  "
                     f"${best.usd_net:.5f}/день  прогноз: {fmt_pred(best)}")

        gpu_net   = ranked[0].usd_net if ranked else 0.0
        total_net = cpu_net + gpu_net
        log.info(f"Суммарный чистый доход: ~${total_net:.5f}/день")

    def _switch_gpu(self, coin: CoinAnalysis, reason: str) -> None:
        old = self.state.current_gpu_coin or "—"
        log.info(f"ПЕРЕКЛЮЧЕНИЕ: {old} → {coin.name}  ({reason})")

        pool_str = self.pool_opt.get_pool_string(coin.name)
        write_gpu_config(coin.name, GPU_COINS[coin.name], pool_str)

        container = NVIDIA_CONTAINER if GPU_TYPE == "nvidia" else AMD_CONTAINER
        restart_container(container)

        self.state.current_gpu_coin  = coin.name
        self.state.current_gpu_score = coin.final_score
        self.state.total_switches   += 1

        push_event("switch", f"GPU: {old} → {coin.name} ({reason})", {
            "from_coin": old, "to_coin": coin.name, "reason": reason,
            "usd_net_day": round(coin.usd_net, 6), "algo": coin.algo,
            "pool": pool_str, "pred_2h": round(coin.predicted_usd_2h, 6),
        })

    # ── Ежедневный отчёт ────────────────────────────────────────────────────

    def _daily_report(self, cpu_net: float, prices: dict[str, float]) -> None:
        log.info("=" * 66)
        log.info("  ЕЖЕДНЕВНЫЙ ОТЧЁТ AI Switcher v3.0")
        log.info("=" * 66)
        log.info(f"  Кошелёк:          {WALLET[:12]}...{WALLET[-6:]}")
        log.info(f"  Запущен:          {self.state.start_time[:19]}")
        log.info(f"  Переключений GPU: {self.state.total_switches}")
        log.info(f"  CPU (net):        ~${cpu_net:.5f}/день")
        if self.state.current_gpu_coin:
            log.info(f"  GPU монета:       {self.state.current_gpu_coin}")
        log.info(f"  XMR:  ${prices.get('monero', 0):.2f}  "
                 f"BTC: ${prices.get('bitcoin', 0):,.0f}")
        log.info(f"  Электричество:    ${calc_electricity_cost(GPU_TYPE != 'none'):.4f}/день")
        log.info(f"  Интервал:         {self.current_interval // 60} мин (адаптивный)")
        log.info("=" * 66)

        push_event("daily_report", "Ежедневный отчёт v3.0", {
            "cpu_net_day": round(cpu_net, 6),
            "gpu_coin":    self.state.current_gpu_coin,
            "switches":    self.state.total_switches,
            "xmr_price":   prices.get("monero", 0),
            "interval_min": self.current_interval // 60,
        })

    # ── Основной цикл ────────────────────────────────────────────────────────

    def run(self) -> None:
        log.info("=" * 66)
        log.info("  AI Mining Profit Switcher  v3.0  (ML Edition)")
        log.info("=" * 66)
        log.info(f"  Кошелёк:    {WALLET[:10]}...{WALLET[-6:] if len(WALLET) > 16 else WALLET}")
        log.info(f"  GPU тип:    {GPU_TYPE}")
        log.info(f"  Интервал:   {CHECK_INTERVAL // 60} мин (адаптивный: 10–60 мин)")
        log.info(f"  Порог:      {SWITCH_THRESHOLD * 100:.0f}% для переключения")
        log.info(f"  Электр.:    ${ELECTRICITY_KWH_PRICE}/кВт·ч  "
                 f"CPU={POWER_CPU_WATTS}Вт  GPU={POWER_GPU_WATTS}Вт")
        log.info("  ML модули:  LinearPredictor + MomentumAnalyzer + "
                 "VolatilityEngine + AnomalyDetector")
        log.info("=" * 66)

        if not WALLET:
            log.error("WALLET не задан!")
            raise SystemExit(1)

        push_event("start", "AI Switcher v3.0 (ML Edition) запущен",
                   {"gpu_type": GPU_TYPE, "version": "3.0"})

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
            time.sleep(self.current_interval)


# ─── Точка входа ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    AISwitcher().run()
