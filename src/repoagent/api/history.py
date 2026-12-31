"""任务历史。跨线程共享 sessionmaker，每个数据库操作独占一个短事务。"""

from uuid import UUID

from sqlalchemy import select, update

from repoagent.db import AgentTask, make_sessions


class TaskHistory:
    def __init__(self):
        self.sessions = make_sessions()

    def check(self):
        with self.sessions() as session:
            session.execute(select(AgentTask).limit(0))

    def close(self):
        self.sessions.kw["bind"].dispose()

    def create(self, task_id, repo_id, question, owner_id):
        with self.sessions.begin() as session:
            session.add(
                AgentTask(
                    task_id=UUID(task_id),
                    owner_id=owner_id,
                    repo_id=repo_id,
                    question=question,
                    status="queued",
                )
            )

    def change(self, task_id, expected, status, *, result=None, error=None):
        statement = (
            update(AgentTask)
            .where(AgentTask.task_id == UUID(task_id), AgentTask.status == expected)
            .values(status=status, result=result, error=error)
        )
        with self.sessions.begin() as session:
            if session.execute(statement).rowcount != 1:
                raise RuntimeError("任务不存在或状态已改变")

    def get(self, task_id):
        with self.sessions() as session:
            row = session.get(AgentTask, UUID(task_id))
            if row is None:
                return None
            return {
                "task_id": row.task_id.hex,
                "status": row.status,
                "result": row.result,
                "error": row.error,
            }
