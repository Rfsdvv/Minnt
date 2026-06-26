#!/usr/bin/env python3
"""
Pool Optimizer — автоматический выбор лучшего пула по латентности
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Алгоритм:
  1. Для каждой монеты хранится список пулов (host:port)
  2. Каждые RETEST_CYCLES циклов тестируем латентность TCP
  3. Выбираем пул с наименьшей средней латентностью
  4. Штрафуем ненадёжные пулы (повышаем их "латентность")
  5. Результат кешируется в /config/pool_latency.json

Метрика: время TCP handshake в мс (socket.connect)
Это лучше ICMP ping — пулы иногда блокируют ping, но порт всегда открыт.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import json
import logging
import socket
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger("pool-optimizer")

# ─── Список пулов по монетам ─────────────────────────────────────────────────
# Формат: {монета: [{host, port, name}]}
POOL_CATALOG: dict[str, list[dict]] = {
    "Ergo": [
        {"host": "auto.moneroocean.stream", "port": 20128, "name": "MoneroOcean"},
        {"host": "eu1.herominers.com",       "port": 10250, "name": "HeroMiners EU"},
        {"host": "us1.herominers.com",       "port": 10250, "name": "HeroMiners US"},
        {"host": "ergo.2miners.com",         "port": 8888,  "name": "2Miners"},
        {"host": "erg.woolypooly.com",       "port": 3100,  "name": "WoolyPooly"},
    ],
    "Ethereum Classic": [
        {"host": "auto.moneroocean.stream",  "port": 20128, "name": "MoneroOcean"},
        {"host": "eu1-etc.ethermine.org",    "port": 4444,  "name": "Ethermine EU"},
        {"host": "us1-etc.ethermine.org",    "port": 4444,  "name": "Ethermine US"},
        {"host": "etc.2miners.com",          "port": 1010,  "name": "2Miners"},
        {"host": "etc.hiveon.com",           "port": 4444,  "name": "Hiveon"},
    ],
    "Ravencoin": [
        {"host": "auto.moneroocean.stream",  "port": 20128, "name": "MoneroOcean"},
        {"host": "rvn.2miners.com",          "port": 6060,  "name": "2Miners"},
        {"host": "eu1.herominers.com",       "port": 10240, "name": "HeroMiners EU"},
        {"host": "rvn.woolypooly.com",       "port": 55555, "name": "WoolyPooly"},
    ],
    "Kaspa": [
        {"host": "pool.acc.kz",             "port": 5555,  "name": "AccPool"},
        {"host": "kas.acc.kz",              "port": 5555,  "name": "AccPool KAS"},
        {"host": "eu1.herominers.com",      "port": 1132,  "name": "HeroMiners EU"},
        {"host": "kas.f2pool.com",          "port": 3001,  "name": "F2Pool"},
    ],
    "Alephium": [
        {"host": "auto.moneroocean.stream",  "port": 20128, "name": "MoneroOcean"},
        {"host": "eu1.herominers.com",       "port": 1199,  "name": "HeroMiners EU"},
        {"host": "alph.woolypooly.com",      "port": 3106,  "name": "WoolyPooly"},
    ],
    "Flux": [
        {"host": "auto.moneroocean.stream",  "port": 20128, "name": "MoneroOcean"},
        {"host": "eu.fluxpools.net",         "port": 7777,  "name": "FluxPools EU"},
        {"host": "us.fluxpools.net",         "port": 7777,  "name": "FluxPools US"},
    ],
    "Nexa": [
        {"host": "auto.moneroocean.stream",  "port": 20128, "name": "MoneroOcean"},
        {"host": "eu1.herominers.com",       "port": 1120,  "name": "HeroMiners EU"},
    ],
    "Ironfish": [
        {"host": "auto.moneroocean.stream",  "port": 20128, "name": "MoneroOcean"},
        {"host": "eu1.herominers.com",       "port": 1145,  "name": "HeroMiners EU"},
    ],
}

# Резервный пул если ничего не работает
FALLBACK_POOL = {"host": "auto.moneroocean.stream", "port": 20128, "name": "MoneroOcean"}

# ─── Типы данных ─────────────────────────────────────────────────────────────

@dataclass
class PoolResult:
    """Результат тестирования одного пула."""
    host:          str
    port:          int
    name:          str
    latency_ms:    float          # средняя латентность в мс
    success_count: int            # успешных тестов
    fail_count:    int            # неудачных тестов
    last_tested:   float          # timestamp последнего теста
    reliability:   float          # 0–1 (доля успешных тестов)
    score:         float          # итоговый балл (меньше = лучше)


@dataclass
class CoinPoolState:
    """Состояние пулов для одной монеты."""
    coin:        str
    best_pool:   dict             # {host, port, name}
    results:     list[dict]       # список PoolResult (dict для JSON)
    last_tested: float = 0.0
    test_count:  int   = 0


@dataclass
class PoolOptimizerState:
    """Полное состояние оптимизатора."""
    coins: dict[str, dict] = field(default_factory=dict)   # coin → CoinPoolState dict


# ─── Тестирование латентности ────────────────────────────────────────────────

def _measure_tcp_latency(host: str, port: int, timeout: float = 3.0) -> Optional[float]:
    """
    Измеряет время TCP handshake до host:port в миллисекундах.
    Возвращает None если соединение не удалось.
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        t0 = time.monotonic()
        result = sock.connect_ex((host, port))
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        sock.close()
        if result == 0:
            return round(elapsed_ms, 2)
        return None
    except (socket.timeout, OSError):
        return None


def _test_pool(pool: dict, samples: int = 3) -> PoolResult:
    """
    Тестирует пул SAMPLES раз и возвращает средние показатели.
    """
    host = pool["host"]
    port = pool["port"]
    name = pool.get("name", f"{host}:{port}")

    latencies: list[float] = []
    fails = 0

    for _ in range(samples):
        lat = _measure_tcp_latency(host, port)
        if lat is not None:
            latencies.append(lat)
        else:
            fails += 1
        time.sleep(0.1)  # небольшая пауза между попытками

    success = len(latencies)
    avg_lat = sum(latencies) / success if success > 0 else 9999.0
    reliability = success / samples

    # Итоговый балл: латентность / надёжность
    # Ненадёжный пул с малой латентностью хуже надёжного с большой
    score = avg_lat / max(reliability, 0.01)

    return PoolResult(
        host=host,
        port=port,
        name=name,
        latency_ms=round(avg_lat, 1),
        success_count=success,
        fail_count=fails,
        last_tested=time.time(),
        reliability=round(reliability, 2),
        score=round(score, 1),
    )


# ─── Pool Optimizer ───────────────────────────────────────────────────────────

class PoolOptimizer:
    """
    Тестирует пулы для каждой монеты и выбирает оптимальный.

    Использование:
        optimizer = PoolOptimizer(config_dir=Path("/config"))
        best = optimizer.get_best_pool("Ergo")
        # → {"host": "eu1.herominers.com", "port": 10250, "name": "HeroMiners EU"}
    """

    # Через сколько циклов switcher'а перетестировать пулы
    RETEST_EVERY_N_CYCLES = 6    # ~3 часа при 30-мин интервале
    TCP_SAMPLES           = 2    # количество TCP проб на пул
    MAX_WORKERS           = 8    # параллельных тестов

    def __init__(self, config_dir: Path) -> None:
        self.config_dir   = config_dir
        self.state_path   = config_dir / "pool_latency.json"
        self.state        = self._load_state()
        self._cycle_count = 0

    # ── Загрузка / сохранение ──────────────────────────────────────────

    def _load_state(self) -> PoolOptimizerState:
        if self.state_path.exists():
            try:
                raw   = json.loads(self.state_path.read_text())
                state = PoolOptimizerState(coins=raw.get("coins", {}))
                log.info(f"Pool state загружен ({len(state.coins)} монет)")
                return state
            except Exception as e:
                log.warning(f"Не удалось загрузить pool_latency.json: {e}")
        return PoolOptimizerState()

    def _save_state(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(asdict(self.state), ensure_ascii=False, indent=2)
        )

    # ── Тестирование пулов ─────────────────────────────────────────────

    def _test_coin_pools(self, coin: str) -> CoinPoolState:
        """Тестирует все пулы для монеты параллельно."""
        pools = POOL_CATALOG.get(coin, [FALLBACK_POOL])
        log.info(f"  Тестирую {len(pools)} пулов для {coin}...")

        results: list[PoolResult] = []

        with ThreadPoolExecutor(max_workers=min(self.MAX_WORKERS, len(pools))) as ex:
            futures = {ex.submit(_test_pool, p, self.TCP_SAMPLES): p for p in pools}
            for future in as_completed(futures):
                try:
                    result = future.result(timeout=15)
                    results.append(result)
                except Exception as e:
                    pool = futures[future]
                    log.debug(f"    Ошибка теста {pool['host']}: {e}")

        # Сортируем по score (меньше = лучше)
        results.sort(key=lambda r: r.score)

        # Логируем топ-3
        for i, r in enumerate(results[:3]):
            status = "✓" if r.reliability > 0.5 else "✗"
            log.info(
                f"    {i+1}. {r.name:<25} {r.latency_ms:>7.1f}ms  "
                f"reliability={r.reliability:.0%}  {status}"
            )

        # Лучший — первый после сортировки с reliability > 0
        best = next((r for r in results if r.reliability > 0), None)
        best_pool = {"host": best.host, "port": best.port, "name": best.name} \
                    if best else FALLBACK_POOL

        return CoinPoolState(
            coin=coin,
            best_pool=best_pool,
            results=[asdict(r) for r in results],
            last_tested=time.time(),
            test_count=(self.state.coins.get(coin, {}).get("test_count", 0) + 1),
        )

    def run_full_test(self, coins: Optional[list[str]] = None) -> None:
        """Тестирует пулы для всех указанных монет."""
        targets = coins or list(POOL_CATALOG.keys())
        log.info(f"Pool Optimizer: тестирую пулы для {len(targets)} монет")

        for coin in targets:
            result = self._test_coin_pools(coin)
            self.state.coins[coin] = asdict(result)
            log.info(f"  Лучший пул для {coin}: {result.best_pool['name']} "
                     f"({result.best_pool['host']}:{result.best_pool['port']})")

        self._save_state()
        log.info("Pool Optimizer: тестирование завершено")

    # ── Получение лучшего пула ─────────────────────────────────────────

    def get_best_pool(self, coin: str) -> dict:
        """
        Возвращает лучший пул для монеты.
        Если данных нет — возвращает первый из каталога (fallback).
        """
        coin_data = self.state.coins.get(coin)
        if coin_data and coin_data.get("best_pool"):
            return coin_data["best_pool"]

        # Ещё не тестировали → берём первый из каталога
        pools = POOL_CATALOG.get(coin, [FALLBACK_POOL])
        return {"host": pools[0]["host"], "port": pools[0]["port"], "name": pools[0]["name"]}

    def get_pool_string(self, coin: str) -> str:
        """Возвращает строку host:port для передачи майнеру."""
        pool = self.get_best_pool(coin)
        return f"{pool['host']}:{pool['port']}"

    def should_retest(self) -> bool:
        """Нужно ли перетестировать пулы в этом цикле."""
        self._cycle_count += 1
        return self._cycle_count % self.RETEST_EVERY_N_CYCLES == 1

    def latency_report(self) -> str:
        """Краткий отчёт о текущих лучших пулах."""
        if not self.state.coins:
            return "нет данных (тест ещё не запускался)"
        lines = []
        for coin, data in self.state.coins.items():
            bp = data.get("best_pool", {})
            if bp:
                results = data.get("results", [])
                best_r  = results[0] if results else {}
                lat_str = f"{best_r.get('latency_ms', '?')}ms" if best_r else "?"
                lines.append(f"  {coin:<22} → {bp.get('name','?'):<25} {lat_str}")
        return "\n".join(lines) if lines else "нет данных"
