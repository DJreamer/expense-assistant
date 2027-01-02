"""Validated public Python contracts. The HTTP surface never accepts TrustedContext."""

from datetime import date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from knowledge_ingestion.domain import Link, Standard

from .domain import Fee, Topic

ID = Annotated[str, Field(min_length=1, max_length=100)]
Label = Annotated[str, Field(max_length=80)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TrustedContext(Contract):
    request_id: ID
    trace_id: ID
    caller: Literal["M04", "M09", "DEBUG"]
    actor_id: ID
    employee_id: ID
    scope: ID
    request_time: AwareDatetime
    timezone: str = "Asia/Shanghai"
    employee_grade: Label = ""

    @field_validator("timezone")
    @classmethod
    def zone(cls, v):
        try:
            ZoneInfo(v)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("无效时区") from exc
        return v

    @property
    def today(self):
        return self.request_time.astimezone(ZoneInfo(self.timezone)).date()


class BusinessContext(Contract):
    employee_id: ID
    trip_id: ID | None = None
    task_id: ID | None = None
    expense_date: date | None = None
    end_date: date | None = None
    city: Label = ""
    province: Label = ""
    grade: Label = ""
    source: Literal["TRIP", "HR", "OA", "FIXTURE"]
    verified: bool = False


class ConversationContext(Contract):
    employee_id: ID
    conversation_id: ID
    trip_id: ID | None = None
    task_id: ID | None = None
    updated_at: AwareDatetime
    city: Label = ""
    expense_date: date | None = None
    end_date: date | None = None
    scenario_grade: Label = ""
    targets: list[tuple[Topic, Fee]] = Field(default_factory=list, max_length=12)
    missing_fields: list[str] = Field(default_factory=list)


class PolicyQuestionRequest(Contract):
    trusted_context: TrustedContext
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: ID | None = None
    conversation: ConversationContext | None = None
    business: BusinessContext | None = None


class Citation(Contract):
    citation_id: str
    release_id: int
    entry_id: int
    code: str
    title: str
    version: str
    path: str
    pages: list[int]
    excerpts: list[str]
    evidence_url: str


class AnswerItem(Contract):
    item_id: str
    topic: Topic
    status: Literal["ANSWERED", "NEEDS_INPUT", "NO_BASIS", "CONFLICT", "OUT_OF_SCOPE"]
    answer_text: str
    citation_ids: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    reason_code: str | None = None
    applicable_date: date | None = None


class PolicyAnswerResponse(Contract):
    request_id: ID
    status: Literal[
        "ANSWERED", "PARTIAL", "NEEDS_INPUT", "NO_BASIS", "CONFLICT", "OUT_OF_SCOPE"
    ]
    release_id: int | None
    answer: str
    items: list[AnswerItem]
    citations: list[Citation]
    missing_fields: list[str]
    clarification: str | None = None
    warnings: list[dict]
    context_update: ConversationContext | None = None


class FactSource(Contract):
    source: Literal[
        "HR",
        "TRIP",
        "OA",
        "RECEIPT",
        "VERIFIED_CITY",
        "EMPLOYEE",
        "ASSUMPTION",
        "FIXTURE",
    ]
    verified: bool = False


class ExpenseQueryLine(Contract):
    line_id: ID
    fee: Fee
    expense_date: date
    grade: Label = ""
    city: Label = ""
    province: Label = ""
    fact_sources: dict[Literal["expense_date", "grade", "city", "province"], FactSource]

    @model_validator(mode="after")
    def sources_present(self):
        for name in ("expense_date", "grade", "city", "province"):
            if getattr(self, name) and name not in self.fact_sources:
                raise ValueError(f"缺少 {name} 来源")
        if self.city == "*" or self.grade == "*" or self.province == "*":
            raise ValueError("不允许传通配符")
        return self


class PolicyBasisRequest(Contract):
    trusted_context: TrustedContext
    purpose: Literal["ESTIMATE", "PRECHECK"]
    lines: list[ExpenseQueryLine] = Field(min_length=1, max_length=100)
    trip_id: ID | None = None
    task_id: ID | None = None
    business: BusinessContext | None = None

    @model_validator(mode="after")
    def unique(self):
        if len({line.line_id for line in self.lines}) != len(self.lines):
            raise ValueError("明细编号重复")
        return self


class Evidence(Contract):
    evidence_id: str
    release_id: int
    entry_id: int
    item_key: str
    code: str
    title: str
    version: str
    path: str
    body: str
    spec: Standard | None
    scope: str
    starts: date
    ends: date | None = None
    links: list[Link]
    locations: list[dict]
    replaced_basis: dict | None = None


class MatchedStandard(Standard):
    evidence_id: str


class CoverageResult(Contract):
    requirement_id: str
    category: str
    required: bool
    status: Literal["COVERED", "MISSING", "CONFLICT", "NOT_APPLICABLE"]
    evidence_ids: list[str]
    reason: str | None = None


class PolicyBasisLine(Contract):
    line_id: ID
    fee: Fee
    expense_date: date
    status: Literal["READY", "NEEDS_INPUT", "NO_BASIS", "INCOMPLETE", "CONFLICT"]
    standard: MatchedStandard | None
    city_basis: MatchedStandard | None
    clauses: list[str]
    coverage: list[CoverageResult]
    missing_fields: list[str]
    issues: list[str]
    basis_hash: str
    hash_version: int
    coverage_version: str


class PolicyBasisResponse(Contract):
    request_id: ID
    release_id: int | None
    status: Literal["READY", "PARTIAL", "UNRESOLVED"]
    lines: list[PolicyBasisLine]
    evidence: list[Evidence]
    warnings: list[dict]
