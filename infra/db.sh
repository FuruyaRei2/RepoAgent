#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "${1:-}" in
  up)
    if [ ! -e .env.postgres ]; then
      (umask 077; set -C; key=$(openssl rand -hex 24); printf 'POSTGRES_PASSWORD=%s\n' "$key" > .env.postgres)
    fi
    if [ ! -e .env.jwt ]; then
      (umask 077; set -C; key=$(openssl rand -hex 32); printf 'JWT_SECRET=%s\n' "$key" > .env.jwt)
    fi
    docker compose up -d --wait db
    docker compose exec -T db psql -U repoagent -d repoagent -v ON_ERROR_STOP=1 < schema.sql
    docker compose exec -T db psql -U repoagent -d repoagent -v ON_ERROR_STOP=1 < auth.sql
    ;;
  demo)
    docker compose exec -T db psql -U repoagent -d repoagent -v ON_ERROR_STOP=1 < demo.sql
    ;;
  list)
    docker compose exec -T db psql -U repoagent -d repoagent -c "SELECT task_id, status, result->>'answer' AS answer FROM agent_tasks ORDER BY created_at DESC LIMIT 5;"
    ;;
  down)
    docker compose down
    ;;
  *) echo "sh db.sh up | demo | list | down"; exit 1 ;;
esac
