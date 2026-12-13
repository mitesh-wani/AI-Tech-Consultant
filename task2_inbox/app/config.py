# Why: centralizes environment-driven model names, Task 1 HTTP URL, and SQLite path for task2_inbox.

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
    "gemini-3.5-flash-lite": (0.0, 0.0),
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
    gemini_rpm: int = Field(default_factory=lambda: int(os.getenv("GEMINI_RPM", "12")))
    classify_model: str = Field(default_factory=lambda: os.getenv("CLASSIFY_MODEL", "claude-3-5-haiku-latest"))
    draft_model: str = Field(default_factory=lambda: os.getenv("DRAFT_MODEL", "claude-sonnet-4-20250514"))
    kb_url: str = Field(default_factory=lambda: os.getenv("KB_URL", "http://127.0.0.1:8010"))
    db_path: str = Field(default_factory=lambda: _env_path("INBOX_DB_PATH", "inbox.db"))
    model_prices: dict[str, tuple[float, float]] = Field(default_factory=lambda: dict(MODEL_PRICES_PER_M))


def get_settings() -> Settings:
    return Settings()
