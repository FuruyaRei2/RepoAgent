import json
import unittest
from unittest.mock import Mock

from evals.judge import judge


class JudgeTest(unittest.TestCase):
    def setUp(self):
        self.row = {"question": "入口？", "answer": "main", "passed": True}
        self.source = {"demo.py:1": "def main(): pass"}
        self.llm = Mock()
        self.good = dict(correctness=2, completeness=2, faithfulness=2,
                         unsupported_claims=[], references=["demo.py:1"],
                         reason="定义了 main")

    def run_judge(self, *responses):
        self.llm.chat.side_effect = responses
        return judge(self.row, self.source, self.llm)

    def test_valid(self):
        self.assertEqual(self.run_judge(json.dumps(self.good)), (self.good, 1))
        payload = json.loads(self.llm.chat.call_args.args[0][1]["content"])
        self.assertNotIn("passed", payload)

    def test_retry(self):
        self.assertEqual(self.run_judge("bad", json.dumps(self.good)), (self.good, 2))

    def test_bad_score(self):
        raw = json.dumps(dict(self.good, correctness=3))
        self.assertEqual(self.run_judge(raw, raw), (None, 2))

    def test_missing_line(self):
        raw = json.dumps(dict(self.good, references=["demo.py:99"]))
        self.assertEqual(self.run_judge(raw, raw), (None, 2))

    def test_conflict(self):
        raw = json.dumps(dict(self.good, unsupported_claims=["不存在的函数"]))
        self.assertEqual(self.run_judge(raw, raw), (None, 2))


if __name__ == "__main__":
    unittest.main()
