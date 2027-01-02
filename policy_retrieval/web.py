"""Development-only routes. Real employee access goes through M04 or M09."""

from dataclasses import asdict
from datetime import UTC, date, datetime
from typing import Literal
from uuid import uuid4

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import Field

from knowledge_ingestion.web import require_admin

from .config import ROOT
from .domain import Fee, PolicyError, Trace
from .schemas import (
    Contract,
    ConversationContext,
    ExpenseQueryLine,
    FactSource,
    PolicyBasisRequest,
    PolicyQuestionRequest,
    TrustedContext,
)


class Persona(Contract):
    profile: Literal["staff", "manager", "senior", "executive"] = "staff"
    clock: Literal["today", "2026-06-26", "2026-07-02"] = "today"


class Ask(Persona):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: str = Field(default="default", min_length=1, max_length=64)
    reset: bool = False


class DemoLine(Contract):
    line_id: str = Field(min_length=1, max_length=100)
    fee: Fee
    city: str = Field(default="", max_length=80, pattern=r"^[^*]*$")
    expense_date: date


class Basis(Persona):
    purpose: Literal["PRECHECK", "ESTIMATE"] = "PRECHECK"
    lines: list[DemoLine] = Field(min_length=1, max_length=100)


PROFILES = {"staff": "其他", "manager": "M4", "senior": "P5", "executive": "M5"}


def identity(payload, user):
    stamp = (
        datetime.now(UTC)
        if payload.clock == "today"
        else datetime.fromisoformat(payload.clock + "T12:00:00+08:00")
    )
    actor = user["name"] + "." + payload.profile
    return TrustedContext(
        request_id=uuid4().hex,
        trace_id=uuid4().hex,
        caller="DEBUG",
        actor_id=actor,
        employee_id=actor,
        scope=user["scope"],
        request_time=stamp,
        employee_grade=PROFILES[payload.profile],
    )


def attach(app, service):
    templates = Jinja2Templates(directory=ROOT / "templates")

    @app.exception_handler(PolicyError)
    async def failure(req, exc):
        return JSONResponse(
            {
                "error_code": exc.code,
                "message": "服务暂不可用，请稍后重试。"
                if exc.status >= 500
                else "无权使用该功能。",
                "retryable": exc.status >= 500,
                "trace_id": getattr(req.state, "policy_trace", uuid4().hex),
            },
            status_code=exc.status,
        )

    @app.get("/policy")
    def console(request: Request, user=require_admin):
        return templates.TemplateResponse(
            request=request, name="policy.html", context={"profiles": PROFILES}
        )

    @app.get("/policy/console.js")
    def script(user=require_admin):
        return FileResponse(
            ROOT / "templates" / "console.js", media_type="text/javascript"
        )

    @app.post("/api/v1/policy/ask")
    async def ask(
        request: Request, data: Ask, user=require_admin, diagnostics: bool = False
    ):
        ctx = identity(data, user)
        request.state.policy_trace = ctx.trace_id
        trace = Trace()
        old = request.session.get("policy")
        context = None
        if (
            old
            and not data.reset
            and old["employee_id"] == ctx.employee_id
            and old["conversation_id"] == data.conversation_id
        ):
            context = ConversationContext.model_validate(old)
        result = await service.ask_policy(
            PolicyQuestionRequest(
                trusted_context=ctx,
                question=data.question,
                conversation_id=data.conversation_id,
                conversation=context,
            ),
            trace=trace,
        )
        if result.context_update:
            request.session["policy"] = result.context_update.model_dump(mode="json")
        else:
            request.session.pop("policy", None)
        out = result.model_dump(mode="json")
        if diagnostics:
            out["diagnostics"] = asdict(trace)
        return out

    @app.post("/api/v1/policy/basis")
    async def basis(request: Request, data: Basis, user=require_admin):
        ctx = identity(data, user)
        request.state.policy_trace = ctx.trace_id
        if len({x.line_id for x in data.lines}) != len(data.lines):
            return JSONResponse({"detail": "明细编号重复"}, 422)
        lines = []
        for line in data.lines:
            src = FactSource(source="FIXTURE", verified=True)
            lines.append(
                ExpenseQueryLine(
                    **line.model_dump(),
                    grade=ctx.employee_grade,
                    fact_sources={k: src for k in ("expense_date", "city", "grade")},
                )
            )
        return await service.get_policy_basis(
            PolicyBasisRequest(trusted_context=ctx, purpose=data.purpose, lines=lines)
        )
