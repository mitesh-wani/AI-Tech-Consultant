# Why: defines strict Pydantic schemas for email inputs, triage classifications, and reply drafts.

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Category = Literal[
    "how_to",
    "new_project",
    "refund",
    "complaint",
    "quote",
    "follow_up",
    "other",
]


class EmailInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    from_addr: str = Field(alias="from")
    subject: str
    body: str
    true_category: Category | None = None


class Classification(BaseModel):
    category: Category
    intent: str
    urgency: int = Field(ge=1, le=3)
    sentiment: str
    needs_kb: bool
    risk: Literal["low", "medium", "high"]
    injection_suspected: bool


class Draft(BaseModel):
    subject: str
    body: str
    kb_sources: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    escalate: bool


class ProcessedEmail(BaseModel):
    email_id: str
    draft_id: int | None = None
    classification: Classification
    draft: Draft
    rules_version: int = 0
    status: str = "pending"
    latency_ms: float
    cost_usd: float
