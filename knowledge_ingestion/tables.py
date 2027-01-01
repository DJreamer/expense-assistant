"""Recover cells using geometric coverage; never forward-fill an unmerged blank."""

import re
from decimal import Decimal

from .domain import Standard, clean

TIERS = {"一线城市": "T1", "二线城市": "T2", "三线城市": "T3", "其他城市": "OTHER"}


def read_grid(table):
    cells = []
    for r, (row, values) in enumerate(zip(table.rows, table.extract())):
        for c, (box, value) in enumerate(zip(row.cells, values)):
            if box:
                cells.append(
                    {"row": r, "col": c, "box": list(box), "value": clean(value)}
                )
    return {
        "cells": cells,
        "y": [row.bbox[1] for row in table.rows],
        "x": [col.bbox[0] for col in table.columns],
    }


def cell(grid, r, c):
    x, y = grid["x"][c] + 1, grid["y"][r] + 1
    for entry in grid["cells"]:
        a, b, d, e = entry["box"]
        if a <= x < d and b <= y < e:
            return entry
    return {"value": "", "row": r, "col": c, "box": None}


def header(grid):
    return [cell(grid, 0, c)["value"] for c in range(len(grid["x"]))]


def ref(block, entry):
    return (block["ordinal"], {k: entry[k] for k in ("row", "col", "box")})


def amounts(value):
    if "实报实销" in value:
        return {"mode": "ACTUAL"}
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?元?", value):
        return None
    return {"mode": "CAP", "fen": int(Decimal(value.rstrip("元")) * 100)}


def facts(block, head_block, context):
    """Yield (standard or None, locators, message) for each domestic fact or unresolved row."""
    g = block["grid"]
    h = head_block["grid"]
    headings = header(h)
    first = headings[0]
    is_city = first in {"省份", "行政区划", "地区"}
    is_grade = first in {"职级", "员工职级"}
    if not is_city and not is_grade and first != "城市":
        yield None, [(block["ordinal"], {})], "未识别的表格，请核实收录范围"
        return
    for r in range(int(head_block is block), len(g["y"])):
        label = cell(g, r, 0)
        name = label["value"]
        if not name:
            yield None, [(block["ordinal"], {"row": r})], "缺少行标题"
            continue
        # A vertical span can continue into a separate explanatory row.
        if label["row"] != r:
            for entry in g["cells"]:
                if entry["row"] == r and entry["value"]:
                    yield None, [ref(block, entry)], entry["value"]
            continue
        seen = set()
        for c, title in enumerate(headings[1:], 1):
            if not title or title in seen or "境外" in title or "轮船" in title:
                continue
            seen.add(title)
            v = cell(g, r, c)
            loc = [ref(block, v), ref(block, label), ref(head_block, cell(h, 0, c))]
            val = v["value"]
            if is_city and title in TIERS:
                for city in filter(None, re.split("[、,，]", val)):
                    yield (
                        Standard(
                            kind="CITY",
                            province=name,
                            city="*" if city == "其他城市" else city,
                            tier=TIERS[title],
                        ),
                        loc,
                        "",
                    )
                continue
            grade = name.removesuffix("员工") if name == "其他员工" else name
            if title in {"飞机", "火车"} and val:
                yield (
                    Standard(
                        kind="SEAT",
                        expense="TRAIN" if title == "火车" else "FLIGHT",
                        grade=grade,
                        seat=val,
                    ),
                    loc,
                    "",
                )
                continue
            value = amounts(val)
            if value and (first == "城市" or (is_grade and title in TIERS)):
                if first == "城市":
                    yield (
                        Standard(
                            kind="LIMIT",
                            expense="HOTEL",
                            grade=title,
                            city=name,
                            unit="人晚" if "人/晚" in context else "间夜",
                            **value,
                        ),
                        loc,
                        "",
                    )
                elif "市内交通" in context or "住宿" in context:
                    hotel = "市内交通" not in context
                    yield (
                        Standard(
                            kind="LIMIT",
                            expense="HOTEL" if hotel else "LOCAL_TRANSPORT",
                            grade=grade,
                            tier=TIERS[title],
                            unit="间夜" if hotel else "天",
                            **value,
                        ),
                        loc,
                        "",
                    )
                else:
                    yield None, loc, "请确认表格费用类型和单位"
            else:
                yield None, loc, "表头或标准单元格未识别"
