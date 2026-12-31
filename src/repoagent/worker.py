"""独立 Redis 消费进程。启动命令为 uv run python -m repoagent.worker。"""

import asyncio
import os
import signal
from pathlib import Path

from starlette.datastructures import State

from repoagent.api.main import resources
from repoagent.core.config import ROOT_DIR, settings
from repoagent.core.logger import file_logging, record


async def main():
    if not settings.repoagent_db or settings.repoagent_redis_url is None:
        raise RuntimeError("独立 Worker 需要启用 PostgreSQL 和 Redis")
    workers = settings.repoagent_queue_workers
    if workers < 1:
        raise RuntimeError("独立 Worker 的 REPOAGENT_QUEUE_WORKERS 至少为 1")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    # 收到退出信号后走正常清理流程，等待正在执行的任务完成。
    signals = (signal.SIGTERM, signal.SIGINT)
    for sig in signals:
        loop.add_signal_handler(sig, stop.set)
    try:
        log_root = Path(os.getenv("REPOAGENT_LOG_DIR") or ROOT_DIR / "logs")
        with file_logging(log_root / "worker"):
            async with resources(State()):
                record("worker.started", size=workers)
                print(f"Worker 已启动，{workers} 个消费线程正在等待任务", flush=True)
                await stop.wait()
                record("worker.stopping")
            record("worker.stopped")
            print("Worker 已停止", flush=True)
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)


if __name__ == "__main__":
    asyncio.run(main())
