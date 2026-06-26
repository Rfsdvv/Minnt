#!/bin/bash
# ============================================================
#  update.sh — обновление майнеров и кода из GitHub
#  Запуск: sudo bash update.sh
# ============================================================
set -e

BOLD='\033[1m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

log_ok()   { echo -e "  ${GREEN}✓${NC} $1"; }
log_info() { echo -e "  ${YELLOW}→${NC} $1"; }

echo -e "${BOLD}"
echo "  ══════════════════════════════════════"
echo "    Mining Auto-Setup — Обновление"
echo "  ══════════════════════════════════════"
echo -e "${NC}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Читаем текущую конфигурацию
[ -f .env ] && source .env || true
GPU_TYPE="${GPU_TYPE:-none}"

# ─── 1. Обновление кода с GitHub ───────────────────────────
log_info "Получаю последние обновления с GitHub..."
git pull --rebase origin main
log_ok "Код обновлён"

# ─── 2. Определяем compose файлы ───────────────────────────
COMPOSE_FILES="-f docker-compose.yml"
if [ "$GPU_TYPE" = "nvidia" ]; then
    COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.nvidia.yml"
elif [ "$GPU_TYPE" = "amd" ]; then
    COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.amd.yml"
fi

# ─── 3. Пересборка образов ─────────────────────────────────
log_info "Пересобираю Docker образы..."
docker compose $COMPOSE_FILES build --quiet
log_ok "Образы собраны"

# ─── 4. Перезапуск контейнеров ─────────────────────────────
log_info "Перезапускаю контейнеры (без остановки майнинга)..."
docker compose $COMPOSE_FILES up -d --remove-orphans
log_ok "Контейнеры обновлены"

echo ""
echo -e "  ${GREEN}${BOLD}Обновление завершено!${NC}"
echo -e "  Статус: bash monitor.sh"
echo ""
