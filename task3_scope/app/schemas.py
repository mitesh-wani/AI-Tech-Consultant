# Why: defines strict Pydantic schemas for extracted requirements, KB config checks,
# task estimates, versioned draft scopes, and proposal outputs.

from typing import Literal

from pydantic import BaseModel, Field


class Requirement(BaseModel):
    id: str
    text: str
    quote: str
    vague: bool


class Question(BaseModel):
    text: str
    why: str


class ConfigCheck(BaseModel):
    requirement_id: str
    can_use_existing_setting: bool
    setting_name: str
    kb_source_url: str
    note: str


class Task(BaseModel):
    id: str
    requirement_id: str
    title: str
    hours_low: float
    hours_high: float
    assumptions: str


class Scope(BaseModel):
    version: int = 1
    requirements: list[Requirement]
    tasks: list[Task]
    total_hours_low: float
    total_hours_high: float
    status: Literal["draft", "approved"] = "draft"


class RequirementList(BaseModel):
    requirements: list[Requirement] = Field(default_factory=list)


class QuestionList(BaseModel):
    questions: list[Question] = Field(default_factory=list)


class EstimateAndReview(BaseModel):
    tasks: list[Task] = Field(default_factory=list)
    review_flags: list[str] = Field(default_factory=list)


class ProposalOutput(BaseModel):
    proposal_md: str


class ScopeResult(BaseModel):
    scope: Scope
    questions: list[Question]
    config_checks: list[ConfigCheck]
    review_flags: list[str]
    proposal_md: str
