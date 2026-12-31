"""在临时数据库中关闭 API，交给独立 Worker 执行，再重建 API 查结果。"""

import asyncio
import os
import re
import subprocess
import sys
from secrets import token_hex
from time import monotonic, sleep
from unittest.mock import patch

from httpx2 import ASGITransport, AsyncClient
from openai.types.chat import ChatCompletionMessage
from pydantic import SecretStr
from redis import Redis
from sqlalchemy.orm import sessionmaker

from evals.check_redis import GROUP, STREAM, isolated_db, login
from repoagent.api import history, main
from repoagent.db import make_sessions


async def consume(schema):
    from repoagent import worker

    if not re.fullmatch(r"test_redis_[0-9a-f]{32}", schema):
        raise ValueError("只允许使用临时测试 schema")
    engine = make_sessions().kw["bind"]
    sessions = sessionmaker(
        bind=engine.execution_options(schema_translate_map={None: schema})
    )
    with (
        patch.object(history, "make_sessions", return_value=sessions),
        patch.object(main.settings, "repoagent_queue_workers", 2),
        patch.object(main, "LLMClient") as factory,
    ):
        llm = factory.return_value
        llm.get_usage.return_value = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        llm.chat_with_tools.return_value = ChatCompletionMessage(
            role="assistant", content=f"worker-{os.getpid()}"
        )
        await worker.main()
        llm.chat_with_tools.assert_called_once()


def run_child(redis, schema):
    with subprocess.Popen(
        [sys.executable, "-B", "-m", "evals.check_worker", "--consume", schema]
    ) as proc:
        try:
            deadline = monotonic() + 20
            while redis.xlen(STREAM):
                if proc.poll() is not None:
                    raise RuntimeError(f"Worker 提前退出，退出码 {proc.returncode}")
                if monotonic() > deadline:
                    raise TimeoutError("Worker 未在 20 秒内完成并确认任务")
                sleep(0.05)
            proc.terminate()  # SIGTERM，等待 Worker 退出并清理消费者
            code = proc.wait(timeout=8)
            assert code == 0, f"Worker 退出码 {code}"
            assert redis.xpending(STREAM, GROUP)["pending"] == 0
            return proc.pid
        finally:
            if proc.poll() is None:
                proc.kill()


async def verify(url):
    with (
        Redis.from_url(
            url, socket_connect_timeout=2, socket_timeout=2, decode_responses=True
        ) as redis,
        isolated_db() as sessions,
        patch.object(main.settings, "repoagent_queue_workers", 0),
        patch.object(main, "LLMClient", side_effect=AssertionError("API 不应执行任务")),
    ):
        if redis.dbsize():
            raise SystemExit("请使用独立的空 Redis，未清除任何数据。")
        schema = sessions.kw["bind"].get_execution_options()["schema_translate_map"][
            None
        ]
        async with AsyncClient(
            transport=ASGITransport(app=main.app), base_url="http://test"
        ) as client:
            async with main.lifespan(main.app):
                headers = await login(client, "alice")
                response = await client.post(
                    "/agent/tasks", headers=headers, json={"question": "由谁执行？"}
                )
                assert response.status_code == 202
                status_url = response.json()["status_url"]
            assert redis.xlen(STREAM) == 1
            pid = await asyncio.to_thread(run_child, redis, schema)
            async with main.lifespan(main.app):
                result = (await client.get(status_url, headers=headers)).json()
                assert result["status"] == "succeeded"
                assert result["result"]["answer"] == f"worker-{pid}"
            print(
                f"通过：API 停止后独立 Worker {pid} 完成任务，SIGTERM 正常退出，重启 API 可查结果"
            )


if __name__ == "__main__":
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        raise SystemExit("请将 TEST_REDIS_URL 指向独立的临时 Redis。")
    with (
        patch.dict(os.environ, {"JWT_SECRET": token_hex(32)}),
        patch.multiple(
            main.settings, repoagent_db=True, repoagent_redis_url=SecretStr(url)
        ),
        patch.object(main, "build_tools"),
    ):
        if sys.argv[1:2] == ["--consume"]:
            asyncio.run(consume(sys.argv[2]))
        else:
            asyncio.run(verify(url))
