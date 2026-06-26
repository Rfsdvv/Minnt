#!/bin/bash
# ============================================================
#  Mining Auto-Setup — CPU + GPU (NVIDIA/AMD) + AI Switcher
#  Запуск: sudo bash install.sh
# ============================================================
set -e

BOLD='\033[1m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

banner() {
    echo -e "${CYAN}"
    echo "  ╔══════════════════════════════════════════════╗"
    echo "  ║    Mining Auto-Setup  |  AI Profit Switcher  ║"
    echo "  ║    CPU + GPU (NVIDIA/AMD)  |  Docker Linux   ║"
    echo "  ╚══════════════════════════════════════════════╝"
    echo -e "${NC}"
}

log_ok()   { echo -e "  ${GREEN}✓${NC} $1"; }
log_warn() { echo -e "  ${YELLOW}!${NC} $1"; }
log_err()  { echo -e "  ${RED}✗${NC} $1"; exit 1; }
log_info() { echo -e "  ${CYAN}→${NC} $1"; }

# -----------------------------------------------------------
# 1. Проверка прав
# -----------------------------------------------------------
check_root() {
    if [[ $EUID -ne 0 ]]; then
        log_err "Запустите от root: sudo bash install.sh"
    fi
    log_ok "Права root"
}

# -----------------------------------------------------------
# 2. Установка Docker
# -----------------------------------------------------------
install_docker() {
    if command -v docker &>/dev/null; then
        log_ok "Docker уже установлен: $(docker --version | cut -d' ' -f3)"
        return
    fi
    log_info "Устанавливаю Docker..."
    apt-get update -qq
    curl -fsSL https://get.docker.com | sh
    systemctl enable docker --now
    log_ok "Docker установлен"

    # Docker Compose plugin
    if ! docker compose version &>/dev/null 2>&1; then
        apt-get install -y -qq docker-compose-plugin
    fi
    log_ok "Docker Compose готов"
}

# -----------------------------------------------------------
# 3. Определение GPU
# -----------------------------------------------------------
detect_gpu() {
    GPU_TYPE="none"

    if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null 2>&1; then
        GPU_TYPE="nvidia"
        GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)
        log_ok "NVIDIA GPU: $GPU_NAME"
        install_nvidia_toolkit
    elif lspci 2>/dev/null | grep -qi 'VGA.*AMD\|VGA.*Radeon\|3D.*AMD'; then
        GPU_TYPE="amd"
        log_ok "AMD GPU обнаружен"
        check_amd_devices
    else
        log_warn "GPU не обнаружен — только CPU майнинг"
    fi
}

install_nvidia_toolkit() {
    if dpkg -l 2>/dev/null | grep -q nvidia-container-toolkit; then
        log_ok "NVIDIA Container Toolkit уже установлен"
        return
    fi
    log_info "Устанавливаю NVIDIA Container Toolkit..."
    curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | \
        gpg --dearmor -o /usr/share/keyrings/nvidia-ct-keyring.gpg
    
    DIST=$(. /etc/os-release && echo "$ID$VERSION_ID")
    curl -sL "https://nvidia.github.io/libnvidia-container/${DIST}/libnvidia-container.list" | \
        sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-ct-keyring.gpg] https://#g' | \
        tee /etc/apt/sources.list.d/nvidia-ct.list > /dev/null
    
    apt-get update -qq && apt-get install -y -qq nvidia-container-toolkit
    nvidia-ctk runtime configure --runtime=docker
    systemctl restart docker
    log_ok "NVIDIA Container Toolkit установлен"
}

check_amd_devices() {
    if [[ ! -e /dev/kfd ]]; then
        log_warn "/dev/kfd не найден. Установите ROCm или amdgpu драйвер."
        log_warn "Ubuntu: https://rocm.docs.amd.com/en/latest/deploy/linux/quick_start.html"
    fi
}

# -----------------------------------------------------------
# 4. Ввод кошелька
# -----------------------------------------------------------
get_wallet() {
    echo ""
    echo -e "  ${BOLD}Введите адрес кошелька:${NC}"
    echo "    XMR (Monero) — рекомендуется для CPU/GPU"
    echo "    BTC           — через NiceHash"
    echo ""
    
    while true; do
        read -rp "  Кошелёк: " WALLET
        if [[ -n "$WALLET" ]]; then
            break
        fi
        log_warn "Кошелёк не может быть пустым"
    done

    read -rp "  Имя воркера [worker1]: " WORKER
    WORKER="${WORKER:-worker1}"

    log_ok "Кошелёк: ${WALLET:0:10}...${WALLET: -6}"
    log_ok "Воркер: $WORKER"
}

# -----------------------------------------------------------
# 5. Создание .env файла
# -----------------------------------------------------------
create_env() {
    echo ""
    echo -e "  ${BOLD}Telegram уведомления (необязательно, Enter — пропустить):${NC}"
    echo "  Создайте бота у @BotFather → получите TOKEN"
    read -rp "  Telegram Token: " TG_TOKEN
    read -rp "  Telegram Chat ID: " TG_CHAT_ID

    cat > "$SCRIPT_DIR/.env" << EOF
# Автосгенерировано install.sh
WALLET=$WALLET
WORKER=$WORKER
GPU_TYPE=$GPU_TYPE

# AI Switcher
CHECK_INTERVAL=1800
SWITCH_THRESHOLD=0.05

# Электричество (настройте под ваши тарифы)
POWER_CPU_WATTS=65
POWER_GPU_WATTS=150
ELECTRICITY_KWH_PRICE=0.10

# Telegram (оставьте пустым если не нужно)
TELEGRAM_TOKEN=$TG_TOKEN
TELEGRAM_CHAT_ID=$TG_CHAT_ID
EOF
    log_ok "Конфигурация сохранена в .env"
}

# -----------------------------------------------------------
# 6. Запуск контейнеров
# -----------------------------------------------------------
start_mining() {
    cd "$SCRIPT_DIR"

    COMPOSE_FILES="-f docker-compose.yml"

    if [[ "$GPU_TYPE" == "nvidia" ]]; then
        COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.nvidia.yml"
        log_info "Режим: CPU + NVIDIA GPU"
    elif [[ "$GPU_TYPE" == "amd" ]]; then
        COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.amd.yml"
        log_info "Режим: CPU + AMD GPU"
    else
        log_info "Режим: только CPU"
    fi

    log_info "Собираю образы (первый раз ~2-3 минуты)..."
    docker compose $COMPOSE_FILES build --quiet

    log_info "Запускаю контейнеры..."
    docker compose $COMPOSE_FILES up -d

    echo ""
    echo -e "  ${GREEN}${BOLD}══════════════════════════════════════${NC}"
    echo -e "  ${GREEN}${BOLD}  Майнинг запущен!${NC}"
    echo -e "  ${GREEN}${BOLD}══════════════════════════════════════${NC}"
    echo ""
    HOST_IP=$(hostname -I 2>/dev/null | awk '{print $1}')

    echo -e "  Логи AI-switcher:  ${BOLD}docker logs -f mining-ai-switcher${NC}"
    echo -e "  Логи CPU майнера:  ${BOLD}docker logs -f mining-cpu${NC}"
    if [[ "$GPU_TYPE" == "nvidia" ]]; then
        echo -e "  Логи GPU майнера:  ${BOLD}docker logs -f mining-nvidia${NC}"
    elif [[ "$GPU_TYPE" == "amd" ]]; then
        echo -e "  Логи GPU майнера:  ${BOLD}docker logs -f mining-amd${NC}"
    fi
    echo ""
    echo -e "  Остановить всё:    ${BOLD}docker compose down${NC}"
    echo -e "  Быстрый статус:    ${BOLD}bash monitor.sh${NC}"
    echo -e "  Обновить:          ${BOLD}sudo bash update.sh${NC}"
    echo ""
    echo -e "  ${CYAN}${BOLD}Веб-Dashboard:${NC}  ${CYAN}http://${HOST_IP:-localhost}:8080${NC}"
    echo -e "  ${CYAN}Pool Monitor:${NC}   ${CYAN}https://moneroocean.stream/#/dashboard?addr=$WALLET${NC}"
    echo ""
}

# -----------------------------------------------------------
# Main
# -----------------------------------------------------------
banner
check_root
install_docker
detect_gpu
get_wallet
create_env
start_mining
