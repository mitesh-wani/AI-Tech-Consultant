# Why: centralizes environment-driven model names and crawler limits so nothing is hardcoded.

import os
from pathlib import Path

from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parents[1]


def _env_path(env_var: str, default_relative: str) -> str:
    raw = os.getenv(env_var)
    if not raw:
        return str(BASE_DIR / default_relative)
    path = Path(raw)
    return str(path if path.is_absolute() else (BASE_DIR / path).resolve())


class Settings(BaseModel):
    vision_model: str = Field(default_factory=lambda: os.getenv("VISION_MODEL", "claude-sonnet-4-20250514"))
    answer_model: str = Field(default_factory=lambda: os.getenv("ANSWER_MODEL", "claude-sonnet-4-20250514"))
    judge_model: str = Field(default_factory=lambda: os.getenv("JUDGE_MODEL", "claude-3-5-haiku-latest"))
    crawl_delay: float = Field(default_factory=lambda: float(os.getenv("CRAWL_DELAY", "1.0")))
    concurrency: int = Field(default_factory=lambda: int(os.getenv("CONCURRENCY", "2")))
    crawler_contact_email: str = Field(default_factory=lambda: os.getenv("CRAWLER_CONTACT_EMAIL", "admin@example.com"))
    db_path: str = Field(default_factory=lambda: _env_path("BRAIN_DB_PATH", "brain.db"))
    data_dir: str = Field(default_factory=lambda: _env_path("DATA_DIR", "data"))
    chroma_dir: str = Field(default_factory=lambda: _env_path("CHROMA_DIR", "data/chroma"))
    embedding_model: str = Field(default_factory=lambda: os.getenv("EMBEDDING_MODEL", "chroma-default"))
    chunker_version: str = Field(default_factory=lambda: os.getenv("CHUNKER_VERSION", "v1"))


def get_settings() -> Settings:
    return Settings()
