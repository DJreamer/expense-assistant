"""Versioned checklist and source verification. No semantic-score or model shortcut."""

import hashlib
from collections import defaultdict

from knowledge_ingestion.domain import Standard, clean
from knowledge_ingestion.reader import supports_standard

from .adapters.published import proof
from .config import resource
from .schemas import CoverageResult, Evidence, MatchedStandard, PolicyBasisLine

CONFIG = resource("requirements.json")
RULES = {r["id"]: r for r in CONFIG["requirements"]}


def text_hash(value):
    return hashlib.sha256(clean(value).encode()).hexdigest()


def key_of(e):
    return e["key"].partition(":条款:")[2] or e["key"]


def checked(e):
    """Only reviewed immutable texts may discharge a named policy requirement."""
    if e["spec"]:
        standard = Standard.model_validate(e["spec"])
        if standard.key() != e["key"] or clean(standard.describe()) != clean(e["body"]):
            return False
    return e["document_digest"] == CONFIG["document_sha256"] and CONFIG[
        "reviewed_text"
    ].get(key_of(e)) == text_hash(e["body"])


def located(e, locations):
    locs = locations.get(e["entry_id"])
    if not locs or not any(not l["locator"].get("role") for l in locs):
        return False
    primary = [l for l in locs if not l["locator"].get("role")]
    if e["spec"]:
        if not supports_standard(e, primary):
            return False
    else:
        original = clean("".join(l["original"] for l in primary))
        if not clean(e["body"]) or clean(e["body"]) not in original:
            return False
    return all(
        l["page"] > 0
        and l["original"].strip()
        and l["original"] != "表格请向财务核实"
        and l["version"] == e["version"]
        and l["code"] == e["code"]
        and len(l["box"]) == 4
        for l in locs
    )


def expand(records, roots):
    """Follow all typed links, preserving cycles once and detecting broken obligations."""
    lookup = defaultdict(list)
    for e in records:
        lookup[e["key"]].append(e)
    todo = list(reversed(roots))
    result = {}
    issues = set()
    while todo:
        e = todo.pop()
        if e["entry_id"] in result:
            continue
        result[e["entry_id"]] = e
        for link in e["links"]:
            targets = lookup[link["key"]]
            if not targets and link["kind"] != "REFERENCE":
                issues.add("MISSING_REQUIRED_LINK")
            elif len(targets) > 1:
                issues.add("LINK_CONFLICT")
            else:
                todo.extend(targets)
    return list(result.values()), issues


def is_applicable(rule, line, row):
    fee = line.fee
    if rule["kind"] in ("参考", "边界"):
        return False
    city = (row.get("city_basis") or {}).get("spec") or {}
    spec = (row.get("standard") or {}).get("spec") or {}
    grade = spec.get("grade", "")
    grades = Standard.model_validate(spec).grades if spec else set()
    senior = {"M5", "M4", "M3", "P5", "P6"}
    return {
        "DRIVER": fee in ("LOCAL_TRANSPORT", "MEAL_ALLOWANCE"),
        "ALLOWANCE": fee == "MEAL_ALLOWANCE",
        "TAXI": fee == "LOCAL_TRANSPORT",
        "NAMED": city.get("city") != "*",
        "FALLBACK": city.get("city") in ("*", None),
        "CAPPED": spec.get("mode") != "ACTUAL",
        "LIMITED": grade != "M5",
        "OTHER": not grades or not grades <= senior,
        "SENIOR": not grades or bool(grades & senior),
    }.get(rule.get("when"), True)


def named(records):
    by_key = defaultdict(list)
    for e in records:
        if checked(e):
            by_key[key_of(e)].append(e)
    return by_key


def collect(rule, by_key, standard, city):
    found = []
    conflict = False
    missing = False
    for key in rule["all"]:
        if key in ("@standard", "@city"):
            entry = city if key == "@city" else standard
            matches = [entry] if entry else []
        elif key in ("@seat", "@flight"):
            matches = [standard] if standard and checked(standard) else []
        else:
            matches = by_key.get(key, [])
        missing |= not matches
        conflict |= len(matches) > 1
        found.extend(matches)
    return found, missing, conflict


def convert(e, session, number):
    return Evidence(
        evidence_id=f"E{number}",
        release_id=session.snap.release_id,
        entry_id=e["entry_id"],
        item_key=e["key"],
        locations=session.locations[e["entry_id"]],
        **{
            k: e[k]
            for k in (
                "code",
                "title",
                "version",
                "path",
                "body",
                "spec",
                "scope",
                "starts",
                "ends",
                "links",
                "replaced_basis",
            )
        },
    )


def assess(line, row, session, pool, extra_missing):
    records = proof(row)
    std = row["standard"]
    city = row.get("city_basis")
    _, issues = expand(records, records)
    by_key = named(records)
    refs = {}
    for e in records:
        eid = e["entry_id"]
        if not located(e, session.locations):
            issues.add("MISSING_SOURCE")
            continue
        if eid not in pool:
            pool[eid] = convert(e, session, len(pool) + 1)
        refs[eid] = pool[eid].evidence_id
    coverage = []
    for rid, rule in RULES.items():
        if "*" not in rule["fees"] and line.fee not in rule["fees"]:
            continue
        required = is_applicable(rule, line, row)
        found, missing, conflict = collect(rule, by_key, std, city)
        ids = list(
            dict.fromkeys(refs[e["entry_id"]] for e in found if e["entry_id"] in refs)
        )
        missing |= any(e["entry_id"] not in refs for e in found)
        if not required:
            state = "NOT_APPLICABLE"
            ids = []
        elif conflict or (row["status"] == "AMBIGUOUS" and "@standard" in rule["all"]):
            state = "CONFLICT"
            issues.add("STANDARD_CONFLICT")
        elif missing:
            state = "MISSING"
            issues.add("MISSING_REQUIRED_CLAUSE")
        else:
            state = "COVERED"
        coverage.append(
            CoverageResult(
                requirement_id=rid,
                category=rule["kind"],
                required=required,
                status=state,
                evidence_ids=ids,
                reason={
                    "MISSING": "UNVERIFIED_OR_MISSING",
                    "NOT_APPLICABLE": "OUTSIDE_LINE",
                    "CONFLICT": "MULTIPLE_MATCHES",
                }.get(state),
            )
        )
    missing = sorted(set(row.get("missing", [])) | set(extra_missing))
    if row["status"] == "AMBIGUOUS" or {"STANDARD_CONFLICT", "LINK_CONFLICT"} & issues:
        status = "CONFLICT"
        issues.add("STANDARD_CONFLICT")
    elif missing:
        status = "NEEDS_INPUT"
        issues.update(
            "CITY_UNVERIFIED" if k == "verified_city" else "MISSING_" + k.upper()
            for k in missing
        )
    elif row["status"] != "OK" or not std:
        status = "NO_BASIS"
        issues.add("NO_STANDARD")
    else:
        status = "INCOMPLETE" if issues else "READY"

    def fact(e):
        if e and e["entry_id"] in refs:
            return MatchedStandard(**e["spec"], evidence_id=refs[e["entry_id"]])

    return PolicyBasisLine(
        line_id=line.line_id,
        fee=line.fee,
        expense_date=line.expense_date,
        status=status,
        standard=fact(std),
        city_basis=fact(city),
        clauses=[refs[e["entry_id"]] for e in row["clauses"] if e["entry_id"] in refs],
        coverage=coverage,
        missing_fields=missing,
        issues=sorted(issues),
        basis_hash=row["basis_hash"],
        hash_version=row["hash_version"],
        coverage_version=CONFIG["version"],
    )
