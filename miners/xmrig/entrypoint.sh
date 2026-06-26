#!/bin/bash
# XMRig CPU Miner entrypoint
# Пул: MoneroOcean — автопереключение между 20+ алгоритмами, выплата в XMR

set -e

WALLET="${WALLET:-}"
WORKER="${WORKER:-worker1}"
THREADS="${THREADS:-0}"   # 0 = автовыбор (все ядра)
POOL="${POOL:-gulf.moneroocean.stream:10128}"

# Hugepages: ускоряет RandomX на ~30%
# Включается через privileged: true в docker-compose
if [[ -f /proc/sys/vm/nr_hugepages ]]; then
    NR=$(nproc)
    echo $((NR * 3)) > /proc/sys/vm/nr_hugepages 2>/dev/null || true
fi

if [[ -z "$WALLET" ]]; then
    echo "[XMRIG] ОШИБКА: переменная WALLET не задана"
    exit 1
fi

echo "========================================"
echo "  XMRig CPU Miner"
echo "  Пул:     $POOL"
echo "  Воркер:  $WORKER"
echo "  Потоки:  $([ "$THREADS" = "0" ] && echo "авто ($(nproc) ядер)" || echo "$THREADS")"
echo "========================================"

exec xmrig \
    --url "$POOL" \
    --user "${WALLET}+${WORKER}" \
    --pass "x" \
    --coin XMR \
    --threads "$THREADS" \
    --print-time 60 \
    --donate-level 1 \
    --http-host 0.0.0.0 \
    --http-port 13337 \
    --no-color
