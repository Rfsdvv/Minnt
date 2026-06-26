#!/bin/bash
# ============================================================
#  monitor.sh — быстрый статус всех майнеров
#  Запуск: bash monitor.sh
# ============================================================

BOLD='\033[1m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
RED='\033[0;31m'; CYAN='\033[0;36m'; MUTED='\033[0;37m'; NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$SCRIPT_DIR/.mining_config"

# Читаем .env
[ -f "$SCRIPT_DIR/.env" ] && source "$SCRIPT_DIR/.env"

echo -e "${CYAN}${BOLD}"
echo "  ╔══════════════════════════════════════════════╗"
echo "  ║         Mining Status Dashboard              ║"
echo "  ╚══════════════════════════════════════════════╝"
echo -e "${NC}"

# ─── Контейнеры ──────────────────────────────────────────────
echo -e "${BOLD}  Контейнеры:${NC}"
for name in mining-ai-switcher mining-cpu mining-nvidia mining-amd mining-telegram mining-dashboard; do
    status=$(docker inspect --format='{{.State.Status}}' "$name" 2>/dev/null)
    if [ -z "$status" ]; then continue; fi
    if [ "$status" = "running" ]; then
        uptime=$(docker inspect --format='{{.State.StartedAt}}' "$name" 2>/dev/null | cut -c1-19)
        echo -e "  ${GREEN}●${NC} ${BOLD}$name${NC}  running  (с $uptime)"
    else
        echo -e "  ${RED}●${NC} ${BOLD}$name${NC}  ${RED}$status${NC}"
    fi
done
echo ""

# ─── Текущая монета/алгоритм ─────────────────────────────────
GPU_CONF=$(docker volume inspect mining-auto_mining-config --format '{{.Mountpoint}}' 2>/dev/null)/gpu_config.env
[ -f "$GPU_CONF" ] && source "$GPU_CONF" 2>/dev/null || true

if [ -n "$COIN" ]; then
    echo -e "  ${BOLD}GPU монета:${NC}   ${GREEN}${BOLD}$COIN${NC}  (алго: $ALGO)"
fi

# ─── Хешрейт CPU (XMRig API) ─────────────────────────────────
CPU_HR=$(curl -sf http://localhost:13337/2/summary 2>/dev/null | \
         python3 -c "import sys,json; d=json.load(sys.stdin); hs=d.get('hashrate',{}).get('total',[0]); print(f'{float(hs[0] or 0)/1000:.2f} KH/s')" 2>/dev/null)
if [ -n "$CPU_HR" ] && [ "$CPU_HR" != "0.00 KH/s" ]; then
    echo -e "  ${BOLD}CPU хешрейт:${NC}  ${GREEN}$CPU_HR${NC}"
else
    echo -e "  ${BOLD}CPU хешрейт:${NC}  ${MUTED}нет данных (XMRig API недоступен)${NC}"
fi

# ─── Хешрейт GPU (lolMiner API) ──────────────────────────────
GPU_HR=$(curl -sf http://localhost:16000 2>/dev/null | \
         python3 -c "import sys,json; d=json.load(sys.stdin); gpus=d.get('GPUs',[]); hr=sum(float(g.get('Performance',{}).get('Hashrate [H/s]',0)) for g in gpus); print(f'{hr/1e6:.2f} MH/s')" 2>/dev/null)
if [ -n "$GPU_HR" ] && [ "$GPU_HR" != "0.00 MH/s" ]; then
    echo -e "  ${BOLD}GPU хешрейт:${NC}  ${GREEN}$GPU_HR${NC}"
else
    echo -e "  ${BOLD}GPU хешрейт:${NC}  ${MUTED}нет данных (lolMiner API недоступен)${NC}"
fi

echo ""

# ─── Последние 5 решений AI ──────────────────────────────────
echo -e "${BOLD}  Последние решения AI:${NC}"
docker logs mining-ai-switcher --tail 20 2>/dev/null | \
    grep -E "РЕШЕНИЕ|ПЕРЕКЛЮЧЕНИЕ|Анализ|Суммарный" | tail -5 | \
    while IFS= read -r line; do echo "  $line"; done

echo ""

# ─── Переключений всего ──────────────────────────────────────
SWITCHES=$(docker logs mining-ai-switcher 2>/dev/null | grep -c "ПЕРЕКЛЮЧЕНИЕ:" || true)
echo -e "  ${BOLD}Переключений GPU:${NC}  $SWITCHES"

# ─── Кошелёк ─────────────────────────────────────────────────
if [ -n "$WALLET" ]; then
    SHORT="${WALLET:0:10}...${WALLET: -6}"
    echo -e "  ${BOLD}Кошелёк:${NC}          $SHORT"
    echo -e "  ${BOLD}Мониторинг:${NC}       ${CYAN}https://moneroocean.stream/#/dashboard?addr=$WALLET${NC}"
fi

echo ""

# ─── Веб-дашборд ─────────────────────────────────────────────
if docker inspect mining-dashboard &>/dev/null; then
    HOST_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
    echo -e "  ${BOLD}Dashboard:${NC}  ${CYAN}http://${HOST_IP:-localhost}:8080${NC}"
fi

echo ""
echo -e "  ${MUTED}Логи в реальном времени:  docker logs -f mining-ai-switcher${NC}"
echo ""
