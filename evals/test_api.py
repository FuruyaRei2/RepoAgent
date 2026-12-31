import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from openai.types.chat import ChatCompletionMessage

from repoagent.api import main


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None))
        self.enterContext(patch.object(main, "build_tools"))
        factory = self.enterContext(patch.object(main, "LLMClient"))
        self.llm = factory.return_value
        self.llm.get_usage.return_value = {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
        }
        self.client = self.enterContext(TestClient(main.app))

    def test_health(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})

    def test_invalid_input(self):
        for body in [{"question": "  "}, {"question": "问", "path": "/tmp"}]:
            response = self.client.post("/agent/run", json=body)
            self.assertEqual(response.status_code, 422)
        self.llm.chat_with_tools.assert_not_called()

    def test_answer(self):
        self.llm.chat_with_tools.return_value = ChatCompletionMessage(
            role="assistant", content="使用 ast.parse"
        )
        response = self.client.post("/agent/run", json={"question": "如何解析？"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["answer"], "使用 ast.parse")
        self.assertEqual(response.json()["steps"], 1)

    def test_invalid_output(self):
        self.llm.chat_with_tools.return_value = ChatCompletionMessage(
            role="assistant", content=""
        )
        self.llm.chat.return_value = ""
        response = self.client.post("/agent/run", json={"question": "如何解析？"})
        self.assertEqual(response.status_code, 502)


if __name__ == "__main__":
    unittest.main()
