#!/usr/bin/env python3
"""
AI Mining Profit Switcher — v4.0 (AgentSwarm Edition)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Архитектура: 5 параллельных AI агентов + тонкий главный цикл.

  Агенты работают в фоне непрерывно → данные всегда свежие.
  Главный цикл только ЧИТАЕТ готовые решения из AgentBus.

  Время цикла v3: ~15–30с (последовательные API вызовы + ML)
  Время цикла v4: ~1–2с   (только чтение из шины + действие)

  Агент → Задача                    → Интервал
  ──────────────────────────────────────────────
  1. MarketOracle     → Цены + WTM  → 5 мин
  2. NetworkIntel     → Сложность   → 10 мин
  3. PoolScout        → Латентность → 15 мин
  4. ProfitCalc       → ML + скоры  → 2 мин
  5. DecisionMaker    → Рекомендация → 1 мин
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import json
import logging
import os
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import requests

from agents import AgentSwarm, Recommendation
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
log = logging.getLogger("switcher")


# ─── Типы данных ─────────────────────────────────────────────────────────────

@dataclass
class ProfitRecord:
    timestamp:   str
    usd_gross:   float
    usd_net:     float
    btc_revenue: float


@dataclass
class MinerStats:
    hashrate_h:      float = 0.0
    accepted_shares: int   = 0
    rejected_shares: int   = 0
    uptime_sec:      int   = 0
    error: Optional[str]   = None


@dataclass
class SwitcherState:
    current_gpu_coin:  Optional[str]       = None
    current_gpu_score: float               = 0.0
    last_daily_report: Optional[str]       = None
    history:           dict[str, list[dict]] = field(default_factory=dict)
    total_switches:    int                 = 0
    start_time:        str                 = field(
        default_factory=lambda: datetime.now().isoformat())
    cpu_hr_history:    list[float]         = field(default_factory=list)
    gpu_hr_history:    list[float]         = field(default_factory=list)


# ─── Вспомогательные функции ─────────────────────────────────────────────────

def _http_get(url: str, timeout: int = 5) -> Optional[dict]:
    try:
        r = requests.get(url, timeout=timeout,
                         headers={"User-Agent": "mining-switcher/4.0"})
        r.raise_for_status()
        return r.json()  # type: ignore[no-any-return]
    except Exception:
        return None


def calc_electricity_cost(include_gpu: bool = False) -> float:
    watts = POWER_CPU_WATTS + (POWER_GPU_WATTS if include_gpu else 0)
    return (watts / 1000.0) * 24.0 * ELECTRICITY_KWH_PRICE


def get_xmrig_stats() -> MinerStats:
    data = _http_get("http://mining-cpu:13337/2/summary")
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
        return MinerStats(error="ошибка")


def get_moneroocean_profit_xmr(wallet: str) -> float:
    if not wallet:
        return 0.0
    data = _http_get(
        f"https://api.moneroocean.stream/miner/{wallet}/chart/profit/alltime", timeout=10)
    if data and isinstance(data, dict):
        values = [float(v) for v in data.values() if v]
        if values:
            return values[-1] / 1e12
    return 0.0


def fmt_hr(h: float) -> str:
    for unit, div in [("TH/s", 1e12), ("GH/s", 1e9), ("MH/s", 1e6), ("KH/s", 1e3)]:
        if h >= div:
            return f"{h/div:.2f} {unit}"
    return f"{h:.0f} H/s" if h > 0 else "—"


def add_to_history(history: dict[str, list[dict]],
                   coin: str, record: ProfitRecord) -> None:
    if coin not in history:
        history[coin] = []
    history[coin].append(asdict(record))
    if len(history[coin]) > MAX_HISTORY:
        history[coin] = history[coin][-MAX_HISTORY:]


# ─── Docker + конфиг ─────────────────────────────────────────────────────────

def restart_container(name: str) -> bool:
    try:
        r = subprocess.run(["docker", "restart", name],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            log.info(f"  Контейнер {name} перезапущен")
            return True
        log.warning(f"  Ошибка рестарта {name}: {r.stderr.strip()}")
        return False
    except Exception as e:
        log.warning(f"  Docker: {e}")
        return False


def write_gpu_config(coin_name: str, coin_cfg: dict, pool_str: str) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CONFIG_DIR / "gpu_config.env").write_text(
        f"# AI Switcher v4.0 — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"ALGO={coin_cfg['algo']}\n"
        f"POOL={pool_str}\n"
        f"COIN={coin_name}\n"
    )


def push_event(event_type: str, message: str, extra: Optional[dict] = None) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    path = CONFIG_DIR / "events.json"
    events: list[dict] = []
    if path.exists():
        try:
            events = json.loads(path.read_text())
        except Exception:
            events = []
    ev: dict = {"type": event_type,
                "timestamp": datetime.now().isoformat(),
                "message": message}
    if extra:
        ev.update(extra)
    (CONFIG_DIR / "events.json").write_text(
        json.dumps((events + [ev])[-100:], ensure_ascii=False, indent=2))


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


# ─── Главный класс ────────────────────────────────────────────────────────────

class MiningController:
    """
    Тонкий главный контроллер v4.0.

    Делегирует аналитику AgentSwarm, сам только:
      • Читает Recommendation от Agent5
      • Применяет переключение GPU при необходимости
      • Мониторит CPU хешрейт и аномалии
      • Пишет историю, состояние, события
      • Формирует ежедневный отчёт
    """

    def __init__(self) -> None:
        self.state    = load_state()
        self.ml       = MLEngine(interval_sec=CHECK_INTERVAL)
        self.pool_opt = PoolOptimizer(config_dir=CONFIG_DIR)
        self.current_interval = CHECK_INTERVAL

        # Создаём AgentSwarm — передаём state по ссылке (агенты читают history)
        self.swarm = AgentSwarm(
            ml=self.ml,
            pool_opt=self.pool_opt,
            state_ref=self.state,
            gpu_watts=POWER_GPU_WATTS,
            elec_kwh_price=ELECTRICITY_KWH_PRICE,
            elec_cost_fn=calc_electricity_cost,
            interval_sec=CHECK_INTERVAL,
            switch_threshold=SWITCH_THRESHOLD,
        )

    # ── Один цикл ──────────────────────────────────────────────────────────

    def tick(self) -> None:
        """
        Один цикл главного контроллера.
        Большинство работы уже сделано агентами — здесь только действия.
        """
        now = datetime.now()
        bus = self.swarm.bus

        log.info("━" * 66)
        log.info(f"  Switcher v4.0  |  {now.strftime('%Y-%m-%d %H:%M:%S')}  "
                 f"|  интервал {self.current_interval // 60}м")
        log.info("━" * 66)

        # ── 1. Свежесть данных агентов ─────────────────────────────────
        bus_ages = bus.status_report()
        log.info("AgentBus: " + "  ".join(f"{k}={v}" for k, v in bus_ages.items()))

        # ── 2. CPU мониторинг ──────────────────────────────────────────
        cpu_stats = get_xmrig_stats()
        prices    = bus.get("prices", {})
        xmr_price = prices.get("monero", 0)
        mo_algo   = bus.get("mo_algo", "rx/0")

        cpu_usd  = get_moneroocean_profit_xmr(WALLET) * xmr_price
        cpu_net  = max(0.0, cpu_usd - calc_electricity_cost(include_gpu=False))
        hr_str   = fmt_hr(cpu_stats.hashrate_h) if not cpu_stats.error else cpu_stats.error

        log.info(f"CPU  →  MoneroOcean  |  алго: {mo_algo}  |  {hr_str}  "
                 f"|  ~${cpu_net:.5f}/день")

        # Аномалия CPU
        if cpu_stats.hashrate_h > 0:
            self.state.cpu_hr_history.append(cpu_stats.hashrate_h)
            self.state.cpu_hr_history = self.state.cpu_hr_history[-48:]
            if len(self.state.cpu_hr_history) > 5:
                a = self.ml.detect_miner_anomaly(
                    cpu_stats.hashrate_h, self.state.cpu_hr_history[:-1])
                if a.is_anomaly:
                    log.warning(f"⚠ АНОМАЛИЯ CPU: -{a.drop_pct:.1f}%  "
                                f"(ожидалось {fmt_hr(a.expected_hr)}, Z={a.z_score:.1f}σ)")
                    push_event("anomaly", f"CPU хешрейт упал на {a.drop_pct:.1f}%",
                               {"drop_pct": a.drop_pct, "z_score": a.z_score})

        # ── 3. GPU — читаем рекомендацию от Agent5 ─────────────────────
        if GPU_TYPE != "none":
            self._apply_recommendation(bus)

        # ── 4. Обновляем историю CPU ───────────────────────────────────
        add_to_history(self.state.history, "__cpu__", ProfitRecord(
            timestamp=now.isoformat(), usd_gross=cpu_usd,
            usd_net=cpu_net, btc_revenue=0.0))

        # ── 5. Обновляем историю GPU из данных Agent4 ──────────────────
        ranked: list[dict] = bus.get("ranked_coins", [])
        for coin_data in ranked:
            add_to_history(self.state.history, coin_data["name"], ProfitRecord(
                timestamp=now.isoformat(),
                usd_gross=coin_data["usd_gross"],
                usd_net=coin_data["usd_net"],
                btc_revenue=0.0,
            ))

        # ── 6. Адаптивный интервал (из волатильности шины) ─────────────
        all_values: dict[str, list[float]] = {}
        for k, v in self.state.history.items():
            if k != "__cpu__" and v:
                all_values[k] = [r["usd_net"] for r in v]
        new_interval = self.ml.get_adaptive_interval(all_values)
        if new_interval != self.current_interval:
            log.info(f"Адаптивный интервал: {self.current_interval // 60}м "
                     f"→ {new_interval // 60}м")
            self.current_interval = new_interval

        # ── 7. Ежедневный отчёт в 09:00 ───────────────────────────────
        today = str(date.today())
        if self.state.last_daily_report != today and now.hour >= 9:
            self._daily_report(cpu_net, prices)
            self.state.last_daily_report = today

        # ── 8. Статус агентов ──────────────────────────────────────────
        swarm_status = self.swarm.status()
        for name, info in swarm_status["agents"].items():
            status_str = "✓" if info["alive"] else "✗ DEAD"
            log.debug(f"  Agent [{name}]: {status_str}  "
                      f"cycles={info['cycles']}  errors={info['errors']}")

        log.info(f"Следующий цикл через {self.current_interval // 60} мин")
        save_state(self.state)

    # ── Применение рекомендации от Agent5 ─────────────────────────────────

    def _apply_recommendation(self, bus: object) -> None:
        from agents import AgentBus
        if not isinstance(bus, AgentBus):
            return

        rec: Optional[Recommendation] = bus.get("recommendation")
        ranked: list[dict] = bus.get("ranked_coins", [])

        if not ranked:
            log.info("GPU: агент ProfitCalc ещё не вычислил скоры — ожидаю...")
            return

        # Показываем топ монет
        log.info("  ┌──────────────────────────────────────────────────────────────────┐")
        log.info("  │  Монета              Net/д     Прогноз 2ч     Тренд   Балл ML   │")
        log.info("  ├──────────────────────────────────────────────────────────────────┤")
        for i, c in enumerate(ranked[:6]):
            mark   = "◀" if i == 0 else " "
            accel  = "⚡" if c.get("momentum_accel") else " "
            p_dir  = {"up": "↑", "down": "↓", "stable": "→"}.get(
                c.get("pred_direction", "stable"), "→")
            p_conf = c.get("pred_confidence", 0)
            pred_s = (f"{p_dir}${c.get('pred_usd_2h', 0):.5f}(c={p_conf:.2f})"
                      if p_conf > 0.3 else "нет прогноза     ")
            log.info(
                f"  │{mark} {c['name']:<20} ${c['usd_net']:.5f}  "
                f"{pred_s:<22}  "
                f"{c.get('trend_pct', 0):+.1f}%   "
                f"{c['final_score']:.6f}{accel}│"
            )
        log.info("  └──────────────────────────────────────────────────────────────────┘")

        # Эффективность v2
        eff_top: Optional[str] = bus.get("efficiency_top")
        if eff_top:
            eff_c = next((c for c in ranked if c["name"] == eff_top), None)
            if eff_c:
                log.info(f"Эффективность v2 (USD/Ватт+маржа): "
                         f"{eff_top} ${eff_c.get('usd_per_watt', 0):.5f}/Ватт·день")

        # Сетевые алерты от Agent2
        diff_alerts: list[str] = bus.get("diff_alerts", [])
        if diff_alerts:
            log.info(f"Сеть: {'; '.join(diff_alerts[:3])}")

        # Решение от Agent5
        if rec is None:
            log.info("GPU: Agent5 (DecisionMaker) ещё формирует первую рекомендацию...")
            # Fallback: используем первую монету из ranked
            if ranked and self.state.current_gpu_coin is None:
                self._switch_gpu(ranked[0], "инициализация (прямая)")
            return

        rec_age = time.time() - rec.timestamp
        log.info(
            f"Рекомендация Agent5: {'SWITCH→'+rec.target_coin if rec.should_switch else 'HOLD'} "
            f"| conf={rec.confidence:.2f} urgency={rec.urgency} "
            f"| {rec.improvement_pct:+.1f}% "
            f"| {rec_age:.0f}с назад"
        )
        if rec.reasons:
            log.info(f"  Обоснование: {'; '.join(rec.reasons[:3])}")

        # Применяем рекомендацию
        if rec.should_switch:
            target = next((c for c in ranked if c["name"] == rec.target_coin), None)
            if target:
                reason = f"Agent5: {'; '.join(rec.reasons[:2])}"
                self._switch_gpu(target, reason)
            else:
                log.warning(f"  Монета {rec.target_coin} не найдена в ranked_coins")
        else:
            # Обновляем score текущей монеты
            cur = next((c for c in ranked if c["name"] == self.state.current_gpu_coin), None)
            if cur:
                self.state.current_gpu_score = cur["final_score"]
            if self.state.current_gpu_coin:
                cur_net = next((c["usd_net"] for c in ranked
                                if c["name"] == self.state.current_gpu_coin), 0.0)
                log.info(f"РЕШЕНИЕ: продолжаем {self.state.current_gpu_coin} "
                         f"| ${cur_net:.5f}/день")

    def _switch_gpu(self, coin_data: dict, reason: str) -> None:
        old = self.state.current_gpu_coin or "—"
        coin_name = coin_data["name"]
        log.info(f"ПЕРЕКЛЮЧЕНИЕ: {old} → {coin_name}  ({reason})")

        # Получаем лучший пул от Agent3
        pool_data: dict = self.swarm.bus.get("pool_data") or {}
        pool_info = pool_data.get(coin_name, {})
        pool_str  = pool_info.get("pool_str") or self.pool_opt.get_pool_string(coin_name)
        pool_name = pool_info.get("name", "default")
        log.info(f"  Пул: {pool_name} ({pool_str})")

        coin_cfg = GPU_COINS.get(coin_name, {"algo": coin_data.get("algo", "AUTO")})
        write_gpu_config(coin_name, coin_cfg, pool_str)

        container = NVIDIA_CONTAINER if GPU_TYPE == "nvidia" else AMD_CONTAINER
        restart_container(container)

        self.state.current_gpu_coin  = coin_name
        self.state.current_gpu_score = coin_data.get("final_score", 0.0)
        self.state.total_switches   += 1

        push_event("switch", f"GPU: {old} → {coin_name} ({reason})", {
            "from_coin": old, "to_coin": coin_name, "reason": reason,
            "usd_net_day": round(coin_data.get("usd_net", 0), 6),
            "algo": coin_cfg.get("algo", ""),
            "pool": pool_str,
            "pred_2h": round(coin_data.get("pred_usd_2h", 0), 6),
            "version": "v4.0",
        })

    # ── Ежедневный отчёт ────────────────────────────────────────────────────

    def _daily_report(self, cpu_net: float, prices: dict) -> None:
        swarm_st = self.swarm.status()
        log.info("=" * 66)
        log.info("  ЕЖЕДНЕВНЫЙ ОТЧЁТ  AI Switcher v4.0 (AgentSwarm)")
        log.info("=" * 66)
        log.info(f"  Кошелёк:          {WALLET[:12]}...{WALLET[-6:]}")
        log.info(f"  Запущен:          {self.state.start_time[:19]}")
        log.info(f"  Переключений GPU: {self.state.total_switches}")
        log.info(f"  CPU доход (net):  ~${cpu_net:.5f}/день")
        if self.state.current_gpu_coin:
            ranked = self.swarm.bus.get("ranked_coins", [])
            cur = next((c for c in ranked if c["name"] == self.state.current_gpu_coin), {})
            gpu_net = cur.get("usd_net", 0)
            log.info(f"  GPU монета:       {self.state.current_gpu_coin}  "
                     f"~${gpu_net:.5f}/день")
        log.info(f"  XMR:  ${prices.get('monero', 0):.2f}  "
                 f"BTC: ${prices.get('bitcoin', 0):,.0f}")
        log.info(f"  Электричество:    ${calc_electricity_cost(GPU_TYPE != 'none'):.4f}/день")
        log.info(f"  Интервал:         {self.current_interval // 60} мин (адаптивный)")
        log.info("  Агенты:")
        for name, info in swarm_st["agents"].items():
            log.info(f"    {name:<20} cycles={info['cycles']}  errors={info['errors']}")
        log.info("=" * 66)

        push_event("daily_report", "Ежедневный отчёт v4.0 (AgentSwarm)", {
            "cpu_net_day":  round(cpu_net, 6),
            "gpu_coin":     self.state.current_gpu_coin,
            "switches":     self.state.total_switches,
            "xmr_price":    prices.get("monero", 0),
            "interval_min": self.current_interval // 60,
        })

    # ── Основной цикл ────────────────────────────────────────────────────────

    def run(self) -> None:
        log.info("=" * 66)
        log.info("  AI Mining Switcher  v4.0  —  AgentSwarm Edition")
        log.info("=" * 66)
        log.info(f"  Кошелёк:   {WALLET[:10]}...{WALLET[-6:] if len(WALLET) > 16 else WALLET}")
        log.info(f"  GPU тип:   {GPU_TYPE}")
        log.info(f"  Интервал:  {CHECK_INTERVAL // 60} мин адаптивный (10–60 мин)")
        log.info(f"  Порог:     {SWITCH_THRESHOLD * 100:.0f}% для переключения")
        log.info(f"  Электр.:   ${ELECTRICITY_KWH_PRICE}/кВт·ч  "
                 f"CPU={POWER_CPU_WATTS}Вт  GPU={POWER_GPU_WATTS}Вт")
        log.info("=" * 66)

        if not WALLET:
            log.error("WALLET не задан!")
            raise SystemExit(1)

        # Запускаем 5 агентов в фоне
        self.swarm.start()

        push_event("start", "AI Switcher v4.0 (AgentSwarm) запущен",
                   {"gpu_type": GPU_TYPE, "version": "4.0", "agents": 5})

        # Ждём первых данных от MarketOracle (Agent1)
        log.info("Ожидаю первых данных от MarketOracle (Agent1)...")
        if not self.swarm.wait_for_first_data(timeout=90.0):
            log.warning("MarketOracle не ответил за 90с — продолжаю без начальных данных")

        # Дополнительная пауза для Agent4/5 (им нужны данные от Agent1)
        log.info("Пауза 15с — агенты вычисляют первые скоры...")
        import time as _time
        _time.sleep(15)

        while True:
            try:
                self.tick()
            except KeyboardInterrupt:
                log.info("Остановка (Ctrl+C)")
                self.swarm.stop()
                break
            except Exception as exc:
                log.error(f"Ошибка tick: {exc}", exc_info=True)
                push_event("error", f"Ошибка: {exc}")

            time.sleep(self.current_interval)


# ─── Точка входа ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    MiningController().run()
