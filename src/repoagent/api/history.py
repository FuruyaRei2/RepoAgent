"""任务历史。跨线程共享 sessionmaker，每个数据库操作独占一个短事务。"""

from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import func, select, update

from repoagent.db import AgentTask, make_sessions


class TaskInProgress(Exception):
    """重领的消息仍有活跃执行者，留给原消费者确认。"""


class TaskHistory:
    def __init__(self):
        self.sessions = make_sessions()

    def check(self):
        with self.sessions() as session:
            session.execute(select(AgentTask).limit(0))

    def close(self):
        self.sessions.kw["bind"].dispose()

    def create(self, task_id, repo_id, question, owner_id, *, enqueue=None):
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
            if enqueue is not None:
                # 写流失败则回滚。即使消费者先收到消息，也要等事务提交后再取问题。
                session.flush()
                session.execute(select(func.pg_advisory_xact_lock(lock_id(task_id))))
                enqueue()

    @contextmanager
    def queue_job(self, task_id, *, reclaimed):
        # 每个执行中的任务独占一个会话锁，但不在模型调用期间保持数据库事务。
        # 连接随进程中断时锁会释放。接管旧消息时不等待仍在运行的消费者。
        key = lock_id(task_id)
        engine = self.sessions.kw["bind"]
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            if reclaimed:
                if not conn.scalar(select(func.pg_try_advisory_lock(key))):
                    raise TaskInProgress()
            else:
                conn.execute(select(func.pg_advisory_lock(key)))
            try:
                row = conn.execute(
                    select(
                        AgentTask.status, AgentTask.repo_id, AgentTask.question
                    ).where(AgentTask.task_id == UUID(task_id))
                ).one_or_none()
                # 提交方在 Redis 写入后回滚时，空消息可以直接确认。
                yield row
            finally:
                try:
                    conn.execute(select(func.pg_advisory_unlock(key)))
                except Exception:
                    conn.invalidate()
                    raise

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


def lock_id(task_id):
    return int.from_bytes(UUID(task_id).bytes[:8], signed=True)
