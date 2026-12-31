# RepoAgent

RepoAgent 是面向 Python 仓库的代码检索与问答服务。它使用 AST 切分代码，结合 BM25 和 BGE 检索，通过 FastAPI 和独立 Worker 提供同步问答、后台任务与 SSE 事件流。

## Docker Compose 启动四个服务

在仓库根目录操作。需要 Docker Compose v2，首次使用时将 `.env.example` 复制为 `.env` 并填写模型配置。把 BGE 模型和分词器放到 `data/models/bge/model.onnx`、`data/models/bge/tokenizer.json`。若已有宿主机 Worker 消费同一队列，请先等任务完成并停止它。

```bash
sh infra/stack.sh up
sh infra/stack.sh ps
curl -fsS http://127.0.0.1:8001/health
```

脚本构建 `repoagent:1.0`，初始化数据库表，复用 PostgreSQL 和 Redis 数据卷，再启动 API 和 Worker。API 在 [8001 端口提供文档](http://127.0.0.1:8001/docs)。它不消费后台任务，Worker 使用两个线程处理队列。两者使用同一个非 root 镜像，BGE 目录以只读方式挂载。API 和 Worker 的文件日志分别保存在独立的 Docker 卷。

注册后可从宿主机运行以下命令，实际问答会调用配置的模型。

```bash
REPOAGENT_API_URL=http://127.0.0.1:8001 uv run python -m evals.watch --login
```

使用 `sh infra/stack.sh down` 停止整套服务并保留数据卷。再次运行 `sh infra/stack.sh up` 即可恢复。下文的 8000 端口用于直接在宿主机上启动 API。

## 本地运行

在仓库根目录使用 Python 3.12 和 uv 运行关键词检索示例。

```bash
uv sync --locked
uv run python -m repoagent.retrieval.inverted_index
```

混合检索还需要将 bge-small-zh-v1.5 的 ONNX 模型和配套分词器放在 data/models/bge/ 下，分别命名为 model.onnx 和 tokenizer.json。模型文件未提交。

```bash
uv run python -m repoagent.retrieval.hybrid
```

示例检索本项目 src/repoagent/repository 下的 Python 代码，不需要克隆其他仓库。

## 启动带用户限流和 Redis 队列的问答 API

在项目根目录执行 `uv sync --locked`。首次使用时将 `.env.example` 复制为 `.env`，填写模型配置并将 `REPOAGENT_DB` 设为 `1`。已有 `.env` 可以沿用。启动 Docker 后运行以下命令。

```bash
sh infra/db.sh up-redis
uv run uvicorn repoagent.api.main:app --port 8000
```

脚本在本机启动 PostgreSQL 和 Redis 7，生成仅供本地使用的密码及 JWT 密钥。Redis 绑定 `127.0.0.1:56379`，使用独立持久卷和 AOF。可用 `REPOAGENT_REDIS_URL` 指定另一台独立的 Redis 7 实例。各 API 实例必须共用相同的 Redis、PostgreSQL 和 JWT 密钥。未配置 Redis 时保留原进程内队列，关闭数据库时仅供本机离线练习。

在 [API 文档](http://127.0.0.1:8000/docs) 用 `POST /auth/register` 注册，再在另一个终端运行 `uv run python -m evals.watch --login`。真实问答会调用所配置的模型。

- 同一登录用户的 `POST /agent/run` 和 `POST /agent/tasks` 共享 3 次额度，从第一次请求开始计 5 秒。超限返回 429，按 `Retry-After` 指示的秒数重试。查询和订阅不占额度。Redis 在运行中不可用时，新问答返回 503。
- 后台任务通过 Redis Streams 消费者组分发，所有实例共用 10 个未完成名额。每个 API 进程默认有 2 个消费线程。设置 `REPOAGENT_QUEUE_WORKERS=0` 的实例仅提交和查询后台任务，至少保留一个有消费线程的实例处理队列。同步问答不经过队列。
- PostgreSQL 保存问题、归属、执行状态和最终结果。队列只传任务 ID、追踪 ID 和流式开关。Redis 还保存 SSE 事件，包括开启预览时的回答片段，终态后保留 1 小时。使用 `Last-Event-ID` 续传，到期后可通过任务状态接口查询结果。
- 已接收但未领取的消息可在重启后继续消费。未确认消息空闲约 30 秒后可以接管。消费者用 PostgreSQL 会话锁排除仍在执行的任务。若原执行者已退出，已开始的任务标记为失败，避免自动重复计费。已完成的任务仅补确认。当前不会自动重试已执行的任务。
- 用 `Ctrl+C` 停止 API，执行 `sh infra/db.sh down` 停止容器并保留数据卷。再次执行 `sh infra/db.sh up-redis` 启动。

### 将后台任务交给独立 Worker

启动数据库和 Redis 后，在两个终端分别运行下面的命令。如果已用上面的单进程方式启动 API，请先停止旧实例，腾出 8000 端口。

```bash
# 终端 1，API 只负责提交和查询后台任务
REPOAGENT_QUEUE_WORKERS=0 uv run uvicorn repoagent.api.main:app --port 8000

# 终端 2，独立 Worker 消费 Redis 队列
REPOAGENT_QUEUE_WORKERS=2 uv run python -m repoagent.worker
```

这里的 2 表示一个 Worker 进程里的两个消费线程。只有 `POST /agent/tasks` 使用后台队列，`POST /agent/run` 仍由 API 同步执行。API 停止期间，Worker 可以继续处理已提交的任务。按 `Ctrl+C` 或发送 `SIGTERM` 后，Worker 会等待已领取的任务结束，再关闭连接。默认日志目录为 `logs/worker/`。

### 本地验证

以下测试模拟模型回答。后两条命令需要本地 PostgreSQL，使用临时数据库 schema 和独立的临时 Redis 容器。

```bash
.venv/bin/python -m unittest discover -s evals -p 'test_*.py'
sh evals/check_redis.sh
sh evals/check_redis.sh worker
```
