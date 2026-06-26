#!/usr/bin/env python3
"""
Mining Dashboard — веб-интерфейс мониторинга
Порт: 8080
Читает данные из /config/ (shared volume с AI switcher)
и из API майнеров (XMRig :13337, lolMiner :16000)
"""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from flask import Flask, jsonify, render_template

CONFIG_DIR = Path(os.getenv("CONFIG_DIR", "/config"))
GPU_TYPE   = os.getenv("GPU_TYPE", "none")

app = Flask(__name__)


# ─── Вспомогательные функции ─────────────────────────────────────────────────

def safe_read_json(path: Path) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            pass
    return None


def api_get(url: str) -> Any:
    try:
        return requests.get(url, timeout=3).json()
    except Exception:
        return None


def fmt_hr(h: float) -> str:
    if h >= 1e12:
        return f"{h/1e12:.2f} TH/s"
    if h >= 1e9:
        return f"{h/1e9:.2f} GH/s"
    if h >= 1e6:
        return f"{h/1e6:.2f} MH/s"
    if h >= 1e3:
        return f"{h/1e3:.2f} KH/s"
    return f"{h:.0f} H/s" if h > 0 else "—"


def fmt_uptime(secs: int) -> str:
    h, m = divmod(secs // 60, 60)
    return f"{h}ч {m}м"


# ─── Сбор данных ─────────────────────────────────────────────────────────────

def collect_data() -> dict:
    state      = safe_read_json(CONFIG_DIR / "state.json") or {}
    events     = safe_read_json(CONFIG_DIR / "events.json") or []
    gpu_config = {}

    gpu_path = CONFIG_DIR / "gpu_config.env"
    if gpu_path.exists():
        for line in gpu_path.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                gpu_config[k.strip()] = v.strip()

    # XMRig CPU stats
    cpu_api = api_get("http://mining-cpu:13337/2/summary") or {}
    cpu_hr  = 0.0
    cpu_acc = 0
    cpu_rej = 0
    cpu_up  = 0
    if cpu_api:
        hs = cpu_api.get("hashrate", {})
        cpu_hr  = float((hs.get("total") or [0])[0] or 0)
        res     = cpu_api.get("results", {})
        cpu_acc = int(res.get("shares_good", 0))
        total   = int(res.get("shares_total", 0))
        cpu_rej = max(0, total - cpu_acc)
        cpu_up  = int(cpu_api.get("uptime", 0))

    # lolMiner GPU stats
    gpu_container = "mining-nvidia" if GPU_TYPE == "nvidia" else "mining-amd"
    gpu_api = api_get(f"http://{gpu_container}:16000") or {}
    gpu_hr  = 0.0
    gpu_acc = 0
    gpu_rej = 0
    gpu_up  = 0
    if gpu_api:
        gpus    = gpu_api.get("GPUs", [{}])
        gpu_hr  = sum(float(g.get("Performance", {}).get("Hashrate [H/s]", 0)) for g in gpus)
        session = gpu_api.get("Session", {})
        gpu_acc = int(session.get("Accepted", 0))
        gpu_rej = int(session.get("Rejected", 0))
        gpu_up  = int(session.get("Uptime", 0))

    # История прибыли для графика (последние 24 точки)
    history = state.get("history", {})
    cpu_history = history.get("__cpu__", [])[-24:]
    chart_labels = [r["timestamp"][11:16] for r in cpu_history]
    chart_values = [round(r["usd_net"], 6) for r in cpu_history]

    # Лучшая GPU монета из истории
    best_gpu: dict[str, Any] = {}
    current_coin = state.get("current_gpu_coin", "")
    if current_coin and current_coin in history:
        records = history[current_coin]
        if records:
            best_gpu = records[-1]

    return {
        "now":            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "gpu_type":       GPU_TYPE,
        "current_coin":   current_coin or "—",
        "current_algo":   gpu_config.get("ALGO", "—"),
        "switches":       state.get("total_switches", 0),
        "started":        (state.get("start_time") or "—")[:19].replace("T", " "),
        # CPU
        "cpu_hr":         fmt_hr(cpu_hr),
        "cpu_accepted":   cpu_acc,
        "cpu_rejected":   cpu_rej,
        "cpu_uptime":     fmt_uptime(cpu_up),
        "cpu_online":     cpu_hr > 0,
        "cpu_usd_day":    round(best_gpu.get("usd_net", 0), 6),
        # GPU
        "gpu_hr":         fmt_hr(gpu_hr),
        "gpu_accepted":   gpu_acc,
        "gpu_rejected":   gpu_rej,
        "gpu_uptime":     fmt_uptime(gpu_up),
        "gpu_online":     gpu_hr > 0,
        "gpu_usd_day":    round((best_gpu or {}).get("usd_net", 0), 6),
        # Последние события
        "events":         list(reversed(events[-20:])),
        # График
        "chart_labels":   chart_labels,
        "chart_values":   chart_values,
    }


# ─── Роуты ───────────────────────────────────────────────────────────────────

@app.route("/")
def index() -> str:
    data = collect_data()
    return render_template("index.html", **data)


@app.route("/api/stats")
def api_stats():
    return jsonify(collect_data())


@app.route("/health")
def health():
    return "ok", 200


# ─── Запуск ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=False)
