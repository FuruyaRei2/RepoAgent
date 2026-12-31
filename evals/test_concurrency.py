"""离线并发测试。事件和屏障控制执行顺序，避免依赖 sleep 猜测时序。"""
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

from fastapi.testclient import TestClient
from repoagent.api import github, main


class ConcurrencyTest(unittest.TestCase):
    def check_shared(self, fail):
        cache = github.RepoCache(max_builds=1)
        waiting = Event()
        snapshot = object()

        class ObservedFuture(Future):
            def result(self, timeout=None):
                waiting.set()
                return super().result(timeout=5)

        def build(key):
            self.assertTrue(waiting.wait(5), "第二个请求未进入等待")
            if fail:
                raise ValueError("模拟解析失败")
            return snapshot

        with patch.object(github, "Future", ObservedFuture), patch.object(
            github, "build_snapshot", side_effect=build
        ) as mock, ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(cache.get, "alice/demo") for _ in range(2)]
            if fail:
                for task in tasks:
                    with self.assertRaisesRegex(ValueError, "模拟解析失败"):
                        task.result(timeout=8)
            else:
                results = [task.result(timeout=8) for task in tasks]
                self.assertCountEqual(results, [(snapshot, False), (snapshot, True)])
            mock.assert_called_once_with("alice/demo")
        self.assertFalse(cache.inflight)
        if fail:
            with patch.object(github, "build_snapshot", return_value=snapshot):
                self.assertEqual(cache.get("alice/demo"), (snapshot, False))

    def test_shared_success(self):
        self.check_shared(False)

    def test_shared_failure_and_retry(self):
        self.check_shared(True)

    def test_parallel_repositories(self):
        cache = github.RepoCache()
        barrier = Barrier(2, timeout=5)

        def build(key):
            barrier.wait()  # 只有两个构建同时到达这里才能通过。
            return key

        keys = ["alice/demo", "bob/demo"]
        with patch.object(github, "build_snapshot", side_effect=build), \
                ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(cache.get, keys)), [(k, False) for k in keys])

    def test_busy_and_cache_hit(self):
        cache = github.RepoCache(max_builds=1)
        started, release = Event(), Event()

        def build(key):
            if key == "slow":
                started.set()
                self.assertTrue(release.wait(5))
            return key

        with patch.object(github, "build_snapshot", side_effect=build), \
                ThreadPoolExecutor(max_workers=1) as pool:
            cache.get("hot")
            task = pool.submit(cache.get, "slow")
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(cache.get("hot"), ("hot", True))
                with self.assertRaises(github.RepoBusy):
                    cache.get("another")
            finally:
                release.set()
            task.result(timeout=8)

    def test_http_busy(self):
        self.enterContext(patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None))
        with patch.object(main, "build_tools"), TestClient(main.app) as client:
            with patch.object(main.app.state.cache, "get", side_effect=github.RepoBusy):
                result = client.post("/agent/run", json={
                    "repo_url": "https://github.com/alice/demo", "question": "入口在哪？"
                })
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.headers["Retry-After"], "5")


if __name__ == "__main__":
    unittest.main()
