"""Redis Streams 跨进程队列。PostgreSQL 保存任务正文、归属及最终状态。"""

import json
import logging
from threading import Event, Thread
from time import monotonic
from uuid import UUID, uuid4

from redis import Redis, RedisError, ResponseError
from redis.backoff import NoBackoff
from redis.retry import Retry

from repoagent.api.history import TaskInProgress
from repoagent.api.tasks import QueueBusy
from repoagent.core.logger import record, task_scope, trace_id

STREAM = "repoagent:tasks"
GROUP = "agents"
CAPACITY = 10  # 包括未领取和运行中尚未确认的消息
IDLE_MS = 30_000
EVENT_TTL = 3600
DONE = "done"

# XLEN 只统计未完成任务。容量检查与提交不可被另一台 API 服务器打断。
ENQUEUE = """
if redis.call('XLEN', KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('XADD', KEYS[1], '*', 'task_id', ARGV[2],
           'trace_id', ARGV[3], 'stream_answer', ARGV[4])
redis.call('RPUSH', KEYS[2], '{"kind":"queued"}')
return 1
"""

# 只有结果已提交或提交方已回滚，才移除消息。重复 ACK 不生成第二条结束标记。
FINISH = """
if redis.call('XACK', KEYS[1], ARGV[1], ARGV[2]) == 1 then
    redis.call('XDEL', KEYS[1], ARGV[2])
    redis.call('RPUSH', KEYS[2], ARGV[3])
    redis.call('EXPIRE', KEYS[2], ARGV[4])
end
return 1
"""


def connect(url):
    # 非幂等写入遇到响应丢失不能盲目重复。
    return Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=2,
        retry=Retry(NoBackoff(), 0),
    )


def events_key(task_id):
    return f"repoagent:events:{task_id}"


class RedisQueue:
    def __init__(self, client, history, execute):
        self.client = client
        self.history = history
        self.execute = execute
        self.stop = Event()
        self.threads = []

    def start(self, workers):
        try:
            self.client.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as exc:
            if not str(exc).startswith("BUSYGROUP"):
                raise
        for _ in range(workers):
            thread = Thread(
                target=self.consume, name=f"agent-{uuid4().hex}", daemon=True
            )
            thread.start()
            self.threads.append(thread)

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join()

    def enqueue(self, task_id, stream_answer):
        accepted = self.client.eval(
            ENQUEUE,
            2,
            STREAM,
            events_key(task_id),
            CAPACITY,
            task_id,
            trace_id.get(),
            int(stream_answer),
        )
        if not accepted:
            raise QueueBusy()

    def publish(self, task_id, kind, **data):
        self.client.rpush(events_key(task_id), json.dumps({"kind": kind, **data}))

    def read(self, task_id, offset):
        # 分开保存增量事件和最终结果，终态答案仅从 PostgreSQL 返回。
        key = events_key(task_id)
        with self.client.pipeline() as pipe:
            size, batch = pipe.llen(key).lrange(key, offset, -1).execute()
        if not size:
            return None
        done = bool(batch and batch[-1] == DONE)
        if done:
            batch.pop()
        status = self.history.get(task_id) if done else None
        return [json.loads(item) for item in batch], status

    def consume(self):
        consumer = uuid4().hex
        next_check = 0
        cursor = "0-0"
        while not self.stop.is_set():
            try:
                if monotonic() >= next_check:
                    cursor, stale, *_ = self.client.xautoclaim(
                        STREAM, GROUP, consumer, IDLE_MS, cursor, count=1
                    )
                    next_check = monotonic() + (0 if cursor != "0-0" else 3)
                    if stale:
                        self.handle(*stale[0], reclaimed=True)
                        continue
                messages = self.client.xreadgroup(
                    GROUP, consumer, {STREAM: ">"}, count=1, block=500
                )
                if messages:
                    self.handle(*messages[0][1][0], reclaimed=False)
            except Exception as exc:  # noqa: BLE001 - 隔离单条消息故障，保持消费线程存活
                # 中断时不 ACK。数据库或 Redis 恢复后从 pending 列表接管。
                record(
                    "queue.consumer_error", logging.ERROR, error_type=type(exc).__name__
                )
                self.stop.wait(1)
        try:
            if not self.client.xpending_range(STREAM, GROUP, "-", "+", 1, consumer):
                self.client.xgroup_delconsumer(STREAM, GROUP, consumer)
        except RedisError:
            pass  # 停服清理失败不影响待确认的消息。

    def handle(self, message_id, fields, *, reclaimed):
        task_id = UUID(fields["task_id"]).hex
        token = trace_id.set(UUID(fields["trace_id"]).hex)
        try:
            with (
                task_scope(task_id),
                self.history.queue_job(task_id, reclaimed=reclaimed) as job,
            ):
                if job and job.status == "queued":
                    try:
                        self.execute(task_id, job, fields["stream_answer"] == "1")
                    except Exception:
                        # run_saved 已保存业务错误。只有确认终态后才能 ACK。
                        saved = self.history.get(task_id)
                        if not saved or saved["status"] != "failed":
                            raise
                elif job and job.status == "running":
                    # 已取得独占锁，原执行者已断开。避免重复调用可能已计费的模型。
                    self.history.change(
                        task_id, "running", "failed", error="任务执行中断，请重新提交"
                    )
                    record("task.interrupted", logging.ERROR)
                self.client.eval(
                    FINISH,
                    2,
                    STREAM,
                    events_key(task_id),
                    GROUP,
                    message_id,
                    DONE,
                    EVENT_TTL,
                )
        except TaskInProgress:
            return
        finally:
            trace_id.reset(token)
