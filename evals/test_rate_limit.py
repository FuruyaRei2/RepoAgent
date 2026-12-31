"""不连接 Redis 或模型，验证依赖注入、用户身份和限流响应。"""

import unittest
from unittest.mock import Mock, call
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import TimeoutError as RedisTimeoutError

from repoagent.api.auth import current_user
from repoagent.api.rate_limit import LIMIT_SCRIPT, LimitedUser


class RateLimitTest(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        self.redis = app.state.redis = Mock()
        self.user = uuid4()
        app.dependency_overrides[current_user] = lambda: self.user

        @app.post("/agent/tasks")
        @app.post("/agent/run")
        def submit(user_id: LimitedUser):
            return user_id

        self.client = self.enterContext(TestClient(app))

    def test_shared_quota_and_distinct_user_keys(self):
        self.redis.eval.side_effect = [0, 0, 0, 4, 0]
        alice = self.user
        for _ in range(3):
            self.assertEqual(self.client.post("/agent/run").json(), str(alice))
        denied = self.client.post("/agent/tasks")
        self.assertEqual(denied.status_code, 429)
        self.assertEqual(denied.headers["Retry-After"], "4")
        self.user = uuid4()
        self.assertEqual(self.client.post("/agent/tasks").json(), str(self.user))
        self.assertEqual(
            self.redis.eval.call_args_list,
            [call(LIMIT_SCRIPT, 1, f"repoagent:ask:{alice.hex}", 3, 5)] * 4
            + [call(LIMIT_SCRIPT, 1, f"repoagent:ask:{self.user.hex}", 3, 5)],
        )

    def test_redis_error_is_redacted(self):
        self.redis.eval.side_effect = RedisTimeoutError("private endpoint")
        with self.assertLogs("repoagent.events", level="ERROR") as logs:
            response = self.client.post("/agent/run")
        self.assertEqual(response.status_code, 503)
        self.assertIn("rate_limit.unavailable", str(logs.output))
        self.assertNotIn("private endpoint", response.text + str(logs.output))

    def test_redis_requires_identity(self):
        self.user = None
        self.assertEqual(self.client.post("/agent/run").status_code, 401)
        self.redis.eval.assert_not_called()

    def test_disabled_for_local_mode(self):
        self.client.app.state.redis = None
        self.user = None
        self.assertEqual(self.client.post("/agent/run").status_code, 200)
