#!/bin/sh
# Single-container mode for free-tier hosting (e.g. Render): apply migrations, run the
# outbox relay worker in the background, then serve the API in the foreground.
# docker-compose runs these as separate services; prefer that layout in production.
set -eu
alembic upgrade head
ledgerline-worker &
exec start-api
