"""PostgreSQL 连接与映射。表结构由 infra/schema.sql 创建。"""

from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, DateTime, ForeignKey, Text, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

ROOT = Path(__file__).resolve().parents[2]


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / "infra" / ".env.postgres", hide_input_in_errors=True
    )
    postgres_password: SecretStr
    # 本机使用映射端口，Compose 容器通过服务名和内部端口连接。
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=55432, ge=1, le=65535)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)


class AgentTask(Base):
    __tablename__ = "agent_tasks"

    task_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.user_id"))
    repo_id: Mapped[str] = mapped_column(Text)
    question: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="queued")
    # 排队和运行期间，数据库的检查约束要求这里是 SQL NULL。
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


def make_sessions():
    settings = DatabaseSettings()
    url = URL.create(
        "postgresql+psycopg",
        username="repoagent",
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database="repoagent",
    )
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    return sessionmaker(bind=engine)
