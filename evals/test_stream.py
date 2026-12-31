import json
import unittest
from unittest.mock import patch

import httpx2
from openai import OpenAI
from fastapi.testclient import TestClient
from repoagent.api import main
from repoagent.agent.reliable import Preview
from repoagent.llm.client import LLMClient


def response(parts, finish):
    base = dict(id="chatcmpl-1", object="chat.completion.chunk", created=1, model="test")
    chunks = [dict(base, choices=[dict(index=0, delta=item, finish_reason=None)])
              for item in [{"role": "assistant"}, *parts]]
    chunks.append(dict(base, choices=[dict(index=0, delta={}, finish_reason=finish)]))
    chunks.append(dict(base, choices=[], usage=dict(prompt_tokens=8, completion_tokens=2, total_tokens=10)))
    body = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
    return httpx2.Response(200, text=body + "data: [DONE]\n\n",
                           headers={"content-type": "text/event-stream"})


class StreamTest(unittest.TestCase):
    def test_api(self):
        self.enterContext(patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None))
        replies = iter([
            response([
                {"tool_calls": [{"index": 0, "type": "function", "id": "a",
                                 "function": {"name": "list_files", "arguments": "{"}}]},
                {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]},
            ], "tool_calls"),
            response([{"content": "你"}, {"content": "好"}], "stop"),
        ])

        def handle(request):
            self.assertTrue(json.loads(request.content)["stream"])
            return next(replies)

        llm = LLMClient()
        llm.client.close()
        llm.client = OpenAI(api_key="offline", base_url="https://offline.invalid/v1",
                            http_client=httpx2.Client(transport=httpx2.MockTransport(handle)))
        self.addCleanup(llm.client.close)
        with patch.object(main, "build_tools") as build, patch.object(
            main, "LLMClient", return_value=llm
        ), TestClient(main.app) as client:
            build.return_value.schemas.return_value = [
                {"type": "function", "function": {"name": "list_files",
                 "parameters": {"type": "object", "properties": {}}}}]
            build.return_value.execute.return_value = []
            task = client.post("/agent/tasks", json={"question": "你好", "stream_answer": True}).json()
            url = task["events_url"]
            client.app.state.tasks.get(task["task_id"]).result(timeout=5)
            events = [json.loads(s[5:]) for s in client.get(url).text.splitlines()
                      if s.startswith("data:")]
            self.assertEqual([e["text"] for e in events if e["kind"] == "answer_delta"], ["你", "好"])
            self.assertEqual(events[-1]["result"]["answer"], "你好")
            self.assertEqual(events[-1]["result"]["usage"]["total_tokens"], 20)
            build.return_value.execute.assert_called_once_with("list_files", "{}")

    def test_split_tag(self):
        events = []
        p = Preview(lambda kind, **fields: events.append((kind, fields)))
        for text in ["临时", "<", "｜｜DS", "ML｜｜ calls>"]:
            p.push(text)
        p.finish("临时<｜｜DSML｜｜ calls>", [])
        self.assertEqual(events, [("answer_delta", {"text": "临时"}), ("answer_reset", {})])

    def test_math(self):
        events = []
        p = Preview(lambda kind, **fields: events.append(fields["text"]))
        p.push("a ")
        p.push("< b")
        p.finish("a < b", [])
        self.assertEqual("".join(events), "a < b")


if __name__ == "__main__":
    unittest.main()
