import asyncio
import json
from fastapi.responses import StreamingResponse
import subprocess
from typing import Literal

from repoagent.api.tasks import QueueBusy, TaskStore
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from openai import APIError, APITimeoutError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from repoagent.agent.explore import build_tools
from repoagent.agent.reliable import run
from repoagent.api.github import RepoBusy, RepoCache, repo_id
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
    app.state.registry = build_tools(ROOT)
    app.state.cache = RepoCache()
    app.state.tasks = TaskStore(workers=2, max_pending=8, keep=100)
    try:
        yield
    finally:
        # 等待已接收的任务完成，不阻塞事件循环。
        await asyncio.to_thread(app.state.tasks.close)


app = FastAPI(title="RepoAgent API", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/agent/run", response_model=AgentResponse)
def run_agent(body: AgentRequest, request: Request):
    return execute(body, request.app.state, uuid4().hex)


def execute(body: AgentRequest, state, request_id: str) -> AgentResponse:
    key, registry, commit, hit, skipped = "local", state.registry, None, True, 0

    # 同步接口没有关联的后台任务，仍然沿用原来的 run 调用。
    def emit(kind, **fields):
        state.tasks.publish(request_id, kind, **fields)

    background = state.tasks.get(request_id) is not None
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

    llm = LLMClient()
    try:
        if background:
            emit("ready", repo_id=key, cache_hit=hit)
            answer, trace = run(
                body.question, llm, registry, emit=emit,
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
        request_id=request_id, repo_id=key, commit=commit, cache_hit=hit,
        skipped_files=skipped, answer=answer, steps=len(trace), usage=llm.get_usage(),
    )


class TaskStatus(BaseModel):
    task_id: str
    status: Literal["queued", "running", "succeeded", "failed"]
    result: AgentResponse | None = None
    error: str | None = None


@app.post("/agent/tasks", status_code=202)
def submit_task(body: TaskRequest, request: Request) -> dict[str, str]:
    state = request.app.state
    try:
        # 只传入已校验的参数和应用状态，不把 HTTP 请求对象带到后台。
        task_id = state.tasks.submit(lambda tid: execute(body, state, tid))
    except QueueBusy as exc:
        raise HTTPException(503, "任务已满，请稍后重试",
                            headers={"Retry-After": "5"}) from exc
    url = f"/agent/tasks/{task_id}"
    return {"task_id": task_id, "status_url": url, "events_url": url + "/events"}


@app.get("/agent/tasks/{task_id}", response_model=TaskStatus)
def get_task(task_id: str, request: Request):
    future = request.app.state.tasks.get(task_id)
    if future is None:
        raise HTTPException(404, "任务不存在或已被淘汰")
    return describe(task_id, future)


def describe(task_id, future):
    if not future.done():
        return TaskStatus(task_id=task_id, status="running" if future.running() else "queued")

    # 先检查 done()，再取结果，避免查询接口一直等待模型。
    try:
        result = future.result()
    except HTTPException as exc:
        return TaskStatus(task_id=task_id, status="failed", error=str(exc.detail))
    except Exception:
        return TaskStatus(task_id=task_id, status="failed", error="任务执行异常")
    return TaskStatus(task_id=task_id, status="succeeded", result=result)


def frame(number, event):
    data = json.dumps(event, ensure_ascii=False)
    return f"id: {number}\nevent: {event['kind']}\ndata: {data}\n\n"


async def stream(task_id, source, cursor):
    future, read = source
    idle = 0
    while True:
        batch, done = read(cursor)
        for event in batch:
            cursor += 1
            yield frame(cursor, event)
        if done:
            status = describe(task_id, future)
            yield frame(cursor + 1, {"kind": status.status, **status.model_dump()})
            return
        idle = 0 if batch else idle + 1
        if idle >= 150:
            yield ": keep-alive\n\n"
            idle = 0
        # 每 100ms 检查进程内日志，等待时让出事件循环。
        await asyncio.sleep(0.1)


@app.get("/agent/tasks/{task_id}/events", response_class=StreamingResponse)
async def task_events(task_id: str, request: Request):
    source = request.app.state.tasks.stream_source(task_id)
    if source is None:
        raise HTTPException(404, "任务不存在或已被淘汰")
    raw = request.headers.get("last-event-id", "0")
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 12:
        raise HTTPException(400, "无效的事件编号")
    cursor = int(raw)
    events, done = source[1](0)
    if done and cursor == len(events) + 1:
        from fastapi import Response
        return Response(status_code=204)
    if cursor > len(events):
        raise HTTPException(400, "事件编号超出范围")
    return StreamingResponse(
        stream(task_id, source, cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
