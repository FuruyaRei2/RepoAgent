"""本地日志测试。python -m evals.test_logging --demo 可模拟一次问答。"""

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from fastapi.testclient import TestClient
from openai.types.chat import ChatCompletionMessage

from repoagent.api import main
from repoagent.core import logger


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def example(folder):
    with (
        patch.dict(os.environ, {"REPOAGENT_LOG_DIR": str(folder)}),
        patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None),
        patch.object(main, "build_tools") as build,
        patch.object(main, "LLMClient") as factory,
        TestClient(main.app) as client,
    ):
        build.return_value.execute.return_value = ["private_source.py"]
        llm = factory.return_value
        llm.get_usage.return_value = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        llm.chat_with_tools.side_effect = [
            ChatCompletionMessage(
                role="assistant",
                tool_calls=[
                    {
                        "id": "a",
                        "type": "function",
                        "function": {"name": "list_files", "arguments": "{}"},
                    }
                ],
            ),
            ChatCompletionMessage(role="assistant", content="PRIVATE_ANSWER"),
        ]
        response = client.post(
            "/agent/tasks?token=PRIVATE_QUERY",
            headers={"Authorization": "Bearer PRIVATE_TOKEN"},
            json={"question": "PRIVATE_QUESTION"},
        )
        task = response.json()
        client.app.state.tasks.get(task["task_id"]).result(timeout=5)
        assert client.get(task["status_url"]).json()["status"] == "succeeded"
        assert "event: succeeded" in client.get(task["events_url"]).text
        return response.headers["X-Trace-ID"], task["task_id"]


class LoggingTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"REPOAGENT_LOG_DIR": str(self.path)}))

    def test_trace_and_privacy(self):
        trace, task = example(self.path)
        rows = read(self.path / "app.log")
        related = [r for r in rows if r["trace_id"] == trace]
        names = [r["event"] for r in related]
        for name in [
            "http.start",
            "http.end",
            "task.queued",
            "model.end",
            "tool.request",
            "tool.end",
            "task.succeeded",
        ]:
            self.assertIn(name, names)
        self.assertEqual(names.count("model.start"), 2)
        self.assertEqual({r["task_id"] for r in related if r["task_id"]}, {task})
        self.assertEqual(len({r["trace_id"] for r in rows if r["task_id"] == task}), 3)
        for file in self.path.glob("*.log"):
            self.assertNotIn("private_", file.read_text().lower())
        self.assertTrue(
            all(r["task_id"] == task for r in read(self.path / "agent.log"))
        )
        self.assertEqual(read(self.path / "error.log"), [])

    def test_concurrent_failures(self):
        barrier = Barrier(2, timeout=5)

        def fail(*args):
            barrier.wait()
            raise RuntimeError("sensitive message")

        with (
            patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None),
            patch.object(main, "build_tools"),
            patch.object(main, "execute", side_effect=fail),
            TestClient(main.app) as client,
        ):
            requests = [
                client.post("/agent/tasks", json={"question": "test"}) for _ in range(2)
            ]
            for r in requests:
                client.app.state.tasks.get(r.json()["task_id"]).exception(timeout=8)
        errors = read(self.path / "error.log")
        self.assertEqual(len(errors), 2)
        self.assertEqual(
            {r["task_id"]: r["trace_id"] for r in errors},
            {r.json()["task_id"]: r.headers["X-Trace-ID"] for r in requests},
        )
        self.assertNotIn("sensitive message", str(errors))

    def test_unhandled_exception_keeps_trace(self):
        with (
            patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None),
            patch.object(main, "build_tools"),
            patch.object(main, "execute", side_effect=RuntimeError("private error")),
            TestClient(main.app, raise_server_exceptions=False) as client,
        ):
            response = client.post("/agent/run", json={"question": "test"})
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("private error", response.text)
        errors = read(self.path / "error.log")
        self.assertEqual(
            [r["event"] for r in errors], ["task.failed", "http.exception", "http.end"]
        )
        self.assertEqual(
            {r["trace_id"] for r in errors}, {response.headers["X-Trace-ID"]}
        )
        self.assertNotIn("private error", str(errors))

    def test_rotation(self):
        with logger.file_logging(self.path, max_bytes=300, backups=2):
            for i in range(12):
                logger.record("model.start", step=i)
        self.assertEqual(
            {p.name for p in self.path.glob("app.log*")},
            {"app.log", "app.log.1", "app.log.2"},
        )
        self.assertEqual(read(self.path / "app.log")[-1]["step"], 11)


if __name__ == "__main__":
    if "--demo" in sys.argv:
        folder = logger.ROOT_DIR / "logs" / "demo"
        trace, task = example(folder)
        print("trace_id", trace, "task_id", task)
        for row in read(folder / "app.log"):
            if row["trace_id"] == trace:
                print(row["level"], row["event"], row.get("tool", ""))
        print(folder / "app.log")
    else:
        unittest.main()
