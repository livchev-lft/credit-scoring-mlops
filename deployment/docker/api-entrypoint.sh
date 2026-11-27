#!/bin/sh
# Prometheus multiprocess-режим: каталог метрик воркеров должен быть пустым на старте
set -eu
rm -rf "${PROMETHEUS_MULTIPROC_DIR:?}" && mkdir -p "${PROMETHEUS_MULTIPROC_DIR}"
exec uvicorn api.app:app \
    --host 0.0.0.0 --port "${PORT:-8000}" \
    --workers "${WEB_CONCURRENCY:-2}" \
    --no-access-log --proxy-headers --forwarded-allow-ips='*' \
    --timeout-graceful-shutdown 20
