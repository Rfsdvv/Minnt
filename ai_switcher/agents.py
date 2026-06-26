#!/usr/bin/env python3
"""
5 Параллельных AI Агентов — Mining Intelligence Swarm
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Архитектура:
  Вместо последовательного выполнения (15–30с на цикл),
  каждый агент работает в отдельном потоке непрерывно.
  Главный цикл switcher'а просто читает готовые результаты
  из AgentBus — это занимает <1с.

  Agent 1 │ MarketOracle      │ Цены + WhatToMine    │ каждые 5 мин
  Agent 2 │ NetworkIntel      │ Сложность + nethash  │ каждые 10 мин
  Agent 3 │ PoolScout         │ Латентность пулов    │ каждые 15 мин
  Agent 4 │ ProfitCalculator  │ ML расчёты + скоры   │ каждые 2 мин
  Agent 5 │ DecisionMaker     │ Финальная рекоменд.  │ каждую 1 мин

  Ускорение: параллельные агенты собирают данные ЗАРАНЕЕ,
  главный цикл не ждёт API — всё уже готово в AgentBus.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import logging
import statistics
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

from ml_engine import MLEngine
from pool_optimizer import PoolOptimizer

log = logging.getLogger("agents")

# ─── Конфиг GPU монет (дублируем чтобы agents.py был автономным) ─────────────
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


# ─── Recommendation ───────────────────────────────────────────────────────────

@dataclass
class Recommendation:
    """Финальная рекомендация от Agent 5."""
    should_switch:    bool
    target_coin:      str          # монета (текущая или новая)
    confidence:       float        # 0–1
    reasons:          list[str]    # объяснение решения
    urgency:          str          # "low" | "medium" | "high"
    timestamp:        float
    signals:          dict[str, float] = field(default_factory=dict)
    improvement_pct:  float = 0.0  # % выигрыша по сравнению с текущей


# ─── AgentBus ────────────────────────────────────────────────────────────────

class AgentBus:
    """
    Thread-safe шина данных для обмена между агентами.

    Каждый агент пишет результаты через put_ts().
    Другие агенты и switcher.py читают через get() и is_fresh().
    """

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}
        self._lock  = threading.RLock()

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._store[key] = value

    def put_ts(self, key: str, value: Any) -> None:
        """Записывает значение + timestamp для проверки свежести."""
        with self._lock:
            self._store[key]          = value
            self._store[f"_ts_{key}"] = time.monotonic()

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._store.get(key, default)

    def is_fresh(self, key: str, max_age_sec: float) -> bool:
        """True если данные обновлялись не позже max_age_sec секунд назад."""
        with self._lock:
            ts = self._store.get(f"_ts_{key}", 0.0)
            return (time.monotonic() - ts) < max_age_sec

    def age(self, key: str) -> float:
        """Возраст данных в секундах (999 если нет данных)."""
        with self._lock:
            ts = self._store.get(f"_ts_{key}", 0.0)
            return time.monotonic() - ts if ts > 0 else 999.0

    def status_report(self) -> dict[str, str]:
        """Возраст каждого ключа (для логирования)."""
        keys = ["prices", "wt_coins", "network_data", "ranked_coins", "recommendation"]
        result = {}
        for k in keys:
            age = self.age(k)
            result[k] = f"{age:.0f}с назад" if age < 999 else "нет данных"
        return result


# ─── Базовый агент ────────────────────────────────────────────────────────────

class BaseAgent(ABC):
    """
    Базовый класс для всех агентов.
    Каждый агент — daemon thread с автоматическим перезапуском при ошибках.
    """

    def __init__(self, name: str, bus: AgentBus, interval: float) -> None:
        self.name         = name
        self.bus          = bus
        self.interval     = interval
        self._stop        = threading.Event()
        self._cycle_count = 0
        self._errors      = 0
        self._thread      = threading.Thread(
            target=self._run_loop,
            name=f"agent-{name}",
            daemon=True,
        )

    def start(self) -> None:
        log.info(f"[{self.name}] запущен  (интервал={self.interval:.0f}с)")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _run_loop(self) -> None:
        """Основной цикл агента с обработкой ошибок и backoff."""
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self._cycle_count += 1
                self.run_cycle()
                self._errors = 0   # сброс счётчика ошибок при успехе
            except Exception as exc:
                self._errors += 1
                log.warning(f"[{self.name}] цикл #{self._cycle_count} ошибка "
                             f"(всего {self._errors}): {exc}")
                # Экспоненциальный backoff при повторных ошибках
                if self._errors > 3:
                    time.sleep(min(self._errors * 10, 120))

            elapsed   = time.monotonic() - t0
            sleep_for = max(1.0, self.interval - elapsed)
            self._stop.wait(timeout=sleep_for)

    @abstractmethod
    def run_cycle(self) -> None:
        """Основная логика агента — реализуется в подклассах."""

    def _http_get(self, url: str, timeout: int = 10) -> Optional[dict]:
        try:
            r = requests.get(url, timeout=timeout,
                             headers={"User-Agent": "mining-agent/3.0"})
            r.raise_for_status()
            return r.json()  # type: ignore[no-any-return]
        except Exception:
            return None


# ─── Agent 1 — MarketOracle ──────────────────────────────────────────────────

class MarketOracleAgent(BaseAgent):
    """
    Агент 1: Оракул рынка

    Задача: Непрерывно получать актуальные данные о ценах и прибыльности.
    Остальные агенты не делают рыночные запросы — берут из шины.

    Публикует в bus:
      prices        — {coin_id: usd_price}
      wt_coins      — данные WhatToMine (прибыльность по железу)
      btc_24h_change — процент изменения BTC за 24ч (настроение рынка)
    """

    def __init__(self, bus: AgentBus) -> None:
        super().__init__("MarketOracle", bus, interval=300.0)   # 5 мин

    def run_cycle(self) -> None:
        # Цены монет
        ids = ("monero,ergo,ethereum-classic,ravencoin,kaspa,"
               "alephium,zelcash,iron-fish,nexa,bitcoin")
        price_data = self._http_get(
            f"https://api.coingecko.com/api/v3/simple/price"
            f"?ids={ids}&vs_currencies=usd&include_24hr_change=true"
        )

        if price_data:
            prices = {k: float(v.get("usd", 0)) for k, v in price_data.items()}
            btc_change = float(
                price_data.get("bitcoin", {}).get("usd_24h_change", 0) or 0
            )
            self.bus.put_ts("prices", prices)
            self.bus.put("btc_24h_change", btc_change)

            # Настроение рынка
            sentiment = "бычий" if btc_change > 2 else (
                        "медвежий" if btc_change < -2 else "нейтральный")
            self.bus.put("market_sentiment", sentiment)

            log.debug(f"[{self.name}] цены обновлены | BTC 24h: {btc_change:+.1f}% ({sentiment})")

        # WhatToMine — прибыльность по алгоритмам
        wt_data = self._http_get("https://whattomine.com/coins.json")
        if wt_data:
            self.bus.put_ts("wt_coins", wt_data.get("coins", {}))
            log.debug(f"[{self.name}] WhatToMine обновлён ({len(wt_data.get('coins', {}))} монет)")

        # MoneroOcean текущий алго для CPU
        mo_data = self._http_get("https://api.moneroocean.stream/info")
        if mo_data:
            self.bus.put("mo_algo", mo_data.get("algo", "rx/0"))


# ─── Agent 2 — NetworkIntelligence ────────────────────────────────────────────

class NetworkIntelAgent(BaseAgent):
    """
    Агент 2: Сетевая разведка

    Задача: Мониторить сложность и hashrate сети для каждой монеты.
    Снижение сложности = монета становится прибыльнее.
    Рост сложности   = монета скоро станет менее прибыльной.

    Публикует в bus:
      network_data  — {coin: {difficulty, nethash, diff_trend, nethash_trend}}
      diff_alerts   — монеты с сильным изменением сложности
    """

    MAX_DIFF_HISTORY = 12   # 12 × 10 мин = 2 часа истории

    def __init__(self, bus: AgentBus) -> None:
        super().__init__("NetworkIntel", bus, interval=600.0)   # 10 мин
        self._diff_history: dict[str, list[float]] = {}

    def run_cycle(self) -> None:
        wt_coins: dict = self.bus.get("wt_coins", {})
        if not wt_coins:
            return

        network_data: dict[str, dict] = {}
        alerts: list[str] = []

        for coin_name, coin_cfg in GPU_COINS.items():
            coin_id = coin_cfg["coin_id"]

            # Ищем монету в WhatToMine
            wt_entry: Optional[dict] = None
            for wt_name, wt_d in wt_coins.items():
                if coin_id.lower() in wt_name.lower() or coin_name.lower() in wt_name.lower():
                    wt_entry = wt_d
                    break

            if not wt_entry:
                continue

            difficulty = float(wt_entry.get("difficulty", 0) or 0)
            nethash    = float(wt_entry.get("nethash", 0) or 0)
            last_block = int(wt_entry.get("last_block", 0) or 0)

            # История сложности
            if coin_name not in self._diff_history:
                self._diff_history[coin_name] = []
            self._diff_history[coin_name].append(difficulty)
            self._diff_history[coin_name] = (
                self._diff_history[coin_name][-self.MAX_DIFF_HISTORY:]
            )

            # Тренд сложности (%, >0 растёт, <0 падает)
            hist = self._diff_history[coin_name]
            diff_trend = 0.0
            if len(hist) >= 4:
                q = max(1, len(hist) // 4)
                old_avg = statistics.mean(hist[:q])
                new_avg = statistics.mean(hist[-q:])
                if old_avg > 0:
                    diff_trend = (new_avg - old_avg) / old_avg * 100.0

            # Тренд сетевого хешрейта
            nethash_trend = diff_trend   # difficulty ≈ функция от nethash

            network_data[coin_name] = {
                "difficulty":    difficulty,
                "nethash":       nethash,
                "last_block":    last_block,
                "diff_trend":    round(diff_trend, 2),
                "nethash_trend": round(nethash_trend, 2),
                # difficulty падает → mining_signal > 0 (хорошо)
                "mining_signal": round(-diff_trend / 100.0, 4),
            }

            # Алерт при резком росте сложности (>5% за 2ч)
            if diff_trend > 5.0:
                alerts.append(f"{coin_name} сложность +{diff_trend:.1f}%")
            elif diff_trend < -5.0:
                alerts.append(f"{coin_name} сложность {diff_trend:.1f}% ← выгодно!")

        self.bus.put_ts("network_data", network_data)
        self.bus.put("diff_alerts", alerts)

        if alerts:
            log.info(f"[{self.name}] Сетевые сигналы: {'; '.join(alerts[:3])}")
        else:
            log.debug(f"[{self.name}] сеть стабильна ({len(network_data)} монет)")


# ─── Agent 3 — PoolScout ─────────────────────────────────────────────────────

class PoolScoutAgent(BaseAgent):
    """
    Агент 3: Разведчик пулов

    Задача: Непрерывно тестировать латентность пулов и обновлять рекомендации.
    Работает в фоне — не блокирует основной цикл.

    Публикует в bus:
      pool_data   — {coin: {best_pool, latency_ms, reliability}}
      pool_report — текстовый отчёт для логирования
    """

    def __init__(self, bus: AgentBus, pool_opt: PoolOptimizer) -> None:
        super().__init__("PoolScout", bus, interval=900.0)   # 15 мин
        self.pool_opt = pool_opt

    def run_cycle(self) -> None:
        log.debug(f"[{self.name}] тестирую латентность пулов...")
        self.pool_opt.run_full_test(list(GPU_COINS.keys()))

        # Собираем результаты в bus
        pool_data: dict[str, dict] = {}
        for coin in GPU_COINS:
            best  = self.pool_opt.get_best_pool(coin)
            state = self.pool_opt.state.coins.get(coin, {})
            results = state.get("results", [])
            best_r  = results[0] if results else {}

            pool_data[coin] = {
                "best_pool":    best,
                "pool_str":     f"{best['host']}:{best['port']}",
                "latency_ms":   best_r.get("latency_ms", 9999),
                "reliability":  best_r.get("reliability", 0.0),
                "name":         best.get("name", "unknown"),
            }

        self.bus.put_ts("pool_data", pool_data)
        self.bus.put("pool_report", self.pool_opt.latency_report())
        log.info(f"[{self.name}] пулы обновлены")


# ─── Agent 4 — ProfitCalculator ─────────────────────────────────────────────

class ProfitCalcAgent(BaseAgent):
    """
    Агент 4: ML-калькулятор прибыльности

    Задача: Используя данные от Agent1+Agent2, запускать ML анализ
    и вычислять итоговые скоры для всех монет.
    Работает каждые 2 минуты — быстрее, чем основной цикл.

    Требует:
      bus.get("prices")      — от Agent1
      bus.get("wt_coins")    — от Agent1
      bus.get("network_data") — от Agent2
      state.history          — из SwitcherState (read-only)

    Публикует в bus:
      ranked_coins   — [{name, score, usd_net, pred_2h, ...}]
      efficiency_top — лучшая монета по USD/Ватт
      coins_gross    — {coin: usd_gross} для формулы эффективности
    """

    def __init__(self, bus: AgentBus, ml: MLEngine,
                 state_ref: Any,              # SwitcherState (read-only ссылка)
                 gpu_watts: float,
                 elec_kwh: float,
                 elec_cost_fn: Any,           # callable() → float
                 interval_sec: int) -> None:
        super().__init__("ProfitCalc", bus, interval=120.0)   # 2 мин
        self.ml           = ml
        self.state_ref    = state_ref
        self.gpu_watts    = gpu_watts
        self.elec_kwh     = elec_kwh
        self.elec_cost_fn = elec_cost_fn
        self.interval_sec = interval_sec

    def run_cycle(self) -> None:
        prices:   dict = self.bus.get("prices", {})
        wt_coins: dict = self.bus.get("wt_coins", {})
        net_data: dict = self.bus.get("network_data", {})

        if not prices or not wt_coins:
            log.debug(f"[{self.name}] нет данных от MarketOracle, пропускаю")
            return

        elec = self.elec_cost_fn(include_gpu=True)
        btc_price = prices.get("bitcoin", 60000)
        ranked: list[dict] = []
        coins_gross: dict[str, float] = {}
        coins_net:   dict[str, float] = {}

        history: dict = getattr(self.state_ref, "history", {})

        for coin_name, coin_cfg in GPU_COINS.items():
            coin_id  = coin_cfg["coin_id"]
            usd_gross = 0.0
            btc_rev   = 0.0

            # Поиск в WhatToMine
            for wt_name, wt_d in wt_coins.items():
                if coin_id.lower() in wt_name.lower() or coin_name.lower() in wt_name.lower():
                    btc_rev   = float(wt_d.get("btc_revenue", 0) or 0)
                    usd_gross = btc_rev * btc_price
                    break

            if usd_gross <= 0 and coin_id in prices and prices[coin_id] > 0:
                usd_gross = prices[coin_id] * 0.001

            usd_net = max(0.0, usd_gross - elec)
            coins_gross[coin_name] = usd_gross
            coins_net[coin_name]   = usd_net

            # История значений для ML
            records = history.get(coin_name, [])
            values  = [r["usd_net"] for r in records]

            # ML предсказание 2ч
            pred = self.ml.predictor.predict(values, self.interval_sec, hours_ahead=2.0)
            pred_usd  = pred.predicted_usd if pred else usd_net
            pred_conf = pred.confidence    if pred else 0.0
            pred_dir  = pred.trend_dir     if pred else "stable"

            # Импульс
            mom = self.ml.momentum.analyze(values)
            is_accel = mom.is_accelerating if mom else False

            # Тренд из истории
            trend = 0.0
            if len(records) >= 4:
                q = max(1, len(records) // 4)
                old_v = [r["usd_net"] for r in records[:q]]
                new_v = [r["usd_net"] for r in records[-q:]]
                avg_old = sum(old_v) / len(old_v) if old_v else 0
                avg_new = sum(new_v) / len(new_v) if new_v else 0
                trend = (avg_new - avg_old) / avg_old * 100.0 if avg_old > 0 else 0.0

            # Стабильность
            vals_pos = [r["usd_net"] for r in records if r["usd_net"] > 0]
            stability = 0.5
            if len(vals_pos) >= 3:
                import math
                cv = (sum((v - sum(vals_pos) / len(vals_pos)) ** 2
                          for v in vals_pos) / len(vals_pos)) ** 0.5
                cv = cv / (sum(vals_pos) / len(vals_pos)) if sum(vals_pos) > 0 else 1
                stability = float(math.exp(-cv))

            # Сетевой сигнал от Agent2
            mining_signal = 0.0
            if coin_name in net_data:
                mining_signal = float(net_data[coin_name].get("mining_signal", 0))

            # Эффективность v2
            usd_per_watt = 0.0
            if self.gpu_watts > 0 and usd_gross > 0:
                elec_ratio = min(1.0, elec / usd_gross)
                margin     = max(0.0, usd_net / usd_gross)
                usd_per_watt = (usd_net / self.gpu_watts * 1000.0 *
                                (1.0 + margin) * (1.0 - elec_ratio * 0.5))

            # Финальный ML-score
            if pred_conf > 0.3 and pred_usd > 0:
                base = 0.30 * usd_net + 0.70 * pred_usd
                base *= (0.70 + 0.30 * pred_conf)
            else:
                base = usd_net

            trend_bonus  = min(max(trend * 0.03, -0.15), 0.15)
            stability_w  = 0.85 + stability * 0.15
            momentum_b   = 1.05 if is_accel else 1.0
            network_b    = 1.0 + max(-0.10, min(0.10, mining_signal))
            eff_b        = 1.0 + min(usd_per_watt / 1000.0 * 0.10, 0.15)

            final_score = (base
                           * (1.0 + trend_bonus)
                           * stability_w
                           * momentum_b
                           * network_b
                           * eff_b)

            ranked.append({
                "name":          coin_name,
                "algo":          coin_cfg["algo"],
                "usd_gross":     round(usd_gross, 8),
                "usd_net":       round(usd_net, 8),
                "electricity_cost": round(elec, 6),
                "trend_pct":     round(trend, 2),
                "stability":     round(stability, 3),
                "pred_usd_2h":   round(pred_usd, 8),
                "pred_confidence": round(pred_conf, 3),
                "pred_direction":  pred_dir,
                "momentum_accel":  is_accel,
                "usd_per_watt":  round(usd_per_watt, 6),
                "mining_signal": round(mining_signal, 4),
                "final_score":   round(final_score, 8),
                "history_pts":   len(records),
            })

        # Сортировка
        ranked.sort(key=lambda x: x["final_score"], reverse=True)

        # Efficiency ranking v2
        eff_rank = self.ml.rank_by_efficiency(
            coins_net, self.gpu_watts, coins_gross, self.elec_kwh)
        efficiency_top = eff_rank[0].coin if eff_rank else None

        self.bus.put_ts("ranked_coins", ranked)
        self.bus.put("coins_gross", coins_gross)
        self.bus.put("efficiency_top", efficiency_top)
        log.debug(f"[{self.name}] рассчитал {len(ranked)} монет | "
                  f"лидер: {ranked[0]['name'] if ranked else '—'}")


# ─── Agent 5 — DecisionMaker ─────────────────────────────────────────────────

class DecisionMakerAgent(BaseAgent):
    """
    Агент 5: Принятие решений

    Задача: Агрегировать сигналы от всех агентов и формировать
    финальную рекомендацию с объяснением.

    Сигнальная модель (взвешенная сумма):
      profit_signal   — разница скоров лучшей и текущей монеты  (вес 0.50)
      network_signal  — тренд сложности лучшей монеты           (вес 0.20)
      momentum_signal — ускорение тренда лучшей монеты          (вес 0.15)
      efficiency_sig  — эффективность USD/Ватт vs текущей       (вес 0.15)
      ─────────────────────────────────────────────────────────────────────
      total > threshold → рекомендация: переключить
      total ≤ threshold → рекомендация: оставить текущую

    Публикует в bus:
      recommendation — Recommendation dataclass
    """

    WEIGHTS = {
        "profit":     0.50,
        "network":    0.20,
        "momentum":   0.15,
        "efficiency": 0.15,
    }

    def __init__(self, bus: AgentBus, state_ref: Any,
                 switch_threshold: float = 0.05) -> None:
        super().__init__("DecisionMaker", bus, interval=60.0)   # 1 мин
        self.state_ref  = state_ref
        self.threshold  = switch_threshold

    def run_cycle(self) -> None:
        ranked:   list[dict] = self.bus.get("ranked_coins", [])
        net_data: dict       = self.bus.get("network_data", {})
        eff_top:  Optional[str] = self.bus.get("efficiency_top")

        if not ranked:
            return

        best     = ranked[0]
        current  = getattr(self.state_ref, "current_gpu_coin", None)
        cur_data = next((r for r in ranked if r["name"] == current), None)

        # ── Вычисляем сигналы ──────────────────────────────────────────
        signals: dict[str, float] = {}

        # 1. Profit signal: нормализованная разница скоров
        if cur_data and cur_data["final_score"] > 0:
            profit_signal = ((best["final_score"] - cur_data["final_score"])
                             / cur_data["final_score"])
        else:
            profit_signal = 1.0 if best["usd_net"] > 0 else 0.0
        signals["profit"] = round(profit_signal, 4)

        # 2. Network signal: difficulty trend (нормализован к [-1, +1])
        best_net = net_data.get(best["name"], {})
        net_sig  = float(best_net.get("mining_signal", 0.0))
        net_sig  = max(-1.0, min(1.0, net_sig))
        signals["network"] = round(net_sig, 4)

        # 3. Momentum signal
        signals["momentum"] = 0.3 if best.get("momentum_accel") else 0.0

        # 4. Efficiency signal: лучший по USD/Ватт совпадает с лучшим по score
        if eff_top and eff_top == best["name"]:
            signals["efficiency"] = 0.2
        elif eff_top and eff_top != current:
            signals["efficiency"] = 0.05
        else:
            signals["efficiency"] = 0.0

        # ── Взвешенная сумма ──────────────────────────────────────────
        total = sum(self.WEIGHTS[k] * v for k, v in signals.items())
        confidence = max(0.0, min(1.0, total))

        # ── Решение ──────────────────────────────────────────────────
        should_switch = (
            best["name"] != current
            and profit_signal >= self.threshold
            and total > 0
        )

        # ── Формируем объяснение ──────────────────────────────────────
        reasons: list[str] = []
        if profit_signal > 0:
            pct = profit_signal * 100
            reasons.append(f"скор выше на +{pct:.1f}%")
        if best.get("pred_direction") == "up" and best.get("pred_confidence", 0) > 0.4:
            reasons.append(f"прогноз ↑ (уверенность {best['pred_confidence']:.0%})")
        if net_sig > 0.05:
            reasons.append("сложность сети снижается")
        if best.get("momentum_accel"):
            reasons.append("тренд ускоряется ⚡")
        if eff_top == best["name"]:
            reasons.append("лучший USD/Ватт")
        if not should_switch and current:
            reasons = [f"продолжаем {current} (выигрыш {profit_signal*100:.1f}% < "
                       f"порога {self.threshold*100:.0f}%)"]

        # ── Срочность ────────────────────────────────────────────────
        if profit_signal > 0.20:
            urgency = "high"
        elif profit_signal > 0.08:
            urgency = "medium"
        else:
            urgency = "low"

        rec = Recommendation(
            should_switch   = should_switch,
            target_coin     = best["name"] if should_switch else (current or best["name"]),
            confidence      = round(confidence, 3),
            reasons         = reasons,
            urgency         = urgency,
            timestamp       = time.time(),
            signals         = signals,
            improvement_pct = round(profit_signal * 100, 2),
        )
        self.bus.put_ts("recommendation", rec)

        log.debug(
            f"[{self.name}] {'SWITCH→'+best['name'] if should_switch else 'HOLD'} | "
            f"conf={rec.confidence:.2f} urgency={urgency} | "
            f"profit={signals['profit']:+.3f} net={signals['network']:+.3f}"
        )


# ─── AgentSwarm ─────────────────────────────────────────────────────────────

class AgentSwarm:
    """
    Управляет всеми 5 агентами.

    Запуск:  swarm.start()   → все агенты начинают работу в фоне
    Чтение:  swarm.bus       → обращайтесь напрямую к шине
    Стоп:    swarm.stop()    → graceful shutdown всех агентов
    """

    def __init__(self, *,
                 ml:              MLEngine,
                 pool_opt:        PoolOptimizer,
                 state_ref:       Any,
                 gpu_watts:       float,
                 elec_kwh_price:  float,
                 elec_cost_fn:    Any,
                 interval_sec:    int,
                 switch_threshold: float) -> None:

        self.bus = AgentBus()

        self._agents: list[BaseAgent] = [
            MarketOracleAgent(self.bus),
            NetworkIntelAgent(self.bus),
            PoolScoutAgent(self.bus, pool_opt),
            ProfitCalcAgent(
                bus=self.bus, ml=ml, state_ref=state_ref,
                gpu_watts=gpu_watts, elec_kwh=elec_kwh_price,
                elec_cost_fn=elec_cost_fn, interval_sec=interval_sec,
            ),
            DecisionMakerAgent(self.bus, state_ref, switch_threshold),
        ]

    def start(self) -> None:
        log.info("━" * 50)
        log.info("  AgentSwarm: запускаю 5 AI агентов")
        log.info("━" * 50)
        for agent in self._agents:
            agent.start()
            time.sleep(0.2)   # небольшой сдвиг чтобы агенты не стартовали одновременно

    def stop(self) -> None:
        log.info("AgentSwarm: останавливаю агентов...")
        for agent in self._agents:
            agent.stop()

    def wait_for_first_data(self, timeout: float = 120.0) -> bool:
        """
        Ждёт пока Agent1 не получит первые данные рынка.
        Возвращает True если данные появились в timeout секунд.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.bus.is_fresh("prices", max_age_sec=timeout):
                return True
            time.sleep(2.0)
        return False

    def get_recommendation(self) -> Optional[Recommendation]:
        """Читает последнюю рекомендацию от Agent5."""
        return self.bus.get("recommendation")  # type: ignore[return-value]

    def status(self) -> dict[str, Any]:
        """Краткий статус всех агентов и шины."""
        return {
            "agents": {
                a.name: {
                    "alive":  a.is_alive(),
                    "cycles": a._cycle_count,
                    "errors": a._errors,
                }
                for a in self._agents
            },
            "bus_ages": self.bus.status_report(),
        }
