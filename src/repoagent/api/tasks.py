"""单进程后台任务。状态由 Future 提供，避免维护两套状态。"""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from typing import Callable, Generic, TypeVar
from uuid import uuid4

T = TypeVar("T")


class QueueBusy(Exception):
    pass


class TaskStore(Generic[T]):
    def __init__(self, workers=2, max_pending=8, keep=100):
        if workers < 1 or max_pending < 0 or keep < 1:
            raise ValueError("任务池参数无效")
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="agent")
        self.limit = workers + max_pending
        self.keep = keep
        self.lock = Lock()
        self.logs: dict[str, list[dict]] = {}
        self.active: dict[str, Future[T]] = {}
        self.finished: OrderedDict[str, Future[T]] = OrderedDict()

    def submit(self, job: Callable[[str], T]) -> str:
        task_id = uuid4().hex
        with self.lock:
            if len(self.active) >= self.limit:
                raise QueueBusy()
            future = self.pool.submit(job, task_id)
            self.logs[task_id] = [{"kind": "queued"}]
            self.active[task_id] = future

        # 若任务已经完成，注册回调时可能立即执行，所以必须在锁外注册。
        future.add_done_callback(lambda done: self._finish(task_id, done))
        return task_id

    def _finish(self, task_id: str, future: Future[T]):
        with self.lock:
            del self.active[task_id]
            self.finished[task_id] = future
            if len(self.finished) > self.keep:
                oldest, _ = self.finished.popitem(last=False)
                self.logs.pop(oldest, None)

    def publish(self, task_id: str, kind: str, **data):
        with self.lock:
            self.logs[task_id].append({"kind": kind, **data})

    def stream_source(self, task_id: str):
        # 同时获取任务和日志的引用，已连接的读者不受后续淘汰影响。
        with self.lock:
            future = self.active.get(task_id) or self.finished.get(task_id)
            if future is None:
                return None
            log = self.logs[task_id]

        def read(offset: int):
            # 先看完成状态，再复制日志，确保终态之前的事件都能读到。
            done = future.done()
            with self.lock:
                return log[offset:], done

        return future, read

    def get(self, task_id: str) -> Future[T] | None:
        with self.lock:
            return self.active.get(task_id) or self.finished.get(task_id)

    def close(self):
        self.pool.shutdown(wait=True)
