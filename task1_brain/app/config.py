# Why: centralizes environment-driven model names and crawler limits so nothing is hardcoded.

import os
from pydantic import BaseModel


class Settings(BaseModel):
    vision_model: str = os.getenv("VISION_MODEL", "claude-sonnet-4-20250514")
    answer_model: str = os.getenv("ANSWER_MODEL", "claude-sonnet-4-20250514")
    judge_model: str = os.getenv("JUDGE_MODEL", "claude-3-5-haiku-latest")
    crawl_delay: float = float(os.getenv("CRAWL_DELAY", "1.0"))
    concurrency: int = int(os.getenv("CONCURRENCY", "2"))
    crawler_contact_email: str = os.getenv("CRAWLER_CONTACT_EMAIL", "admin@example.com")
    db_path: str = os.getenv("BRAIN_DB_PATH", "brain.db")


def get_settings() -> Settings:
    return Settings()
