#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

stack_compose() {
  docker compose --env-file infra/.env.redis \
    -f infra/compose.yaml -f infra/compose.app.yaml "$@"
}

case "${1:-}" in
  up)
    for file in .env data/models/bge/model.onnx data/models/bge/tokenizer.json; do
      if [ ! -s "$file" ]; then
        echo "缺少 $file，请先按 README 准备模型和配置。" >&2
        exit 1
      fi
    done
    docker build -t repoagent:1.0 .
    sh infra/db.sh up-redis
    stack_compose up -d --wait
    ;;
  ps) stack_compose ps ;;
  down) stack_compose down ;;
  *) echo "sh infra/stack.sh up | ps | down" >&2; exit 2 ;;
esac
