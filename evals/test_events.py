import asyncio
import json
import unittest
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient
from openai.types.chat import ChatCompletionMessage
from repoagent.api import main


class EventsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None))
        self.enterContext(patch.object(main, "build_tools"))
        self.llm = self.enterContext(patch.object(main, "LLMClient")).return_value
        self.llm.get_usage.return_value = dict(prompt_tokens=0, completion_tokens=0)
        self.client = self.enterContext(TestClient(main.app))

    def submit(self):
        return self.client.post("/agent/tasks", json={"question": "入口在哪？"}).json()

    def test_tool_and_resume(self):
        self.llm.chat_with_tools.side_effect = [
            ChatCompletionMessage(role="assistant", tool_calls=[{
                "id": "a", "type": "function",
                "function": {"name": "list_files", "arguments": "{}"},
            }]),
            ChatCompletionMessage(role="assistant", content="完成"),
        ]
        main.app.state.registry.execute.return_value = ["private_file.py"]
        url = self.submit()["events_url"]
        response = self.client.get(url)
        self.assertIn("text/event-stream", response.headers["content-type"])
        events = [json.loads(s[5:]) for s in response.text.splitlines() if s.startswith("data:")]
        self.assertEqual([e["kind"] for e in events], [
            "queued", "running", "ready", "model", "tool_request",
            "tool_result", "model", "succeeded",
        ])
        self.assertNotIn("private_file.py", response.text)
        resumed = self.client.get(url, headers={"Last-Event-ID": "6"})
        self.assertTrue(resumed.text.startswith("id: 7\n"))
        self.assertEqual(self.client.get(url, headers={"Last-Event-ID": "8"}).status_code, 204)

    def test_live_before_finish(self):
        release = Event()
        def slow(*args):
            if not release.wait(5):
                raise TimeoutError
            return ChatCompletionMessage(role="assistant", content="完成")
        self.llm.chat_with_tools.side_effect = slow
        tid = self.submit()["task_id"]
        source = main.app.state.tasks.stream_source(tid)

        async def observe():
            gen = main.stream(tid, source, 0)
            try:
                async for frame in gen:
                    if "event: model" in frame:
                        self.assertFalse(source[0].done())
                        return
                self.fail("模型调用事件缺失")
            finally:
                await gen.aclose()

        try:
            asyncio.run(asyncio.wait_for(observe(), timeout=2))
        finally:
            release.set()
        source[0].result(timeout=3)

    def test_failure(self):
        self.llm.chat_with_tools.side_effect = RuntimeError("private details")
        response = self.client.get(self.submit()["events_url"])
        self.assertIn("event: failed", response.text)
        self.assertNotIn("private details", response.text)

    def test_unknown(self):
        self.assertEqual(self.client.get("/agent/tasks/missing/events").status_code, 404)


if __name__ == "__main__":
    unittest.main()
