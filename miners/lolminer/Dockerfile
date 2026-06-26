FROM ubuntu:22.04

# Версия lolMiner — поддерживает AMD и NVIDIA, 30+ алгоритмов
ARG LOLMINER_VERSION=1.98a

RUN apt-get update && apt-get install -y --no-install-recommends \
    wget \
    ca-certificates \
    libcurl4 \
    ocl-icd-libopencl1 \
    && rm -rf /var/lib/apt/lists/*

# Скачиваем бинарник lolMiner
RUN wget -q "https://github.com/Lolliedieb/lolMiner-releases/releases/download/${LOLMINER_VERSION}/lolMiner_v${LOLMINER_VERSION}_Lin64.tar.gz" \
    && tar xf "lolMiner_v${LOLMINER_VERSION}_Lin64.tar.gz" \
    && EXTRACTED=$(ls -d */ | grep -v '^$' | head -1) \
    && mv "${EXTRACTED}lolMiner" /usr/local/bin/lolminer 2>/dev/null || \
       find . -name 'lolMiner' -type f -exec mv {} /usr/local/bin/lolminer \; \
    && chmod +x /usr/local/bin/lolminer \
    && rm -rf lolMiner_v*

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# lolMiner API порт
EXPOSE 16000

ENTRYPOINT ["/entrypoint.sh"]
