"""Conservative claim validation: exact approved sentences with complete reference sets."""

from .schemas import Citation


def checked_order(expected, reply, trace):
    if reply is None:
        return expected
    claims = reply.get("claims")
    if (
        set(reply) == {"claims"}
        and isinstance(claims, list)
        and len(claims) == len(expected)
        and all(isinstance(c, dict) and c in expected for c in claims)
        and all(c in claims for c in expected)
    ):
        return claims
    trace.warn("UNSUPPORTED_CLAIM")
    return expected


def cite(e, locations, release_id, number):
    return Citation(
        citation_id=f"C{number}",
        release_id=release_id,
        entry_id=e["entry_id"],
        code=e["code"],
        title=e["title"],
        version=e["version"],
        path=e["path"],
        pages=sorted({l["page"] for l in locations if not l["locator"].get("role")}),
        excerpts=[l["original"] for l in locations if not l["locator"].get("role")],
        evidence_url=f"/api/evidence/{release_id}/{e['entry_id']}",
    )
