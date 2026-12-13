# Why: centralizes environment-driven model names and crawler limits so nothing is hardcoded.

import os
from pathlib import Path

from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parents[1]


def _load_root_dotenv() -> None:
    env_file = BASE_DIR.parent / ".env"
    if not env_file.exists():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_root_dotenv()


MODEL_PRICES_PER_M: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-20250514": (3.0, 15.0),
    "claude-3-5-sonnet-latest": (3.0, 15.0),
    "claude-3-5-haiku-latest": (0.80, 4.0),
    "claude-haiku-4-5-20251001": (0.80, 4.0),
    "gemini-2.5-flash": (0.0, 0.0),
    "gemini-2.5-pro": (0.0, 0.0),
    "gemini-3.5-flash-lite": {0.0,0.0},
}


def _env_path(env_var: str, default_relative: str) -> str:
    raw = os.getenv(env_var)
    if not raw:
        return str(BASE_DIR / default_relative)
    path = Path(raw)
    return str(path if path.is_absolute() else (BASE_DIR / path).resolve())


class Settings(BaseModel):
    llm_provider: str = Field(default_factory=lambda: os.getenv("LLM_PROVIDER", "anthropic"))
    gemini_model: str = Field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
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
    min_retrieval_score: float = Field(default_factory=lambda: float(os.getenv("MIN_RETRIEVAL_SCORE", "0.015")))
    refresh_hour: int = Field(default_factory=lambda: int(os.getenv("REFRESH_HOUR", "3")))
    refresh_minute: int = Field(default_factory=lambda: int(os.getenv("REFRESH_MINUTE", "0")))
    model_prices: dict[str, tuple[float, float]] = Field(default_factory=lambda: dict(MODEL_PRICES_PER_M))


def get_settings() -> Settings:
    return Settings()
