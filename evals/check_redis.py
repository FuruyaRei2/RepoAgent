"""用独立空 Redis 和临时 PostgreSQL schema 验证限流与排队恢复。模型使用模拟响应。"""

import asyncio
import os
from contextlib import contextmanager
from secrets import token_hex
from unittest.mock import patch
from uuid import uuid4

from httpx2 import ASGITransport, AsyncClient
from openai.types.chat import ChatCompletionMessage
from pydantic import SecretStr
from redis import Redis, RedisError
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from repoagent.api import history, main, redis_queue
from repoagent.db import ROOT, AgentTask, make_sessions

STREAM, GROUP = redis_queue.STREAM, redis_queue.GROUP


@contextmanager
def isolated_db():
    name = "test_redis_" + uuid4().hex
    engine = make_sessions().kw["bind"]
    with engine.begin() as conn:
        conn.execute(CreateSchema(name))
        conn.exec_driver_sql(f'SET LOCAL search_path TO "{name}"')
        for file in ("schema.sql", "auth.sql"):
            sql = (ROOT / "infra" / file).read_text(encoding="utf-8")
            conn.exec_driver_sql(
                sql.strip().removeprefix("BEGIN;").removesuffix("COMMIT;")
            )
    try:
        sessions = sessionmaker(
            bind=engine.execution_options(schema_translate_map={None: name})
        )
        with patch.object(history, "make_sessions", return_value=sessions):
            yield sessions
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(name, cascade=True))
        engine.dispose()


async def login(client, username):
    body = {"username": username, "password": token_hex(16)}
    assert (await client.post("/auth/register", json=body)).status_code == 201
    response = await client.post("/auth/login", json=body)
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def answer(messages, _tools):
    if messages[1]["content"] == "模拟失败":
        raise RuntimeError("private details")
    return ChatCompletionMessage(role="assistant", content="scan_repository")


def preview(messages, tools, emit):
    response = answer(messages, tools)
    emit(response.content)
    return response


async def exercise(client, sessions, llm, redis):
    body = {"question": "哪个函数扫描文件？"}
    # 第一阶段仅接收任务，主动关闭 API，再用新的消费者读取同一批队列记录。
    async with main.lifespan(main.app):
        for endpoint in ("/agent/run", "/agent/tasks"):
            assert (await client.post(endpoint, json=body)).status_code == 401
        alice, bob = await login(client, "alice"), await login(client, "bob")

        first = await client.post(
            "/agent/tasks", headers=alice, json={**body, "stream_answer": True}
        )
        assert first.status_code == 202
        task = first.json()
        replies = await asyncio.gather(
            *(
                client.post("/agent/" + path, headers=alice, json=body)
                for path in ["run", "tasks"] * 4 + ["run"]
            )
        )
        blocked = [r for r in replies if r.status_code == 429]
        assert len(blocked) == 7 and all(
            1 <= int(r.headers["Retry-After"]) <= 5 for r in blocked
        )
        assert all(r.status_code in (200, 202, 429) for r in replies)
        queued = [task] + [r.json() for r in replies if r.status_code == 202]
        fail = await client.post(
            "/agent/tasks", headers=bob, json={"question": "模拟失败"}
        )
        assert fail.status_code == 202
        failed = fail.json()
        # 在实际 XADD 前后检查数据库，拒绝的请求不留排队记录。
        with patch.object(redis_queue, "CAPACITY", redis.xlen(STREAM)):
            full = await client.post("/agent/tasks", headers=bob, json=body)
            assert full.status_code == 503 and full.headers["Retry-After"] == "5"
        with patch.object(
            main.app.state.tasks, "enqueue", side_effect=RedisError("private endpoint")
        ):
            down = await client.post("/agent/tasks", headers=bob, json=body)
            assert down.status_code == 503 and "private endpoint" not in down.text
        with sessions() as session:
            assert session.scalar(select(func.count()).select_from(AgentTask)) == 4
        assert (await client.get(task["status_url"], headers=alice)).json()[
            "status"
        ] == "queued"
        llm.stream_message.assert_not_called()
        print("通过：匿名请求拦截，Alice 跨接口共放行 3 次、拦截 7 次，Bob 独立排队")

    # 模拟旧消费者领取任务后、写入执行状态前中断。调整空闲时间，避免真正等待租约过期。
    batch = redis.xreadgroup(GROUP, "interrupted", {STREAM: ">"}, count=1)
    entry_id, fields = batch[0][1][0]
    assert fields["task_id"] == task["task_id"]
    assert fields["trace_id"] == first.headers["X-Trace-ID"]
    assert "question" not in fields
    claimed = redis.xclaim(STREAM, GROUP, "interrupted", 0, [entry_id], idle=60_000)
    assert claimed[0][0] == entry_id
    assert redis.xpending(STREAM, GROUP)["pending"] == 1

    main.settings.repoagent_queue_workers = 2
    async with main.lifespan(main.app):
        for key in ("events_url", "status_url"):
            assert (await client.get(task[key], headers=bob)).status_code == 404
        for item in queued:
            stream = await client.get(item["events_url"], headers=alice)
            assert stream.status_code == 200 and "event: succeeded" in stream.text
            result = (await client.get(item["status_url"], headers=alice)).json()
            assert (
                result["status"] == "succeeded"
                and result["result"]["answer"] == "scan_repository"
            )
            if item == task:
                assert "event: answer_delta" in stream.text
                ids = [
                    int(s[4:]) for s in stream.text.splitlines() if s.startswith("id: ")
                ]
                assert ids == list(range(1, len(ids) + 1))
                headers = {**alice, "Last-Event-ID": str(ids[-2])}
                resumed = await client.get(task["events_url"], headers=headers)
                assert resumed.text.startswith(f"id: {ids[-1]}\nevent: succeeded\n")
                headers["Last-Event-ID"] = str(ids[-1])
                assert (
                    await client.get(task["events_url"], headers=headers)
                ).status_code == 204
        stream = await client.get(failed["events_url"], headers=bob)
        status = await client.get(failed["status_url"], headers=bob)
        assert "event: failed" in stream.text and status.json()["status"] == "failed"
        assert "private details" not in stream.text + status.text
        assert (
            llm.chat_with_tools.call_count == 3 and llm.stream_message.call_count == 1
        )
    assert redis.xpending(STREAM, GROUP)["pending"] == 0
    assert redis.xlen(STREAM) == 0
    assert (
        0 < redis.ttl(redis_queue.events_key(task["task_id"])) <= redis_queue.EVENT_TTL
    )
    print(
        "通过：重启后接管未确认任务、消费新消息、用户隔离、流式回答、SSE 续传、失败脱敏"
    )


async def interrupted(client, redis, llm):
    """模拟被另一个消费者接管的慢任务，以及原执行者突然退出的情况。"""
    main.settings.repoagent_queue_workers = 0
    async with main.lifespan(main.app):
        headers = await login(client, "carol")
        response = await client.post(
            "/agent/tasks", headers=headers, json={"question": "中断用例"}
        )
        item = response.json()
        tid = item["task_id"]
        old = redis.xreadgroup(GROUP, "slow", {STREAM: ">"}, count=1)
        mid, fields = old[0][1][0]
        store = main.app.state.history
        consumer = main.app.state.tasks
        before = llm.chat_with_tools.call_count
        with store.queue_job(tid, reclaimed=False):
            store.change(tid, "queued", "running")
            redis.xclaim(STREAM, GROUP, "recovery", 0, [mid])
            consumer.handle(mid, fields, reclaimed=True)
            assert redis.xlen(STREAM) == 1 and store.get(tid)["status"] == "running"
        consumer.handle(mid, fields, reclaimed=True)
        assert "中断" in store.get(tid)["error"]
        assert redis.xlen(STREAM) == 0
        assert llm.chat_with_tools.call_count == before
        print("通过：满队列与入队异常回滚，活跃任务不重复执行，失联任务标记失败")


async def verify():
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        raise SystemExit("请将 TEST_REDIS_URL 指向独立的临时 Redis。")
    with (
        Redis.from_url(
            url, socket_connect_timeout=2, socket_timeout=2, decode_responses=True
        ) as redis,
        isolated_db() as sessions,
        patch.dict(os.environ, {"JWT_SECRET": token_hex(32)}),
        patch.object(main.settings, "repoagent_db", True),
        patch.object(main.settings, "repoagent_redis_url", SecretStr(url)),
        patch.object(main.settings, "repoagent_queue_workers", 0),
        patch.object(main, "build_tools"),
        patch.object(main, "LLMClient") as factory,
    ):
        if redis.dbsize():
            raise SystemExit("测试要求 Redis 数据库为空，已停止，未清除任何数据。")
        llm = factory.return_value
        llm.get_usage.return_value = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        llm.chat_with_tools.side_effect = answer
        llm.stream_message.side_effect = preview
        async with AsyncClient(
            transport=ASGITransport(app=main.app), base_url="http://test"
        ) as client:
            await asyncio.wait_for(exercise(client, sessions, llm, redis), timeout=25)
            await asyncio.wait_for(interrupted(client, redis, llm), timeout=10)


if __name__ == "__main__":
    asyncio.run(verify())
