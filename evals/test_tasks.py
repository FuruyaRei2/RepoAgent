import unittest
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient
from repoagent.api import main
from repoagent.api.tasks import TaskStore


class TaskTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(main.settings, repoagent_db=False, repoagent_redis_url=None))
        self.enterContext(patch.object(main, "build_tools"))
        self.execute = self.enterContext(patch.object(main, "execute"))
        store = TaskStore(workers=1, max_pending=1, keep=2)
        self.enterContext(patch.object(main, "TaskStore", return_value=store))
        self.client = self.enterContext(TestClient(main.app))
        self.store = main.app.state.tasks

    def submit(self):
        return self.client.post("/agent/tasks", json={"question": "如何分块？"})

    def test_states_and_limit(self):
        started, release = Event(), Event()

        def slow(body, state, tid):
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return main.AgentResponse(request_id=tid, repo_id="local", commit=None,
                cache_hit=True, skipped_files=0, answer="测试成功", steps=1, usage={})

        self.execute.side_effect = slow
        try:
            response = self.submit()
            self.assertEqual(response.status_code, 202)
            first = response.json()
            self.assertTrue(started.wait(2))
            second = self.submit().json()
            self.assertEqual(self.client.get(first["status_url"]).json()["status"], "running")
            self.assertEqual(self.client.get(second["status_url"]).json()["status"], "queued")
            self.assertEqual(self.submit().status_code, 503)
        finally:
            release.set()
        self.store.get(first["task_id"]).result(timeout=2)
        data = self.client.get(first["status_url"]).json()
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["result"]["request_id"], first["task_id"])

    def test_failure(self):
        self.execute.side_effect = RuntimeError("private details")
        task = self.submit().json()
        self.store.get(task["task_id"]).exception(timeout=2)
        data = self.client.get(task["status_url"]).json()
        self.assertEqual(data["status"], "failed")
        self.assertNotIn("private details", data["error"])

    def test_invalid(self):
        self.assertEqual(self.client.get("/agent/tasks/missing").status_code, 404)
        response = self.client.post("/agent/tasks", json={"question": " "})
        self.assertEqual(response.status_code, 422)
        self.execute.assert_not_called()

    def test_prepare_failure_releases_slot(self):
        store = TaskStore(workers=1, max_pending=0)
        self.addCleanup(store.close)

        def failed_write(task_id):
            raise RuntimeError("模拟写入失败")

        with self.assertRaisesRegex(RuntimeError, "模拟写入失败"):
            store.submit(self.execute, prepare=failed_write)
        self.execute.assert_not_called()
        self.assertFalse(store.logs)
        task_id = store.submit(lambda tid: tid)
        self.assertEqual(store.get(task_id).result(timeout=2), task_id)

    def test_eviction(self):
        store = TaskStore(workers=1, keep=1)
        try:
            old = store.submit(lambda tid: tid)
            new = store.submit(lambda tid: tid)
        finally:
            store.close()
        self.assertIsNone(store.get(old))
        self.assertEqual(store.get(new).result(), new)


if __name__ == "__main__":
    unittest.main()
