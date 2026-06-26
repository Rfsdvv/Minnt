FROM ubuntu:22.04

# XMRig версия — обновляйте по необходимости
ARG XMRIG_VERSION=6.22.2

RUN apt-get update && apt-get install -y --no-install-recommends \
    wget \
    ca-certificates \
    libhwloc15 \
    && rm -rf /var/lib/apt/lists/*

# Скачиваем статичный бинарник XMRig (без зависимостей)
RUN wget -q "https://github.com/xmrig/xmrig/releases/download/v${XMRIG_VERSION}/xmrig-${XMRIG_VERSION}-linux-static-x64.tar.gz" \
    && tar xf "xmrig-${XMRIG_VERSION}-linux-static-x64.tar.gz" \
    && mv "xmrig-${XMRIG_VERSION}/xmrig" /usr/local/bin/xmrig \
    && chmod +x /usr/local/bin/xmrig \
    && rm -rf "xmrig-${XMRIG_VERSION}"*

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# XMRig API порт (для мониторинга хешрейта)
EXPOSE 13337

ENTRYPOINT ["/entrypoint.sh"]
