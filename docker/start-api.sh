#!/bin/sh
# Starts the API. WEB_CONCURRENCY (read by uvicorn) sets the number of worker processes;
# with more than one, Prometheus metrics are aggregated via PROMETHEUS_MULTIPROC_DIR.
set -eu
if [ -n "${PROMETHEUS_MULTIPROC_DIR:-}" ]; then
    rm -rf "${PROMETHEUS_MULTIPROC_DIR}"
    mkdir -p "${PROMETHEUS_MULTIPROC_DIR}"
fi
exec uvicorn ledgerline.api.app:create_app --factory --host 0.0.0.0 --port 8000 --no-access-log
