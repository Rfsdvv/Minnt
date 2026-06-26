#!/bin/bash
# lolMiner GPU Miner entrypoint
# Поддерживает: NVIDIA и AMD
# Алгоритм выбирается AI-switcher или задаётся ALGO переменной

set -e

WALLET="${WALLET:-}"
WORKER="${WORKER:-worker1}"
GPU_TYPE="${GPU_TYPE:-nvidia}"

# Алгоритм и пул — AI switcher пишет в /config/gpu_config.env и перезапускает
ALGO="${ALGO:-AUTOLYKOS2}"
POOL="${POOL:-auto.moneroocean.stream:20128}"
COIN="${COIN:-ERG}"

# Читаем конфиг от AI switcher если есть
if [[ -f /config/gpu_config.env ]]; then
    source /config/gpu_config.env
fi

if [[ -z "$WALLET" ]]; then
    echo "[LOLMINER] ОШИБКА: переменная WALLET не задана"
    exit 1
fi

# Выбор устройств по типу GPU
case "$GPU_TYPE" in
    nvidia) DEVICES="NVIDIA" ;;
    amd)    DEVICES="AMD"    ;;
    *)      DEVICES="ALL"    ;;
esac

echo "========================================"
echo "  lolMiner GPU Miner"
echo "  GPU тип:    $GPU_TYPE ($DEVICES)"
echo "  Алгоритм:   $ALGO"
echo "  Монета:     $COIN"
echo "  Пул:        $POOL"
echo "  Воркер:     $WORKER"
echo "========================================"

exec lolminer \
    --algo "$ALGO" \
    --pool "$POOL" \
    --user "${WALLET}.${WORKER}" \
    --pass "x" \
    --devices "$DEVICES" \
    --apiport 16000 \
    --longstats 60 \
    --watchdog exit
