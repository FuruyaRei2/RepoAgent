"""单进程 JSON 日志。仅收集项目主动发送的事件。"""

import json
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from starlette.datastructures import MutableHeaders

from repoagent.core.config import ROOT_DIR

trace_id = ContextVar("trace_id", default=None)
task_id = ContextVar("task_id", default=None)

log = logging.getLogger("repoagent.events")
log.setLevel(logging.INFO)
log.propagate = False
log.addHandler(logging.NullHandler())

TOOLS = {"list_files", "read_file", "search_code", "get_symbol", "restore"}
NUMBERS = {
    "step",
    "status_code",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "steps",
    "cache_hit",
    "remaining",
    "size",
}


def record(event, level=logging.INFO, **fields):
    # 事件名来自代码常量。仅允许明确选定的元数据进入日志。
    data = {
        "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "level": logging.getLevelName(level),
        "event": event,
        "trace_id": trace_id.get(),
        "task_id": task_id.get(),
    }
    for key, value in fields.items():
        if key in NUMBERS and isinstance(value, (int, float)):
            data[key] = value
        elif key == "tool":
            data[key] = value if value in TOOLS else "unknown"
        elif key in {"route", "method", "reason", "outcome", "error_type"}:
            data[key] = value
    log.log(level, json.dumps(data, ensure_ascii=False))


@contextmanager
def file_logging(directory=None, max_bytes=5 * 1024 * 1024, backups=3):
    folder = Path(directory or os.getenv("REPOAGENT_LOG_DIR") or ROOT_DIR / "logs")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    handlers = []
    try:
        for name in ("app", "agent", "error"):
            handler = RotatingFileHandler(
                folder / f"{name}.log",
                maxBytes=max_bytes,
                backupCount=backups,
                encoding="utf-8",
            )
            if name == "error":
                handler.setLevel(logging.ERROR)
            if name == "agent":
                handler.addFilter(lambda _: task_id.get() is not None)
            log.addHandler(handler)
            handlers.append(handler)
        yield
    finally:
        for handler in handlers:
            log.removeHandler(handler)
            handler.close()


@contextmanager
def task_scope(tid):
    token = task_id.set(tid)
    try:
        yield
    finally:
        task_id.reset(token)


def elapsed(start):
    return round((perf_counter() - start) * 1000, 2)


class TraceMiddleware:
    """ASGI 中间件只处理头部，不缓存流式响应内容。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        tid = uuid4().hex
        # 未捕获异常由外层框架生成 500 响应，此时 ContextVar 已经重置。
        scope.setdefault("state", {})["trace_id"] = tid
        token = trace_id.set(tid)
        start = perf_counter()
        status = 500
        failed = False

        async def traced_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Trace-ID"] = tid
            await send(message)

        try:
            record("http.start", method=scope["method"])
            await self.app(scope, receive, traced_send)
        except Exception as exc:
            failed = True
            record("http.exception", logging.ERROR, error_type=type(exc).__name__)
            raise
        finally:
            try:
                level = (
                    logging.ERROR
                    if failed or status >= 500
                    else (logging.WARNING if status >= 400 else logging.INFO)
                )
                # 只记录路由模板，不记录原始路径和查询字符串。
                record(
                    "http.end",
                    level,
                    method=scope["method"],
                    route=getattr(scope.get("route"), "path", "unknown"),
                    status_code=status,
                    duration_ms=elapsed(start),
                )
            finally:
                trace_id.reset(token)
