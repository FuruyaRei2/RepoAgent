# RepoAgent

面向 Python 仓库的代码检索项目，目前已支持 AST 代码切分、代码块去重、BM25 倒排索引、BGE 向量检索与 RRF 排名融合。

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
- 已接收但未领取的消息可在重启后继续消费。未确认消息空闲约 30 秒后可以接管。消费者用 PostgreSQL 会话锁排除仍在执行的任务。若原执行者已退出，已开始的任务标记为失败，避免自动重复计费。已完成的任务仅补确认。当前没有独立 Worker 进程或自动重试。
- 用 `Ctrl+C` 停止 API，执行 `sh infra/db.sh down` 停止容器并保留数据卷。再次执行 `sh infra/db.sh up-redis` 启动。

### 本地验证

以下测试模拟模型回答。第二条命令需要本地 PostgreSQL，使用临时数据库 schema 和独立的临时 Redis 容器。

```bash
.venv/bin/python -m unittest discover -s evals -p 'test_*.py'
sh evals/check_redis.sh
```
