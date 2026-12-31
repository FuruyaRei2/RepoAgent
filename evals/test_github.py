import subprocess
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from repoagent.api import main, github


def fake_git(folder, *args):
    if args[0] == "rev-parse":
        return "a" * 40
    owner = args[-2].split("/")[-2]
    repo = folder / "repo"
    repo.mkdir()
    (repo / "demo.py").write_text(f"def {owner}():\n    return 1\n")
    (repo / "old.py").write_text("def invalid(\n")
    (repo / "link.py").symlink_to("demo.py")


class GithubTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None))
        self.enterContext(patch.object(main, "build_tools"))
        self.enterContext(patch.object(main, "LLMClient")).return_value.get_usage.return_value = {}
        self.git = self.enterContext(patch.object(github, "git", side_effect=fake_git))

        # 仅替换模型循环，真实执行向量索引构建和 read_file。
        def read(question, llm, registry):
            data = registry.execute("read_file", '{"path":"demo.py"}')
            return data["content"], [{}]

        self.enterContext(patch.object(main, "run", side_effect=read))
        self.client = self.enterContext(TestClient(main.app))

    def ask(self, url):
        return self.client.post("/agent/run", json={"question": "函数名？", "repo_url": url})

    def test_scope_and_hit(self):
        first = self.ask("https://github.com/alice/demo").json()
        again = self.ask("https://github.com/Alice/demo.git/").json()
        other = self.ask("https://github.com/bob/demo").json()
        self.assertFalse(first["cache_hit"])
        self.assertTrue(again["cache_hit"])
        self.assertFalse(other["cache_hit"])
        self.assertEqual(first["skipped_files"], 1)
        self.assertIn("def alice", again["answer"])
        self.assertIn("def bob", other["answer"])
        self.assertEqual(self.git.call_count, 4)

    def test_invalid(self):
        for url in ["file:///tmp/repo", "https://github.com.evil.example/a/b",
                    "https://github.com/a/..", "https://github.com/a/b/tree/main"]:
            self.assertEqual(self.ask(url).status_code, 422)
        self.git.assert_not_called()

    def test_timeout(self):
        self.git.side_effect = subprocess.TimeoutExpired("git", 60)
        self.assertEqual(self.ask("https://github.com/alice/demo").status_code, 504)
        self.assertFalse(main.app.state.cache.items)

    def test_expiry_and_eviction(self):
        cache = github.RepoCache(capacity=1)
        with patch.object(github, "build_snapshot", return_value=object()):
            cache.get("alice/demo")
            cache.get("bob/demo")
            self.assertFalse(cache.get("alice/demo")[1])
            with patch.object(github, "monotonic", return_value=float("inf")):
                self.assertFalse(cache.get("alice/demo")[1])


if __name__ == "__main__":
    unittest.main()
