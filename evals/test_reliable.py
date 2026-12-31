"""离线测试，不连接模型 API。"""
import unittest
from unittest.mock import Mock

from openai.types.chat import ChatCompletionMessage
from evals.reliable import run
from evals.benchmark_reliable import evaluate
from unittest.mock import patch

BAD = '<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="search_code">'


def request(*names):
    return ChatCompletionMessage(
        role="assistant",
        tool_calls=[
            {"id": str(i), "type": "function",
             "function": {"name": name, "arguments": "{}"}}
            for i, name in enumerate(names)
        ],
    )


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.llm = Mock()
        self.llm.get_usage.return_value = dict(prompt_tokens=0, completion_tokens=0)
        self.registry = Mock()
        self.registry.schemas.return_value = []
        self.registry.execute.return_value = ["loader.py"]
        self.llm.chat.return_value = "根据 loader.py 得出结论。"

    def test_h01_retry(self):
        self.llm.chat_with_tools.return_value = request("list_files")
        self.llm.chat.side_effect = [BAD, "正常结论"]
        answer, trace = run("问题", self.llm, self.registry, max_steps=2)
        self.assertEqual(answer, "正常结论")
        self.assertEqual(trace[-1]["reason"], "invalid_output")
        self.assertEqual(self.llm.chat.call_count, 2)
        self.assertEqual(self.registry.execute.call_count, 1)

    def test_invalid_twice(self):
        self.llm.chat_with_tools.return_value = ChatCompletionMessage(role="assistant", content=BAD)
        self.llm.chat.return_value = " "
        with patch("evals.benchmark_reliable.Meter", return_value=self.llm):
            row = evaluate({"question": "问题", "gold": ["loader.py"]}, 1, self.registry)
        self.assertFalse(row["passed"])
        self.assertEqual(row["error"], "InvalidOutput")
        self.assertEqual(len(row["trace"]), 2)
        self.assertEqual(self.llm.chat.call_count, 1)

    def test_batch_budget(self):
        self.llm.chat_with_tools.return_value = request("list_files", "read_file")
        _, trace = run("问题", self.llm, self.registry, max_tools=1)
        self.assertEqual(self.registry.execute.call_count, 1)
        self.assertEqual(trace[0]["events"][1]["status"], "blocked")
        self.assertEqual(trace[-1]["reason"], "tool_budget")

    def test_duplicate(self):
        self.llm.chat_with_tools.return_value = request("list_files")
        _, trace = run("问题", self.llm, self.registry)
        self.assertEqual(self.registry.execute.call_count, 1)
        self.assertEqual(trace[-1]["reason"], "duplicates")

    def test_success(self):
        self.llm.chat_with_tools.return_value = ChatCompletionMessage(role="assistant", content="正常")
        answer, _ = run("问题", self.llm, self.registry)
        self.assertEqual(answer, "正常")
        self.llm.chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
