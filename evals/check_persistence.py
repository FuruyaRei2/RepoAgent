"""独立验收。真实 PostgreSQL 临时 schema，模拟模型，无需启动 uvicorn。"""

from pathlib import Path
from secrets import token_hex
from threading import Event
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from repoagent.api import history, main
from repoagent.api.tasks import TaskStore
from repoagent.db import AgentTask, User, make_sessions


def verify():
    # 使用独立的 PostgreSQL schema，避免污染原来的任务列表。
    schema = "lesson23_" + uuid4().hex
    engine = make_sessions().kw["bind"]
    with engine.begin() as conn:
        conn.execute(CreateSchema(schema))
        conn.exec_driver_sql(
            f'CREATE TABLE "{schema}".agent_tasks (LIKE public.agent_tasks INCLUDING ALL)'
        )

        conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        sql = (Path(__file__).resolve().parents[1] / "infra" / "auth.sql").read_text()
        conn.exec_driver_sql(sql.removeprefix("BEGIN;").strip().removesuffix("COMMIT;"))

    def isolated_sessions():
        return sessionmaker(
            bind=engine.execution_options(schema_translate_map={None: schema})
        )

    try:
        with (
            patch.multiple(main.settings, repoagent_db=True, repoagent_redis_url=None),
            patch.dict("os.environ", {"JWT_SECRET": token_hex(32)}),
            patch.object(history, "make_sessions", isolated_sessions),
            patch.object(
                main,
                "TaskStore",
                side_effect=lambda **_: TaskStore(workers=1, max_pending=1),
            ),
            patch.object(main, "build_tools"),
            patch.object(main, "LLMClient") as factory,
        ):
            llm = factory.return_value
            llm.get_usage.return_value = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
            started, release = Event(), Event()

            def fake_answer(*_args):
                started.set()
                if not release.wait(10):
                    raise TimeoutError
                return ChatCompletionMessage(
                    role="assistant", content="scan_repository"
                )

            llm.chat_with_tools.side_effect = fake_answer
            question = {"question": "哪个函数扫描 Python 文件？"}
            with TestClient(main.app) as client:
                state = main.app.state
                for endpoint in ("/agent/tasks", "/agent/run"):
                    assert client.post(endpoint, json=question).status_code == 401
                assert client.get("/auth/me").status_code == 401
                # 认证校验不能把用户提交的短密码原样回显到错误响应。
                invalid = token_hex(4)
                for endpoint in ("/auth/register", "/auth/login"):
                    rejected = client.post(
                        endpoint, json={"username": "alice", "password": invalid}
                    )
                    assert rejected.status_code == 422 and invalid not in rejected.text
                alice = {"username": "alice", "password": token_hex(16)}
                bob = {"username": "bob", "password": token_hex(16)}

                def login(user):
                    response = client.post("/auth/login", json=user)
                    assert response.status_code == 200
                    return {
                        "Authorization": "Bearer " + response.json()["access_token"]
                    }

                for user in (alice, bob):
                    assert client.post("/auth/register", json=user).status_code == 201
                assert client.post("/auth/register", json=alice).status_code == 409
                assert (
                    client.post(
                        "/auth/login", json={**alice, "password": bob["password"]}
                    ).status_code
                    == 401
                )
                with isolated_sessions()() as session:
                    digest = session.scalar(
                        select(User.password_hash).where(User.username == "alice")
                    )
                    assert (
                        digest.startswith("$argon2id$")
                        and alice["password"] not in digest
                    )
                alice_header, bob_header = login(alice), login(bob)
                client.headers.update(alice_header)
                assert client.get("/auth/me").json()["username"] == "alice"
                print("通过：注册、密码哈希、登录、匿名访问拦截")

                try:
                    first = client.post("/agent/tasks", json=question)
                    assert first.status_code == 202, first.text
                    task = first.json()
                    assert started.wait(5)
                    for url in (task["status_url"], task["events_url"]):
                        assert (
                            client.get(url, headers={"Authorization": ""}).status_code
                            == 401
                        )
                        assert client.get(url, headers=bob_header).status_code == 404
                    print("通过：其他用户无法读取进行中的任务或事件流")
                    assert state.history.get(task["task_id"])["status"] == "running"
                    second = client.post("/agent/tasks", json=question).json()
                    assert state.history.get(second["task_id"])["status"] == "queued"
                    assert client.post("/agent/tasks", json=question).status_code == 503
                    with isolated_sessions()() as session:
                        assert (
                            session.scalar(select(func.count()).select_from(AgentTask))
                            == 2
                        )
                    print("通过：排队、运行、队列满时未写入多余记录")
                finally:
                    release.set()

                for item in (task, second):
                    state.tasks.get(item["task_id"]).result(timeout=5)
                    assert state.history.get(item["task_id"])["status"] == "succeeded"
                before = client.get(task["status_url"]).json()
                assert before["result"]["answer"] == "scan_repository"
                assert "event: succeeded" in client.get(task["events_url"]).text
                sync = client.post("/agent/run", json=question).json()
                llm.chat_with_tools.side_effect = RuntimeError("internal details")
                failed = client.post("/agent/tasks", json=question).json()
                state.tasks.get(failed["task_id"]).exception(timeout=5)
                print("通过：同步问答、后台问答、SSE 和失败任务均已验证")

            # 再次进入 lifespan 会新建内存队列和数据库会话工厂。
            with TestClient(main.app) as client:
                client.headers.update(alice_header)
                assert main.app.state.tasks.get(task["task_id"]) is None
                assert (
                    client.get(task["status_url"], headers=bob_header).status_code
                    == 404
                )
                assert (
                    client.get(
                        "/agent/tasks/" + sync["request_id"], headers=bob_header
                    ).status_code
                    == 404
                )
                with isolated_sessions().begin() as session:
                    unowned = uuid4()
                    session.add(
                        AgentTask(task_id=unowned, repo_id="local", question="旧任务")
                    )
                assert client.get("/agent/tasks/" + unowned.hex).status_code == 404
                print("通过：重建后仍隔离其他用户和旧的无归属记录")
                assert client.get(task["status_url"]).json() == before
                status = client.get(
                    "/agent/tasks/" + str(UUID(sync["request_id"]))
                ).json()
                assert status["result"] == sync
                error = client.get(failed["status_url"]).json()
                assert error["status"] == "failed" and error["error"] == "任务执行异常"
                print("通过：重建应用后，使用原任务编号读回答案及脱敏错误")
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
        engine.dispose()


if __name__ == "__main__":
    verify()
