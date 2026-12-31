"""数据库模式下的用户注册、登录与任务归属检查。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from repoagent.db import ROOT, AgentTask, User

router = APIRouter(prefix="/auth", tags=["用户"])
bearer = HTTPBearer(auto_error=False)
passwords = PasswordHash.recommended()
dummy_hash = passwords.hash(uuid4().hex)
TTL = timedelta(minutes=30)


class SigningKey(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / "infra" / ".env.jwt", hide_input_in_errors=True
    )
    jwt_secret: SecretStr = Field(min_length=32)


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(pattern=r"^[a-z0-9_]{3,32}$")
    password: SecretStr = Field(min_length=15, max_length=128)

    @field_validator("username", mode="before")
    @classmethod
    def normalize(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


def database(request: Request):
    if request.app.state.history is None:
        raise HTTPException(503, "请先启用 PostgreSQL")
    return request.app.state.history.sessions


def unauthorized():
    return HTTPException(
        401, "登录凭证无效或已过期", headers={"WWW-Authenticate": "Bearer"}
    )


@router.post("/register", status_code=201)
def register(body: Credentials, sessions: Annotated[sessionmaker, Depends(database)]):
    # 先计算哈希，再占用数据库连接。
    digest = passwords.hash(body.password.get_secret_value())
    user_id = uuid4()
    try:
        with sessions.begin() as session:
            session.add(
                User(user_id=user_id, username=body.username, password_hash=digest)
            )
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(409, "用户名已存在") from None
        raise
    return {"user_id": user_id.hex, "username": body.username}


@router.post("/login")
def login(
    body: Credentials,
    request: Request,
    response: Response,
    sessions: Annotated[sessionmaker, Depends(database)],
):
    with sessions() as session:
        row = session.execute(
            select(User.user_id, User.password_hash).where(
                User.username == body.username
            )
        ).one_or_none()

    digest = row.password_hash if row else dummy_hash
    valid = passwords.verify(body.password.get_secret_value(), digest)
    if not valid or row is None:
        raise unauthorized()

    now = datetime.now(UTC)
    claims = {
        "sub": str(row.user_id),
        "iss": "repoagent",
        "aud": "repoagent-api",
        "iat": now,
        "exp": now + TTL,
    }
    token = jwt.encode(
        claims, request.app.state.jwt_key.get_secret_value(), algorithm="HS256"
    )
    response.headers["Cache-Control"] = "no-store"
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": int(TTL.total_seconds()),
    }


def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> UUID | None:
    # 保留单机离线教学路径。该模式无法读取 PostgreSQL 中的任何任务。
    if request.app.state.history is None:
        return None
    if credentials is None:
        raise unauthorized()
    try:
        claims = jwt.decode(
            credentials.credentials,
            request.app.state.jwt_key.get_secret_value(),
            algorithms=["HS256"],
            issuer="repoagent",
            audience="repoagent-api",
            options={"require": ["sub", "iat", "exp", "iss", "aud"]},
        )
        user_id = UUID(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise unauthorized() from None

    with database(request)() as session:
        if session.get(User, user_id) is None:
            raise unauthorized()
    return user_id


Principal = Annotated[UUID | None, Depends(current_user)]


@router.get("/me")
def me(request: Request, user_id: Principal):
    with database(request)() as session:
        user = session.get(User, user_id)
        if user is None:
            raise unauthorized()
        return {"user_id": user_id.hex, "username": user.username}


def owned_task(task_id: str, request: Request, user_id: Principal) -> str:
    try:
        key = UUID(task_id)
    except ValueError:
        raise HTTPException(404, "任务不存在") from None

    # 在读取缓存、数据库结果或 SSE 事件之前统一检查权限。
    if user_id is not None:
        with database(request)() as session:
            found = session.scalar(
                select(AgentTask.task_id).where(
                    AgentTask.task_id == key,
                    AgentTask.owner_id == user_id,
                )
            )
        if found is None:
            raise HTTPException(404, "任务不存在")
    return key.hex


OwnedTask = Annotated[str, Depends(owned_task)]
