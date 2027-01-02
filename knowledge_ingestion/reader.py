"""Public read-only API for the modular monolith. Never accepts a client release ID."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from . import indexing, published
from .db import check, rows
from .domain import Standard, clean
from .tables import TIERS, amounts


def supports_standard(entry, sources):
    """Verify the value, row and column together, even when two cells show the same price."""
    standard = Standard.model_validate(entry["spec"])
    cells = [s for s in sources if "row" in s["locator"]]
    if not cells:
        text = clean("".join(s["original"] for s in sources))
        if standard.kind != "LIMIT":
            return False
        if standard.mode == "ACTUAL":
            return "实报实销" in text
        return any(
            Decimal(value) * 100 == standard.fen
            for value in re.findall(r"(?<![\d.])(\d+(?:\.\d{1,2})?)元", text)
        )
    if len(cells) != 3 or any(s["locator"].get("box") != s["box"] for s in cells):
        return False
    value, row, heading = [clean(s["original"]) for s in cells]
    if standard.kind == "CITY":
        name = "其他城市" if standard.city == "*" else standard.city
        return (
            row == standard.province
            and TIERS.get(heading) == standard.tier
            and name in re.split("[、,，]", value)
        )
    grade = "其他" if row == "其他员工" else row
    if standard.kind == "SEAT":
        return (
            grade == standard.grade
            and heading == {"TRAIN": "火车", "FLIGHT": "飞机"}[standard.expense]
            and value == clean(standard.seat)
        )
    matched = (
        (row == standard.city and heading == standard.grade)
        if standard.city
        else (grade == standard.grade and TIERS.get(heading) == standard.tier)
    )
    price = amounts(value)
    return bool(
        matched
        and price
        and price["mode"] == standard.mode
        and price.get("fen") == standard.fen
    )


@dataclass(frozen=True)
class Query:
    day: date
    fee: str
    grade: str = ""
    city: str = ""
    verified_province: str = ""


@dataclass(frozen=True)
class Snapshot:
    scope: str
    release_id: int | None
    model: str | None


class Reader:
    def __init__(self, db):
        self.db = db

    def pin(self, scope: str) -> Snapshot:
        check(bool(scope), "缺少制度范围", 403)
        with self.db.connect() as conn:
            data = rows(conn, "SELECT id, model FROM policy_release WHERE active")
        return (
            Snapshot(scope, data[0]["id"], data[0]["model"])
            if data
            else Snapshot(scope, None, None)
        )

    def _valid(self, conn, snap, day):
        if snap.release_id is None:
            return []
        check(
            rows(conn, "SELECT 1 FROM policy_release WHERE id=:r", r=snap.release_id),
            "发布批次不可用",
            503,
        )
        return published.valid(conn, snap.release_id, snap.scope, day)

    def entries(self, snap: Snapshot, day: date) -> list[dict]:
        """The complete in-scope catalogue, including independent clauses and typed links."""
        with self.db.connect() as conn:
            return self._valid(conn, snap, day)

    def batch(self, snap: Snapshot, queries: list[Query]) -> list[dict]:
        check(1 <= len(queries) <= 100, "批量查询须含 1 至 100 条", 422)
        results = []
        with self.db.connect() as conn:
            dates = {}
            for position, q in enumerate(queries):
                if q.day not in dates:
                    dates[q.day] = self._valid(conn, snap, q.day)
                results.append(
                    published.match(
                        dates[q.day],
                        snap.release_id,
                        snap.scope,
                        q.day,
                        q.fee,
                        q.grade,
                        q.city,
                        q.verified_province,
                    )
                )
                results[-1]["position"] = position
        return results

    def boundaries(
        self, snap: Snapshot, after: date, until: date | None = None
    ) -> list[date]:
        # Also include end dates. A temporary notice may restore the previous standard.
        with self.db.connect() as conn:
            return [
                x["day"]
                for x in rows(
                    conn,
                    """
                SELECT DISTINCT b.day FROM policy_release_item i CROSS JOIN LATERAL
                (VALUES (lower(i.validity)), (upper(i.validity))) AS b(day)
                WHERE i.release_id=:rid AND (i.scope='*' OR i.scope=:scope)
                AND b.day>:after AND (CAST(:until AS date) IS NULL OR b.day<=:until)
                ORDER BY b.day LIMIT 101""",
                    rid=snap.release_id,
                    scope=snap.scope,
                    after=after,
                    until=until,
                )
            ]

    def sources(self, snap: Snapshot, ids: list[int]) -> dict[int, list[dict]]:
        with self.db.connect() as conn:
            return published.evidence_many(conn, snap.release_id, ids, snap.scope)

    def search(
        self,
        snap: Snapshot,
        day: date,
        query: str,
        fee: str | None,
        semantic: bool,
        limit: int,
    ) -> list[dict]:
        check(0 < len(query.strip()) <= 160, "检索词长度不符", 422)
        if snap.release_id is None:
            return []
        # Do not hold a pooled connection during CPU inference.
        if semantic:
            check(snap.model == indexing.MODEL, "编码模型与发布索引不一致", 503)
        vector = indexing.vector(query, True) if semantic else None
        with self.db.connect() as conn:
            return published.search(
                conn,
                snap.scope,
                day,
                query,
                semantic,
                rid=snap.release_id,
                fee=fee,
                limit=limit,
                embedding=vector,
            )["hits"]
