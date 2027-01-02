"""Request-scoped M07 adapter. Never reuse data across authorisations."""

from functools import partial

from anyio import to_thread

from knowledge_ingestion import published
from knowledge_ingestion.reader import Query

from ..domain import PolicyError


class Session:
    def __init__(self, reader, limits):
        self.reader = reader
        self.limits = limits
        self.catalogs = {}
        self.locations = {}

    async def call(self, fn, *args, semantic=False):
        try:
            return await to_thread.run_sync(
                partial(fn, *args),
                abandon_on_cancel=True,
                limiter=self.limits[int(semantic)],
            )
        except TimeoutError as exc:
            raise PolicyError("TIMEOUT", 504) from exc
        except Exception as exc:
            raise PolicyError() from exc

    async def pin(self, scope):
        self.snap = await self.call(self.reader.pin, scope)
        if self.snap.scope != scope:
            raise PolicyError("FORBIDDEN", 403)

    async def catalogue(self, day):
        if day not in self.catalogs:
            records = await self.call(self.reader.entries, self.snap, day)
            if any(
                e["scope"] not in ("*", self.snap.scope)
                or e["starts"] > day
                or (e["ends"] and e["ends"] <= day)
                for e in records
            ):
                raise PolicyError("INVALID_CATALOGUE")
            self.catalogs[day] = records
        return self.catalogs[day]

    async def cities(self, day, city, province):
        return published.city_matches(await self.catalogue(day), city, province)

    async def resolve(self, q: Query):
        catalogue = await self.catalogue(q.day)
        return published.match(
            catalogue,
            self.snap.release_id,
            self.snap.scope,
            q.day,
            q.fee,
            q.grade,
            q.city,
            q.verified_province,
        )

    async def batch(self, queries):
        out = await self.call(self.reader.batch, self.snap, queries)
        if len(out) != len(queries) or any(
            (r["release_id"], r["day"], r["fee"])
            != (self.snap.release_id, q.day, q.fee)
            or r.get("position") != pos
            for pos, (r, q) in enumerate(zip(out, queries))
        ):
            raise PolicyError("BATCH_MISMATCH")
        for q, r in zip(queries, out):
            if any(
                e["scope"] not in ("*", self.snap.scope)
                or e["starts"] > q.day
                or (e["ends"] and e["ends"] <= q.day)
                for e in proof(r)
            ):
                raise PolicyError("INVALID_CATALOGUE")
        return out

    async def locate(self, records):
        ids = sorted({e["entry_id"] for e in records} - self.locations.keys())
        if not ids:
            return
        sources = await self.call(self.reader.sources, self.snap, ids)
        for i in ids:
            self.locations[i] = sources.get(i, [])

    async def boundaries(self, start, end):
        days = await self.call(self.reader.boundaries, self.snap, start, end)
        if len(days) > 99:
            raise PolicyError("TOO_MANY_PERIODS")
        return days

    async def search(self, day, query, fee, semantic, limit):
        return await self.call(
            self.reader.search,
            self.snap,
            day,
            query,
            fee,
            semantic,
            limit,
            semantic=semantic,
        )


def proof(row):
    return list(
        {
            e["entry_id"]: e
            for e in (
                row.get("city_basis"),
                row.get("standard"),
                *row["clauses"],
                *row.get("conflicts", []),
            )
            if e
        }.values()
    )
