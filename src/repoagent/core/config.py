from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    llm_api_key: SecretStr
    llm_base_url: str
    llm_model: str
    repoagent_db: bool = False
    repoagent_redis_url: SecretStr | None = None
    repoagent_queue_workers: int = Field(default=2, ge=0, le=8)

    model_config = SettingsConfigDict(
        env_file=(ROOT_DIR / "infra" / ".env.redis", ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
