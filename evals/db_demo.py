"""不调用大模型。无参数时演示写入，传入任务编号时只查询。"""

import argparse
from uuid import UUID, uuid4

from sqlalchemy import update

from repoagent.db import AgentTask, make_sessions


def create_task(sessions):
    task_id = uuid4()
    with sessions.begin() as session:
        session.add(
            AgentTask(
                task_id=task_id,
                repo_id="local",
                question="哪个函数负责扫描 Python 文件？",
            )
        )
    return task_id


def show(sessions, task_id):
    # 每次打开新的 Session，从数据库重新读取。
    with sessions() as session:
        task = session.get(AgentTask, task_id)
        if task is None:
            raise SystemExit("找不到这个任务，请核对任务编号。")
        print(task.task_id.hex, task.status, (task.result or {}).get("answer", ""))


def advance(sessions, task_id, expected, new_status, result=None, error=None):
    # 检查旧状态与写入新状态在同一条 SQL 中完成。
    statement = (
        update(AgentTask)
        .where(AgentTask.task_id == task_id, AgentTask.status == expected)
        .values(status=new_status, result=result, error=error)
    )
    with sessions.begin() as session:
        if session.execute(statement).rowcount != 1:
            raise RuntimeError("任务不存在或当前状态已改变")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_id", nargs="?", type=UUID)
    args = parser.parse_args()
    sessions = make_sessions()
    if args.task_id:
        show(sessions, args.task_id)
        return

    task_id = create_task(sessions)
    show(sessions, task_id)
    advance(sessions, task_id, "queued", "running")
    show(sessions, task_id)

    # 模拟上节课的 AgentResponse。等待模型期间不占用数据库连接。
    result = {
        "request_id": task_id.hex,
        "repo_id": "local",
        "commit": None,
        "cache_hit": True,
        "skipped_files": 0,
        "answer": "scan_repository",
        "steps": 0,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    advance(sessions, task_id, "running", "succeeded", result=result)
    show(sessions, task_id)
    print("重新查询命令：")
    print(f"uv run python -m evals.db_demo {task_id.hex}")


if __name__ == "__main__":
    main()
