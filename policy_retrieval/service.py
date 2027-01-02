"""Two async use cases. All state associated with one request is local to the call."""

import asyncio
import hashlib
import logging
import time

from anyio import CapacityLimiter

from knowledge_ingestion.reader import Reader

from .adapters.llm import Model, redact
from .adapters.published import Session, proof
from .answering import answer
from .config import Settings
from .context import authorize, query_line
from .domain import PolicyError, Target, Trace
from .evidence import assess
from .retrieval import GOALS
from .schemas import (
    PolicyAnswerResponse,
    PolicyBasisRequest,
    PolicyBasisResponse,
    PolicyQuestionRequest,
)
from .understanding import understand

LOG = logging.getLogger("expense.policy")


class PolicyService:
    def __init__(
        self, reader: Reader, settings: Settings | None = None, *, transport=None
    ):
        self.reader = reader
        self.settings = settings or Settings.from_env()
        self.model = Model(self.settings, transport)
        self.limits = (CapacityLimiter(8), CapacityLimiter(2))

    async def ask_policy(
        self, request: PolicyQuestionRequest, *, trace: Trace | None = None
    ) -> PolicyAnswerResponse:
        authorize(request, {"M04", "DEBUG"})
        return await self._run(request, trace, self._ask)

    async def get_policy_basis(
        self, request: PolicyBasisRequest, *, trace: Trace | None = None
    ) -> PolicyBasisResponse:
        authorize(request, {"M09", "DEBUG"})
        return await self._run(request, trace, self._basis)

    async def _run(self, req, trace, operation):
        ctx = req.trusted_context
        start = time.perf_counter()
        trace = trace or Trace()
        session = Session(self.reader, self.limits)
        status = "ERROR"
        rid = None
        evidence = []
        try:
            async with asyncio.timeout(self.settings.deadline):
                await session.pin(ctx.scope)
                rid = session.snap.release_id
                out = await operation(req, session, trace)
                status = out.status
                evidence = [
                    e.entry_id
                    for e in (
                        out.citations if hasattr(out, "citations") else out.evidence
                    )
                ]
                return out
        except TimeoutError as exc:
            raise PolicyError("TIMEOUT", 504) from exc
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise PolicyError("INVALID_DEPENDENCY_RESPONSE") from exc
        finally:
            trace.elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            LOG.info(
                "policy request=%s trace=%s caller=%s actor=%s release=%s status=%s entries=%s "
                "plans=%s model=%s calls=%d tokens=%d warnings=%s elapsed_ms=%s",
                ctx.request_id,
                ctx.trace_id,
                ctx.caller,
                hashlib.sha256(ctx.actor_id.encode()).hexdigest()[:12],
                rid,
                status,
                evidence,
                sorted({p["plan"] for p in trace.plans}),
                self.settings.llm_model or "off",
                trace.calls,
                trace.tokens,
                [w["code"] for w in trace.warnings],
                trace.elapsed_ms,
            )

    async def _ask(self, req, session, trace):
        entries = await session.catalogue(req.trusted_context.today)
        cities = {
            e["spec"]["city"] for e in entries if e["spec"] and e["spec"].get("city")
        }
        u = understand(req, self.settings, cities)
        if len(u.targets) == 1 and u.targets[0].topic == "unknown" and not u.missing:
            t = u.targets[0]
            proposed = await self.model.call(
                "understanding",
                {"question": redact(req.question), "topics": list(GOALS)},
                trace,
            )
            if (
                proposed
                and isinstance(proposed.get("topic"), str)
                and proposed["topic"] in GOALS
            ):
                u.targets = [Target(proposed["topic"], t.fee, t.query, "HYBRID")]
        return await answer(req, u, session, self.model, self.settings, trace)

    async def _basis(self, req, session, trace):
        trace.plans.append({"plan": "COMPLETE"})
        queries, missing = zip(*(query_line(line, req) for line in req.lines))
        results = await session.batch(list(queries))
        await session.locate(e for row in results for e in proof(row))
        pool = {}
        lines = [
            assess(line, row, session, pool, m)
            for line, row, m in zip(req.lines, results, missing, strict=True)
        ]
        ready = sum(line.status == "READY" for line in lines)
        status = (
            "READY" if ready == len(lines) else "PARTIAL" if ready else "UNRESOLVED"
        )
        return PolicyBasisResponse(
            request_id=req.trusted_context.request_id,
            release_id=session.snap.release_id,
            status=status,
            lines=lines,
            evidence=list(pool.values()),
            warnings=trace.warnings,
        )
