#!/usr/bin/env python3
"""
Telegram Notification Bot для Mining Auto-Setup
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Отправляет уведомления в Telegram:
  • Переключение алгоритма GPU
  • Ежедневный отчёт о прибыли
  • Ошибки и рестарты
  • Ответы на команды /status /profit /help

Настройка:
  1. Создайте бота у @BotFather → получите TELEGRAM_TOKEN
  2. Напишите боту /start → получите ваш TELEGRAM_CHAT_ID
  3. Добавьте в .env:
       TELEGRAM_TOKEN=123456:ABC-DEF...
       TELEGRAM_CHAT_ID=987654321
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

import os
import json
import time
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

# ─── Конфиг ──────────────────────────────────────────────────────────────────
TOKEN       = os.getenv("TELEGRAM_TOKEN", "")
CHAT_ID     = os.getenv("TELEGRAM_CHAT_ID", "")
CONFIG_DIR  = Path(os.getenv("CONFIG_DIR", "/config"))
POLL_SEC    = int(os.getenv("TELEGRAM_POLL_SEC", 30))   # интервал проверки событий

API_URL     = f"https://api.telegram.org/bot{TOKEN}"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("tg-bot")


# ─── Telegram API ─────────────────────────────────────────────────────────────

def tg_send(text: str, parse_mode: str = "HTML") -> bool:
    """Отправляет сообщение в чат."""
    if not TOKEN or not CHAT_ID:
        return False
    try:
        resp = requests.post(f"{API_URL}/sendMessage", json={
            "chat_id":    CHAT_ID,
            "text":       text,
            "parse_mode": parse_mode,
        }, timeout=10)
        return resp.status_code == 200
    except Exception as e:
        log.warning(f"Telegram ошибка: {e}")
        return False


def tg_get_updates(offset: int = 0) -> list[dict]:
    """Получает входящие сообщения (команды) от пользователя."""
    if not TOKEN:
        return []
    try:
        resp = requests.get(f"{API_URL}/getUpdates",
                            params={"offset": offset, "timeout": 5},
                            timeout=10)
        if resp.status_code == 200:
            return resp.json().get("result", [])
    except Exception:
        pass
    return []


# ─── Чтение состояния майнинга ────────────────────────────────────────────────

def read_state() -> Optional[dict]:
    path = CONFIG_DIR / "state.json"
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            pass
    return None


def read_events() -> list[dict]:
    path = CONFIG_DIR / "events.json"
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            pass
    return []


def read_current_algo() -> str:
    path = CONFIG_DIR / "gpu_config.env"
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith("COIN="):
                return line.split("=", 1)[1].strip()
    return "—"


# ─── Форматирование сообщений ────────────────────────────────────────────────

def fmt_event(event: dict) -> str:
    """Преобразует событие в красивое Telegram сообщение."""
    etype = event.get("type", "")
    ts    = event.get("timestamp", "")[:19].replace("T", " ")

    if etype == "switch":
        old  = event.get("from_coin", "—")
        new  = event.get("to_coin", "—")
        usd  = event.get("usd_net_day", 0)
        algo = event.get("algo", "—")
        return (
            f"🔄 <b>Переключение GPU</b>\n"
            f"  {old} → <b>{new}</b>\n"
            f"  Алгоритм: {algo}\n"
            f"  Прибыль: ~${usd:.4f}/день\n"
            f"  <i>{ts}</i>"
        )
    elif etype == "daily_report":
        cpu  = event.get("cpu_net_day", 0)
        coin = event.get("gpu_coin", "—")
        sw   = event.get("total_switches", 0)
        xmr  = event.get("xmr_price_usd", 0)
        return (
            f"📊 <b>Ежедневный отчёт</b>\n"
            f"  CPU доход: ~${cpu:.4f}/день\n"
            f"  GPU монета: {coin}\n"
            f"  Переключений: {sw}\n"
            f"  XMR: ${xmr:.2f}\n"
            f"  <i>{ts}</i>"
        )
    elif etype == "error":
        msg = event.get("message", "")
        return f"❌ <b>Ошибка</b>\n{msg}\n<i>{ts}</i>"
    elif etype == "start":
        gpu = event.get("gpu_type", "—")
        return (
            f"✅ <b>Mining Bot запущен</b>\n"
            f"  GPU: {gpu}\n"
            f"  <i>{ts}</i>"
        )
    else:
        return f"ℹ️ {event.get('message', etype)}\n<i>{ts}</i>"


def status_message() -> str:
    """Формирует сообщение /status."""
    state = read_state()
    algo  = read_current_algo()
    now   = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if not state:
        return "⚠️ Нет данных о состоянии (switcher ещё не запустился?)"

    gpu_coin = state.get("current_gpu_coin") or "—"
    switches = state.get("total_switches", 0)
    started  = state.get("start_time", "—")[:19].replace("T", " ")

    return (
        f"⛏ <b>Статус майнинга</b>\n\n"
        f"  GPU монета:   <b>{gpu_coin}</b> ({algo})\n"
        f"  Переключений: {switches}\n"
        f"  Запущен:      {started}\n"
        f"  Время:        {now}"
    )


def help_message() -> str:
    return (
        "⛏ <b>Mining Bot — команды</b>\n\n"
        "/status  — текущее состояние\n"
        "/profit  — прибыль за 24ч\n"
        "/help    — эта справка"
    )


def profit_message() -> str:
    """Формирует сообщение /profit из истории событий."""
    events = read_events()
    # Ищем последний daily_report
    for ev in reversed(events):
        if ev.get("type") == "daily_report":
            cpu = ev.get("cpu_net_day", 0)
            coin = ev.get("gpu_coin", "—")
            xmr = ev.get("xmr_price_usd", 0)
            ts  = ev.get("timestamp", "")[:19].replace("T", " ")
            return (
                f"💰 <b>Прибыль (последний отчёт)</b>\n\n"
                f"  CPU: ~${cpu:.4f}/день\n"
                f"  GPU монета: {coin}\n"
                f"  XMR: ${xmr:.2f}\n"
                f"  <i>Отчёт: {ts}</i>"
            )
    return "ℹ️ Ежедневный отчёт ещё не сформирован (ждите 09:00)"


# ─── Основной цикл ────────────────────────────────────────────────────────────

class TelegramBot:
    def __init__(self) -> None:
        self.last_event_index = 0   # индекс последнего отправленного события
        self.tg_offset        = 0   # offset для getUpdates

    def sync_initial_events(self) -> None:
        """При старте пропускаем уже существующие события (не спамим)."""
        events = read_events()
        self.last_event_index = len(events)
        log.info(f"Пропускаю {self.last_event_index} существующих событий")

    def process_new_events(self) -> None:
        """Отправляет в Telegram все новые события из events.json."""
        events = read_events()
        new = events[self.last_event_index:]
        for event in new:
            msg = fmt_event(event)
            if tg_send(msg):
                log.info(f"Отправлено: {event.get('type')} — {event.get('message','')[:40]}")
        self.last_event_index = len(events)

    def process_commands(self) -> None:
        """Обрабатывает входящие команды от пользователя."""
        updates = tg_get_updates(offset=self.tg_offset)
        for upd in updates:
            self.tg_offset = upd["update_id"] + 1
            msg = upd.get("message", {})
            text = msg.get("text", "").strip()

            if text.startswith("/status"):
                tg_send(status_message())
            elif text.startswith("/profit"):
                tg_send(profit_message())
            elif text.startswith("/help") or text.startswith("/start"):
                tg_send(help_message())

    def run(self) -> None:
        log.info("Telegram Bot запущен")
        if not TOKEN:
            log.warning("TELEGRAM_TOKEN не задан — бот работает в режиме без уведомлений")
            # Висим чтобы контейнер не падал
            while True:
                time.sleep(3600)

        if not CHAT_ID:
            log.warning("TELEGRAM_CHAT_ID не задан — напишите боту /start чтобы узнать свой ID")

        self.sync_initial_events()
        tg_send("✅ <b>Mining Bot подключён</b>\nОтправьте /help для списка команд")

        while True:
            try:
                self.process_new_events()
                self.process_commands()
            except Exception as e:
                log.error(f"Ошибка: {e}", exc_info=True)
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    TelegramBot().run()
