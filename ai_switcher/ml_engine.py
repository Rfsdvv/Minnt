#!/usr/bin/env python3
"""
ML Engine — AI ядро для предсказания прибыльности майнинга
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Возможности:
  • LinearPredictor  — линейная регрессия на истории прибыли,
                       предсказывает прибыль через N часов
  • MomentumAnalyzer — анализ импульса (ускорение/замедление тренда)
  • VolatilityEngine — индекс волатильности 0–100, адаптивный
                       интервал проверки
  • AnomalyDetector  — обнаружение падения хешрейта (Z-score)
  • EfficiencyRanker — ранжирование монет по прибыли на Ватт
  • CoinCorrelation  — матрица корреляции монет (предсказывает
                       движение одной монеты по другой)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import logging
import math
from dataclasses import dataclass
from typing import Optional

import numpy as np

log = logging.getLogger("ml-engine")


# ─── Типы данных ─────────────────────────────────────────────────────────────

@dataclass
class PredictionResult:
    """Результат предсказания прибыльности."""
    predicted_usd: float          # Предсказанная прибыль USD/день
    confidence: float             # Уверенность 0–1 (R² регрессии)
    trend_dir: str                # "up" | "down" | "stable"
    slope_per_hour: float         # Изменение USD/день в час
    hours_ahead: float            # На сколько часов вперёд предсказание


@dataclass
class MomentumResult:
    """Анализ импульса тренда."""
    momentum: float               # >0 ускоряется, <0 замедляется
    is_accelerating: bool         # Тренд набирает силу
    acceleration_pct: float       # % изменения скорости тренда


@dataclass
class AnomalyResult:
    """Результат детектирования аномалии хешрейта."""
    is_anomaly: bool
    current_hr: float
    expected_hr: float
    z_score: float                # Отклонение в σ (>2 = аномалия)
    drop_pct: float               # Процент падения от нормы


@dataclass
class EfficiencyResult:
    """Эффективность монеты."""
    coin: str
    usd_per_watt_day: float       # USD в день на Ватт
    usd_net: float
    watts: float
    rank: int


@dataclass
class CorrelationResult:
    """Корреляция между двумя монетами."""
    coin_a: str
    coin_b: str
    correlation: float            # -1 до +1 (Пирсон)
    is_strong: bool               # |r| > 0.7


# ─── LinearPredictor ─────────────────────────────────────────────────────────

class LinearPredictor:
    """
    Предсказывает будущую прибыльность монеты через линейную регрессию.

    Алгоритм:
    1. Берём последние N точек истории (usd_net по времени)
    2. Фитируем полином 1-й степени: y = slope·x + intercept
    3. Экстраполируем на hours_ahead часов вперёд
    4. R² показывает насколько линейна зависимость (confidence)
    """

    MIN_POINTS = 4       # минимум точек для надёжного предсказания
    MAX_POINTS = 24      # используем последние 24 точки (12 часов)

    def predict(self,
                values: list[float],
                interval_sec: int,
                hours_ahead: float = 1.0) -> Optional[PredictionResult]:
        """
        Предсказывает прибыль через hours_ahead часов.

        Args:
            values:       список usd_net значений (от старых к новым)
            interval_sec: интервал между точками в секундах
            hours_ahead:  сколько часов вперёд предсказывать

        Returns:
            PredictionResult или None если недостаточно данных
        """
        if len(values) < self.MIN_POINTS:
            return None

        data = np.array(values[-self.MAX_POINTS:], dtype=np.float64)
        n    = len(data)
        x    = np.arange(n, dtype=np.float64)

        # Линейная регрессия: y = ax + b
        coeffs = np.polyfit(x, data, deg=1)
        slope = float(coeffs[0])

        # R² — насколько хорошо линия описывает данные
        y_pred    = np.polyval(coeffs, x)
        ss_res    = float(np.sum((data - y_pred) ** 2))
        ss_tot    = float(np.sum((data - np.mean(data)) ** 2))
        r_squared = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
        confidence = max(0.0, min(1.0, r_squared))

        # Предсказание: сколько точек вперёд соответствует hours_ahead
        steps_ahead  = hours_ahead * 3600 / interval_sec
        predicted_x  = n + steps_ahead
        predicted_usd = float(np.polyval(coeffs, predicted_x))
        predicted_usd = max(0.0, predicted_usd)

        # Скорость изменения в USD/час
        slope_per_hour = slope * 3600 / interval_sec

        # Направление тренда
        if abs(slope_per_hour) < 0.0001:
            trend_dir = "stable"
        elif slope_per_hour > 0:
            trend_dir = "up"
        else:
            trend_dir = "down"

        return PredictionResult(
            predicted_usd=round(predicted_usd, 8),
            confidence=round(confidence, 3),
            trend_dir=trend_dir,
            slope_per_hour=round(slope_per_hour, 8),
            hours_ahead=hours_ahead,
        )

    def predict_best_in_horizon(self,
                                coins_values: dict[str, list[float]],
                                interval_sec: int,
                                hours_ahead: float = 2.0) -> Optional[str]:
        """
        Из всех монет выбирает ту, которая будет наиболее прибыльной
        через hours_ahead часов (с поправкой на уверенность).
        """
        best_coin  = None
        best_score = -1.0

        for coin, values in coins_values.items():
            pred = self.predict(values, interval_sec, hours_ahead)
            if pred is None:
                continue
            # Взвешиваем предсказание на уверенность
            score = pred.predicted_usd * (0.5 + 0.5 * pred.confidence)
            if score > best_score:
                best_score = score
                best_coin  = coin

        return best_coin


# ─── MomentumAnalyzer ────────────────────────────────────────────────────────

class MomentumAnalyzer:
    """
    Анализирует импульс тренда — ускоряется он или замедляется.

    Использует вторую производную (численное дифференцирование).
    Первая производная = скорость изменения.
    Вторая производная = ускорение (импульс).
    """

    MIN_POINTS = 6

    def analyze(self, values: list[float]) -> Optional[MomentumResult]:
        if len(values) < self.MIN_POINTS:
            return None

        arr = np.array(values[-self.MIN_POINTS:], dtype=np.float64)

        # Первая производная (скорость)
        velocity = np.gradient(arr)
        # Вторая производная (ускорение)
        acceleration = np.gradient(velocity)

        # Средние значения последних точек
        recent_vel   = float(np.mean(velocity[-3:]))
        recent_accel = float(np.mean(acceleration[-3:]))

        # Процент изменения скорости
        old_vel = float(np.mean(velocity[:3]))
        accel_pct = 0.0
        if abs(old_vel) > 1e-10:
            accel_pct = (recent_vel - old_vel) / abs(old_vel) * 100.0

        return MomentumResult(
            momentum=round(recent_accel, 8),
            is_accelerating=recent_accel > 0 and recent_vel > 0,
            acceleration_pct=round(accel_pct, 2),
        )


# ─── VolatilityEngine ────────────────────────────────────────────────────────

class VolatilityEngine:
    """
    Рассчитывает индекс волатильности монеты и адаптивный интервал проверки.

    Высокая волатильность → проверяем чаще (каждые 10 мин).
    Низкая волатильность  → проверяем реже  (каждые 60 мин).

    Индекс волатильности: нормализованный CV (коэффициент вариации).
    CV = σ/μ, приведённый к диапазону 0–100.
    """

    # Диапазон адаптивных интервалов
    MIN_INTERVAL_SEC  =  600    # 10 минут при макс. волатильности
    MAX_INTERVAL_SEC  = 3600    # 60 минут при мин. волатильности
    DEFAULT_INTERVAL  = 1800    # 30 минут по умолчанию

    def calc_index(self, values: list[float]) -> float:
        """
        Возвращает индекс волатильности 0–100.
        0 = абсолютно стабильно, 100 = крайне волатильно.
        """
        valid = [v for v in values if v > 0]
        if len(valid) < 3:
            return 50.0   # неизвестно → средняя волатильность

        arr  = np.array(valid, dtype=np.float64)
        mean = float(np.mean(arr))
        std  = float(np.std(arr))

        if mean <= 0:
            return 50.0

        cv = std / mean  # coefficient of variation

        # CV=0 → 0, CV=0.5 → ~63, CV=1.0 → ~86, CV=2.0 → ~98
        # Используем логистическую нормализацию
        normalized = (1.0 - math.exp(-cv * 2.0)) * 100.0
        return round(min(100.0, normalized), 1)

    def suggest_interval(self, volatility_index: float,
                         base_interval: int = DEFAULT_INTERVAL) -> int:
        """
        Рассчитывает адаптивный интервал на основе волатильности.

        При volatility=100 → MIN_INTERVAL_SEC
        При volatility=0   → MAX_INTERVAL_SEC
        """
        factor = 1.0 - (volatility_index / 100.0)
        interval = self.MIN_INTERVAL_SEC + factor * (self.MAX_INTERVAL_SEC - self.MIN_INTERVAL_SEC)
        # Округляем до ближайших 5 минут
        interval = round(interval / 300) * 300
        return int(max(self.MIN_INTERVAL_SEC, min(self.MAX_INTERVAL_SEC, interval)))

    def market_summary(self, all_volatilities: dict[str, float]) -> str:
        """Текстовое описание состояния рынка."""
        if not all_volatilities:
            return "нет данных"
        avg = sum(all_volatilities.values()) / len(all_volatilities)
        if avg < 20:
            return f"стабильный (σ={avg:.0f})"
        if avg < 50:
            return f"умеренный (σ={avg:.0f})"
        if avg < 75:
            return f"волатильный (σ={avg:.0f})"
        return f"крайне волатильный (σ={avg:.0f})"


# ─── AnomalyDetector ─────────────────────────────────────────────────────────

class AnomalyDetector:
    """
    Обнаруживает аномальное падение хешрейта методом Z-score.

    Z = (current - mean) / std

    Z < -2 → хешрейт упал более чем на 2σ от нормы → аномалия.
    Это соответствует вероятности ~97.7% что это не случайное отклонение.
    """

    ANOMALY_THRESHOLD_Z  = -2.0   # Z < -2 = аномалия
    MIN_HISTORY_POINTS   =  5     # минимум точек истории

    def detect(self, current_hr: float,
               hr_history: list[float]) -> AnomalyResult:
        """
        Проверяет является ли current_hr аномально низким.

        Args:
            current_hr:  текущий хешрейт в H/s
            hr_history:  история хешрейтов (от старых к новым)
        """
        if len(hr_history) < self.MIN_HISTORY_POINTS or current_hr <= 0:
            return AnomalyResult(
                is_anomaly=False,
                current_hr=current_hr,
                expected_hr=0.0,
                z_score=0.0,
                drop_pct=0.0,
            )

        arr  = np.array(hr_history, dtype=np.float64)
        mean = float(np.mean(arr))
        std  = float(np.std(arr))

        z_score   = (current_hr - mean) / std if std > 0 else 0.0
        drop_pct  = (mean - current_hr) / mean * 100.0 if mean > 0 else 0.0
        is_anomaly = z_score < self.ANOMALY_THRESHOLD_Z and drop_pct > 10.0

        return AnomalyResult(
            is_anomaly=is_anomaly,
            current_hr=current_hr,
            expected_hr=round(mean, 0),
            z_score=round(z_score, 2),
            drop_pct=round(drop_pct, 1),
        )


# ─── EfficiencyRanker ────────────────────────────────────────────────────────

class EfficiencyRanker:
    """
    Ранжирует монеты по эффективности — прибыль на Ватт потребляемой мощности.

    Это важно при высоких ценах на электричество:
    монета с чуть меньшей прибылью но меньшим потреблением
    может оказаться выгоднее.

    Формула v2 (улучшенная):
      Учитываем три фактора:
        1. USD/Ватт·день      — базовая производительность
        2. Маржа прибыли       — (net / gross), что остаётся после электричества
        3. Штраф энергоёмкости — чем больше доля электричества в gross, тем хуже

      Итог: efficiency_index = usd_per_watt × (1 + margin) × (1 - elec_ratio)
      Монета с net=$0.01/д при 200Вт лучше монеты с net=$0.01/д при 300Вт.
      Монета с маржой 80% лучше монеты с маржой 20% при той же net прибыли.
    """

    def rank(self,
             coins: dict[str, float],          # coin_name → usd_net
             watts: float,
             coins_gross: Optional[dict[str, float]] = None,   # coin_name → usd_gross
             elec_kwh_price: float = 0.10) -> list[EfficiencyResult]:
        """
        Ранжирует монеты по улучшенной формуле эффективности v2.

        Args:
            coins:          {монета: USD/день чистая прибыль (net)}
            watts:          потребление GPU в Ваттах
            coins_gross:    {монета: USD/день валовая прибыль} (опционально)
            elec_kwh_price: цена кВт·ч в USD (для расчёта электричества)

        Returns:
            Список EfficiencyResult от лучшего к худшему.
        """
        elec_cost_day = (watts / 1000.0) * 24.0 * elec_kwh_price

        results = []
        for coin, usd_net in coins.items():
            # Валовая прибыль: берём из coins_gross или вычисляем
            usd_gross = (coins_gross or {}).get(coin, usd_net + elec_cost_day)
            if usd_gross <= 0:
                usd_gross = max(usd_net, 0.0001)

            # 1. Базовый USD/Ватт (мUSD для читаемости)
            usd_per_watt = usd_net / watts * 1000.0 if watts > 0 else 0.0

            # 2. Маржа прибыли: 0–1 (1 = всё идёт нам, 0 = нет прибыли)
            margin = max(0.0, min(1.0, usd_net / usd_gross))

            # 3. Доля электричества в gross: чем меньше — тем лучше
            elec_ratio = max(0.0, min(1.0, elec_cost_day / usd_gross))

            # Итоговый индекс эффективности
            efficiency_index = usd_per_watt * (1.0 + margin) * (1.0 - elec_ratio * 0.5)

            results.append(EfficiencyResult(
                coin=coin,
                usd_per_watt_day=round(efficiency_index, 6),
                usd_net=usd_net,
                watts=watts,
                rank=0,
            ))

        results.sort(key=lambda r: r.usd_per_watt_day, reverse=True)
        for i, r in enumerate(results):
            r.rank = i + 1

        return results


# ─── CoinCorrelation ─────────────────────────────────────────────────────────

class CoinCorrelation:
    """
    Анализирует корреляцию между монетами.

    Если две монеты сильно коррелируют (r > 0.8), то движение одной
    предсказывает движение другой с задержкой ~1 интервал.

    Использует корреляцию Пирсона через numpy.corrcoef.
    """

    STRONG_THRESHOLD  = 0.70   # |r| > 0.7 = сильная корреляция
    MIN_POINTS        = 8

    def compute_matrix(self,
                       histories: dict[str, list[float]]) -> list[CorrelationResult]:
        """
        Вычисляет корреляцию между всеми парами монет.

        Args:
            histories: {монета: [usd_net значения]}

        Returns:
            Список CorrelationResult (только значимые корреляции)
        """
        results: list[CorrelationResult] = []
        coins = [c for c, v in histories.items() if len(v) >= self.MIN_POINTS]

        for i in range(len(coins)):
            for j in range(i + 1, len(coins)):
                a_coin = coins[i]
                b_coin = coins[j]

                a_vals = histories[a_coin][-self.MIN_POINTS:]
                b_vals = histories[b_coin][-self.MIN_POINTS:]

                # Выравниваем длины
                min_len = min(len(a_vals), len(b_vals))
                a_arr = np.array(a_vals[-min_len:], dtype=np.float64)
                b_arr = np.array(b_vals[-min_len:], dtype=np.float64)

                # Нормализуем перед корреляцией (z-score нормализация)
                if np.std(a_arr) > 0 and np.std(b_arr) > 0:
                    corr_matrix = np.corrcoef(a_arr, b_arr)
                    r = float(corr_matrix[0, 1])
                else:
                    r = 0.0

                if abs(r) >= self.STRONG_THRESHOLD:
                    results.append(CorrelationResult(
                        coin_a=a_coin,
                        coin_b=b_coin,
                        correlation=round(r, 3),
                        is_strong=True,
                    ))

        return sorted(results, key=lambda x: abs(x.correlation), reverse=True)

    def predict_from_leader(self,
                            leader_coin: str,
                            leader_values: list[float],
                            follower_values: list[float],
                            interval_sec: int) -> Optional[float]:
        """
        Если coin A растёт и сильно коррелирует с coin B,
        предсказывает будущее значение coin B.

        Использует лаговую регрессию: B(t+1) ≈ f(A(t))
        """
        min_len = min(len(leader_values), len(follower_values)) - 1
        if min_len < self.MIN_POINTS:
            return None

        # X = leader[:-1], Y = follower[1:] (лаг = 1 интервал)
        x = np.array(leader_values[-min_len - 1:-1], dtype=np.float64)
        y = np.array(follower_values[-min_len:],      dtype=np.float64)

        coeffs = np.polyfit(x, y, deg=1)
        next_leader = leader_values[-1]
        predicted   = float(np.polyval(coeffs, next_leader))
        return max(0.0, predicted)


# ─── Фасад MLEngine ──────────────────────────────────────────────────────────

class MLEngine:
    """
    Единая точка входа для всех ML/AI операций.
    Используется из switcher.py.
    """

    def __init__(self, interval_sec: int = 1800) -> None:
        self.interval_sec   = interval_sec
        self.predictor      = LinearPredictor()
        self.momentum       = MomentumAnalyzer()
        self.volatility     = VolatilityEngine()
        self.anomaly        = AnomalyDetector()
        self.efficiency     = EfficiencyRanker()
        self.correlation    = CoinCorrelation()

    def full_coin_analysis(self,
                           coin: str,
                           values: list[float]) -> dict:
        """
        Полный AI анализ одной монеты.
        Возвращает dict со всеми показателями.
        """
        result: dict = {"coin": coin}

        # Предсказание через 1ч и 4ч
        pred_1h = self.predictor.predict(values, self.interval_sec, hours_ahead=1.0)
        pred_4h = self.predictor.predict(values, self.interval_sec, hours_ahead=4.0)
        result["pred_1h"]  = pred_1h
        result["pred_4h"]  = pred_4h

        # Импульс
        mom = self.momentum.analyze(values)
        result["momentum"] = mom

        # Волатильность
        vol_index = self.volatility.calc_index(values)
        result["volatility"] = vol_index

        return result

    def get_adaptive_interval(self,
                              all_histories: dict[str, list[float]]) -> int:
        """Рассчитывает адаптивный интервал проверки."""
        all_vol: dict[str, float] = {}
        for coin, values in all_histories.items():
            if values:
                all_vol[coin] = self.volatility.calc_index(values)

        if not all_vol:
            return self.interval_sec

        avg_vol  = sum(all_vol.values()) / len(all_vol)
        interval = self.volatility.suggest_interval(avg_vol, self.interval_sec)
        return interval

    def detect_miner_anomaly(self,
                              current_hr: float,
                              hr_history: list[float]) -> AnomalyResult:
        """Проверяет хешрейт на аномалию."""
        return self.anomaly.detect(current_hr, hr_history)

    def rank_by_efficiency(self,
                           coins_net: dict[str, float],
                           gpu_watts: float,
                           coins_gross: Optional[dict[str, float]] = None,
                           elec_kwh_price: float = 0.10) -> list[EfficiencyResult]:
        """Ранжирует монеты по улучшенной эффективности v2 (USD/Ватт + маржа + электр.)."""
        return self.efficiency.rank(coins_net, gpu_watts, coins_gross, elec_kwh_price)

    def get_correlations(self,
                         histories: dict[str, list[float]]) -> list[CorrelationResult]:
        """Анализирует корреляции между монетами."""
        return self.correlation.compute_matrix(histories)

    def log_insights(self,
                     coin: str,
                     values: list[float],
                     interval_sec: int) -> None:
        """Логирует AI-инсайты для монеты."""
        if len(values) < 4:
            return

        pred = self.predictor.predict(values, interval_sec, 1.0)
        mom  = self.momentum.analyze(values)
        vol  = self.volatility.calc_index(values)

        parts = []
        if pred:
            arrow = "↑" if pred.trend_dir == "up" else ("↓" if pred.trend_dir == "down" else "→")
            parts.append(f"прогноз 1ч: ${pred.predicted_usd:.5f} {arrow} (conf={pred.confidence:.2f})")
        if mom:
            accel = "ускоряется" if mom.is_accelerating else "замедляется"
            parts.append(f"импульс: {accel} ({mom.acceleration_pct:+.1f}%)")
        parts.append(f"волатильность: {vol:.0f}/100")

        if parts:
            log.info(f"  AI [{coin}]: {' | '.join(parts)}")
