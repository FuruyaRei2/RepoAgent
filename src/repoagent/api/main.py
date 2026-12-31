import asyncio
import json
import logging
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from openai import APIError, APITimeoutError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from redis import RedisError
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import State

from repoagent.agent.explore import build_tools
from repoagent.agent.reliable import run
from repoagent.api.auth import OwnedTask, SigningKey, router
from repoagent.api.github import RepoBusy, RepoCache, repo_id
from repoagent.api.history import TaskHistory
from repoagent.api.rate_limit import LimitedUser
from repoagent.api.redis_queue import RedisQueue, connect
from repoagent.api.tasks import QueueBusy, TaskStore
from repoagent.core.config import settings
from repoagent.core.logger import (
    TraceMiddleware,
    elapsed,
    file_logging,
    record,
    task_scope,
)
from repoagent.llm.client import LLMClient

ROOT = Path(__file__).resolve().parents[1] / "repository"


class AgentRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    question: str = Field(min_length=1, max_length=1000)
    repo_url: str | None = Field(default=None, max_length=200)

    @field_validator("repo_url")
    @classmethod
    def validate_url(cls, value):
        if value is not None:
            repo_id(value)
        return value


class TaskRequest(AgentRequest):
    stream_answer: bool = False


class AgentResponse(BaseModel):
    request_id: str
    repo_id: str
    commit: str | None
    cache_hit: bool
    skipped_files: int
    answer: str
    steps: int
    usage: dict[str, int]


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 线程池会在日志关闭之前完成剩余任务。
    with file_logging():
        if settings.repoagent_db:
            app.state.jwt_key = SigningKey().jwt_secret
        async with resources(app.state):
            yield


@asynccontextmanager
async def resources(state: State):
    """API 和独立 Worker 共用同一套执行逻辑，各自持有连接和消费线程。"""
    state.registry = build_tools(ROOT)
    state.cache = RepoCache()
    state.tasks = None
    state.redis = None
    # 显式启用持久化，保留旧的纯内存启动方式和离线测试。
    state.history = None
    try:
        if settings.repoagent_db:
            state.history = TaskHistory()
            await asyncio.to_thread(state.history.check)
        if settings.repoagent_redis_url is None:
            state.tasks = TaskStore(workers=2, max_pending=8, keep=100)
        else:
            if state.history is None:
                raise RuntimeError("启用 Redis 需要 REPOAGENT_DB=1 和用户认证")
            state.redis = connect(settings.repoagent_redis_url.get_secret_value())

            def consume(task_id, job, stream_answer):
                url = (
                    None
                    if job.repo_id == "local"
                    else f"https://github.com/{job.repo_id}"
                )
                body = TaskRequest(
                    question=job.question, repo_url=url, stream_answer=stream_answer
                )
                run_saved(body, state, task_id)

            state.tasks = RedisQueue(state.redis, state.history, consume)
            await asyncio.to_thread(state.tasks.start, settings.repoagent_queue_workers)
        yield
    finally:
        # 等待已接收的任务完成，不阻塞事件循环。
        if state.tasks is not None:
            await asyncio.to_thread(state.tasks.close)
        if state.redis is not None:
            await asyncio.to_thread(state.redis.close)
        if state.history is not None:
            await asyncio.to_thread(state.history.close)


app = FastAPI(title="RepoAgent API", lifespan=lifespan)
app.add_middleware(TraceMiddleware)
app.include_router(router)


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    # 保留默认错误正文，客户端可用响应头追踪对应的日志。
    return PlainTextResponse(
        "Internal Server Error",
        status_code=500,
        headers={"X-Trace-ID": request.state.trace_id},
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # 默认校验错误可能携带原始密码。认证接口只返回规则。
    if request.url.path.startswith("/auth/"):
        return JSONResponse(
            status_code=422,
            content={
                "detail": "用户名为 3 到 32 位英文字母、数字或下划线，密码长度为 15 到 128 个字符。"
            },
        )
    return await request_validation_exception_handler(request, exc)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/agent/run", response_model=AgentResponse)
def run_agent(body: AgentRequest, request: Request, user_id: LimitedUser):
    task_id = uuid4().hex
    state = request.app.state
    try:
        prepare_task(body, state, task_id, user_id)
        return run_saved(body, state, task_id)
    except SQLAlchemyError as exc:
        raise HTTPException(503, "任务数据库暂不可用") from exc


def prepare_task(body, state, task_id, user_id, *, enqueue=None):
    if state.history is not None:
        key = repo_id(body.repo_url) if body.repo_url else "local"
        state.history.create(task_id, key, body.question, user_id, enqueue=enqueue)


def run_saved(body, state, task_id):
    with task_scope(task_id):
        start = perf_counter()
        record("task.start")
        try:
            result = execute_saved(body, state, task_id)
        except Exception as exc:
            record(
                "task.failed",
                logging.ERROR,
                error_type=type(exc.__cause__ or exc).__name__,
                status_code=exc.status_code if isinstance(exc, HTTPException) else 500,
                duration_ms=elapsed(start),
            )
            raise
        record(
            "task.succeeded",
            steps=result.steps,
            total_tokens=result.usage.get("total_tokens"),
            duration_ms=elapsed(start),
        )
        return result


def execute_saved(body, state, task_id):
    history = state.history
    if history is None:
        return execute(body, state, task_id)

    history.change(task_id, "queued", "running")
    try:
        # 这里可以耗时数十秒，前一个事务已经结束。
        result = execute(body, state, task_id)
        data = result.model_dump(mode="json")
    except Exception as exc:
        # 与查询接口保持一致，外部服务的异常细节不写入公开错误字段。
        message = exc.detail if isinstance(exc, HTTPException) else "任务执行异常"
        history.change(task_id, "running", "failed", error=message)
        raise

    history.change(task_id, "running", "succeeded", result=data)
    return result


def execute(body: AgentRequest, state, request_id: str) -> AgentResponse:
    key, registry, commit, hit, skipped = "local", state.registry, None, True, 0

    # 同步接口没有关联的后台任务，仍然沿用原来的 run 调用。
    def emit(kind, **fields):
        state.tasks.publish(request_id, kind, **fields)

    background = isinstance(body, TaskRequest)
    if background:
        emit("running", stage="prepare_repository")
    if body.repo_url:
        key = repo_id(body.repo_url)
        try:
            snapshot, hit = state.cache.get(key)
        except RepoBusy as exc:
            raise HTTPException(
                503, "索引构建繁忙，请稍后重试", headers={"Retry-After": "5"}
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(504, "Git 操作超时") from exc
        except subprocess.CalledProcessError as exc:
            raise HTTPException(502, "Git 获取失败，请检查网络与公开仓库地址") from exc
        except OverflowError as exc:
            raise HTTPException(413, "仓库超出本地索引预算") from exc
        except ValueError as exc:
            raise HTTPException(422, "无法构建 Python 索引") from exc
        except OSError as exc:
            raise HTTPException(500, "请检查本机 Git 和临时目录") from exc
        registry, commit, skipped = snapshot.registry, snapshot.commit, snapshot.skipped

    record("repository.ready", cache_hit=hit)
    llm = LLMClient()
    try:
        if background:
            emit("ready", repo_id=key, cache_hit=hit)
            answer, trace = run(
                body.question,
                llm,
                registry,
                emit=emit,
                stream_answer=body.stream_answer,
            )
        else:
            answer, trace = run(body.question, llm, registry)
    except APITimeoutError as exc:
        raise HTTPException(504, "模型请求超时") from exc
    except APIError as exc:
        raise HTTPException(502, "模型服务调用失败") from exc
    if not answer.strip():
        raise HTTPException(502, "模型未生成有效答案")

    return AgentResponse(
        request_id=request_id,
        repo_id=key,
        commit=commit,
        cache_hit=hit,
        skipped_files=skipped,
        answer=answer,
        steps=len(trace),
        usage=llm.get_usage(),
    )


class TaskStatus(BaseModel):
    task_id: str
    status: Literal["queued", "running", "succeeded", "failed"]
    result: AgentResponse | None = None
    error: str | None = None


@app.post("/agent/tasks", status_code=202)
def submit_task(
    body: TaskRequest, request: Request, user_id: LimitedUser
) -> dict[str, str]:
    state = request.app.state
    created = None

    def prepare(tid, *, enqueue=None):
        nonlocal created
        prepare_task(body, state, tid, user_id, enqueue=enqueue)
        created = tid
        with task_scope(tid):
            record("task.queued")

    try:
        if state.redis is not None:
            task_id = uuid4().hex
            prepare(
                task_id,
                enqueue=lambda: state.tasks.enqueue(task_id, body.stream_answer),
            )
        else:
            task_id = state.tasks.submit(
                lambda tid: run_saved(body, state, tid), prepare=prepare
            )
    except RedisError as exc:
        record("queue.unavailable", logging.ERROR, error_type=type(exc).__name__)
        raise HTTPException(503, "任务队列暂不可用") from exc
    except SQLAlchemyError as exc:
        raise HTTPException(503, "任务数据库暂不可用") from exc
    except RuntimeError as exc:
        if created and state.history is not None:
            state.history.change(created, "queued", "failed", error="任务调度失败")
        raise HTTPException(503, "任务调度失败") from exc
    except QueueBusy as exc:
        raise HTTPException(
            503, "任务已满，请稍后重试", headers={"Retry-After": "5"}
        ) from exc
    url = f"/agent/tasks/{task_id}"
    return {"task_id": task_id, "status_url": url, "events_url": url + "/events"}


@app.get("/agent/tasks/{task_id}", response_model=TaskStatus)
def get_task(request: Request, key: OwnedTask):
    state = request.app.state
    with task_scope(key):
        record("task.lookup")
    future = state.tasks.get(key) if state.redis is None else None
    if future is not None:
        return describe(key, future)

    # 内存淘汰或服务重启之后，从 PostgreSQL 恢复完整回答。
    if state.history is not None:
        try:
            saved_task = state.history.get(key)
        except SQLAlchemyError as exc:
            raise HTTPException(503, "任务数据库暂不可用") from exc
        if saved_task is not None:
            return TaskStatus.model_validate(saved_task)
    raise HTTPException(404, "任务不存在或已被淘汰")


def describe(task_id, future):
    if not future.done():
        return TaskStatus(
            task_id=task_id, status="running" if future.running() else "queued"
        )

    # 先检查 done()，再取结果，避免查询接口一直等待模型。
    try:
        result = future.result()
    except HTTPException as exc:
        return TaskStatus(task_id=task_id, status="failed", error=str(exc.detail))
    except Exception:  # noqa: BLE001 - 统一隐藏底层错误细节
        return TaskStatus(task_id=task_id, status="failed", error="任务执行异常")
    return TaskStatus(task_id=task_id, status="succeeded", result=result)


def frame(number, event):
    data = json.dumps(event, ensure_ascii=False)
    return f"id: {number}\nevent: {event['kind']}\ndata: {data}\n\n"


async def read_events(task_id, source, cursor):
    if isinstance(source, RedisQueue):
        try:
            result = await asyncio.to_thread(source.read, task_id, cursor)
        except (RedisError, SQLAlchemyError) as exc:
            raise HTTPException(503, "任务事件暂不可用") from exc
        if result is None:
            raise HTTPException(404, "任务事件不存在或已过期")
        batch, status = result
        return batch, TaskStatus.model_validate(status) if status else None

    future, read = source
    batch, done = read(cursor)
    return batch, describe(task_id, future) if done else None


async def stream(task_id, source, cursor):
    idle = 0
    while True:
        try:
            batch, status = await read_events(task_id, source, cursor)
        except HTTPException as exc:
            # 响应头已发出。结束本次连接，客户端可用原游标恢复。
            record("task.stream_closed", logging.WARNING, status_code=exc.status_code)
            return
        for event in batch:
            cursor += 1
            yield frame(cursor, event)
        if status is not None:
            yield frame(cursor + 1, {"kind": status.status, **status.model_dump()})
            return
        idle = 0 if batch else idle + 1
        if idle >= 150:
            yield ": keep-alive\n\n"
            idle = 0
        # 等待新事件时让出事件循环。
        await asyncio.sleep(0.1)


@app.get("/agent/tasks/{task_id}/events", response_class=StreamingResponse)
async def task_events(request: Request, key: OwnedTask):
    task_id = key
    with task_scope(key):
        record("task.subscribe")
    tasks = request.app.state.tasks
    source = tasks if isinstance(tasks, RedisQueue) else tasks.stream_source(task_id)
    if source is None:
        raise HTTPException(404, "任务不存在或已被淘汰")
    raw = request.headers.get("last-event-id", "0")
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 12:
        raise HTTPException(400, "无效的事件编号")
    cursor = int(raw)
    events, status = await read_events(task_id, source, 0)
    if status is not None and cursor == len(events) + 1:
        return Response(status_code=204)
    if cursor > len(events):
        raise HTTPException(400, "事件编号超出范围")
    return StreamingResponse(
        stream(task_id, source, cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
