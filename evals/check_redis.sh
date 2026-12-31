#!/bin/sh
# 使用单独的容器和 PostgreSQL 临时 schema。无需启动 API 或调用付费模型。
set -eu
cd "$(dirname "$0")/.."
cid=$(docker run -d --rm -p 127.0.0.1::6379 redis:7-alpine)
trap 'docker stop -t 1 "$cid" >/dev/null' EXIT
export TEST_REDIS_URL="redis://$(docker port "$cid" 6379/tcp)/0"
export REPOAGENT_LOG_DIR="$PWD/logs/check_redis"
.venv/bin/python -B -m evals.check_redis
