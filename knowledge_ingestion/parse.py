"""Local text PDF intake, source spans and flat clause extraction."""

import re
from collections import Counter
from decimal import Decimal

import pdfplumber

from .db import Problem, check
from .domain import Standard, clean
from .tables import TIERS, facts, header, read_grid

CHAPTER = re.compile(r"^第[零一二三四五六七八九十百\d]+章")
ARTICLE = re.compile(r"^(第[零一二三四五六七八九十百\d]+条)")
SUB = re.compile(r"^(?:[（(]\d+[)）]|\d+[、.．](?!\d))")
FOOT = re.compile(r"^(?:第)?\s*\d+\s*(?:页|/\s*\d+)?$")
TAGS = {
    "HOTEL": "住宿|酒店|水单",
    "TRAIN": "火车|高铁|动车",
    "FLIGHT": "飞机|航班|登机|机票|乘机",
    "LOCAL_TRANSPORT": "市内交通|接送站|网约车",
    "MEAL_ALLOWANCE": "用餐补助|出差补助|统一安排食宿",
}
GENERAL = "发票管理|费用报销|费用管理办法|费用管理基本|本制度自|职级详见"
TRAVEL = "差旅|出差|住宿|城际交通|市内交通|用餐补助|城市级别|机票|火车票"
SKIP = "招待费|外勤|审批权限|财务报告|投资管理|会计档案|固定资产"


def inspect_pdf(stream):
    check(stream.read(5) == b"%PDF-", "请选择有效的 PDF 文件", 422)
    stream.seek(0)
    try:
        with pdfplumber.open(stream) as pdf:
            check(0 < len(pdf.pages) <= 150, "PDF 应包含 1 至 150 页", 422)
            for p in pdf.pages:
                letters = "".join(c["text"] for c in p.chars)
                check(
                    re.search(r"[\u4e00-\u9fffA-Za-z]{2}", letters),
                    f"第 {p.page_number} 页无可用文本层，请提供可提取文字的 PDF",
                    422,
                )
            return len(pdf.pages)
    except Problem:
        raise
    except Exception as exc:
        raise Problem("PDF 损坏、加密或无法读取", 422) from exc


def blocks(path):
    pages = []
    repeats = Counter()
    with pdfplumber.open(path) as pdf:
        for p in pdf.pages:
            tables = p.find_tables()

            def outside(obj, boxes=tuple(t.bbox for t in tables)):
                if obj["object_type"] != "char":
                    return True
                x, y = (obj["x0"] + obj["x1"]) / 2, (obj["top"] + obj["bottom"]) / 2
                return not any(a <= x <= c and b <= y <= d for a, b, c, d in boxes)

            parts = []
            for line in p.filter(outside).extract_text_lines(return_chars=False):
                s = line["text"].strip()
                if not s:
                    continue
                box = [line[k] for k in ("x0", "top", "x1", "bottom")]
                margin = box[1] < p.height * 0.1 or box[3] > p.height * 0.91
                if margin:
                    repeats[s] += 1
                parts.append(
                    {
                        "kind": "TEXT",
                        "original": s,
                        "box": box,
                        "grid": None,
                        "margin": margin,
                    }
                )
            for t in tables:
                grid = read_grid(t)
                parts.append(
                    {
                        "kind": "TABLE",
                        "original": "\n".join(
                            " ".join(v or "" for v in row) for row in t.extract()
                        ),
                        "box": list(t.bbox),
                        "grid": grid,
                        "margin": False,
                    }
                )
            pages.append(sorted(parts, key=lambda x: x["box"][1]))
    result = []
    for page, parts in enumerate(pages, 1):
        found = False
        for b in parts:
            if b.pop("margin") and (
                FOOT.fullmatch(b["original"])
                or repeats[b["original"]] >= max(2, len(pages) // 2)
            ):
                b["kind"] = "MARGIN"
            else:
                found = True
            b.update(page=page, ordinal=len(result))
            result.append(b)
        check(found, f"第 {page} 页没有可读正文，请检查原件")
    return result


def classify(context, body, supplement):
    text = clean(context + " " + body)
    tags = sorted(t for t, pattern in TAGS.items() if re.search(pattern, text))
    if "城际交通" in context and not tags:
        tags = ["TRAIN", "FLIGHT"]
    if not tags and ("差旅" in text or supplement):
        tags = ["TRAVEL"]
    if not tags:
        tags = ["GENERAL" if re.search(GENERAL, text) else "TRAVEL"]
    include = supplement or (
        bool(re.search(TRAVEL + "|" + GENERAL, text))
        and not re.search(SKIP, context)
        and not re.match(r"^(?:（\d+）)?境外", clean(body))
    )
    return tags, include


def notification(text):
    txt = clean(text)
    target = re.search(r"(一线城市|二线城市|三线城市)", txt)
    grade = re.search(r"(其他|M[345]|P[56])(?:职级|员工|人员)", txt)
    price = re.search(r"(?:调整为|调至|提高至|调整至|变更为)(\d+(?:\.\d{1,2})?)元", txt)
    if "住宿" in txt and target and grade and price:
        return Standard(
            kind="LIMIT",
            expense="HOTEL",
            grade=grade[1],
            tier=TIERS[target[1]],
            mode="CAP",
            fen=int(Decimal(price[1]) * 100),
            unit="间夜",
        )


def extract(path, code, supplement=False):
    raw = blocks(path)
    chunks = []
    chapter = article = section = ""
    context_refs = {}
    paragraph = []
    city_head = None
    previous_table = None
    expected_table = None
    seq = Counter()
    notes = []

    def emit(body, refs, spec=None, issue="", include=None):
        path = " / ".join(x for x in (chapter, article, section) if x)
        tags, inside = classify(path, body, supplement)
        if spec:
            tags = [spec.expense or "TRAVEL"]
            inside = True
        if include is not None:
            inside = include
        # A preceding table may acquire more rows without renumbering later clauses.
        number = ARTICLE.match(clean(article))
        sub = SUB.match(clean(section))
        item = SUB.match(clean(body))
        identity = ".".join(x[0] for x in (number, sub, item) if x)
        key = spec.key() if spec else f"{code}:条款:{identity or '正文'}"
        seq[key] += 1
        if seq[key] > 1:
            if spec:
                issue = "标准重复，核实适用范围"
            key += f":{seq[key]}"
        chunks.append(
            {
                "item_key": key,
                "path": path or code,
                "body": body,
                "tags": tags,
                "included": inside,
                "issue": issue,
                "spec": spec.model_dump(exclude_defaults=True) if spec else None,
                "refs": refs
                + [
                    (b, {"role": "heading"})
                    for b in context_refs.values()
                    if b not in {a for a, _ in refs}
                ],
            }
        )

    def flush():
        if not paragraph:
            return
        text = "".join(p["original"] for p in paragraph)
        ref = []
        pos = 0
        for p in paragraph:
            s = p["original"]
            ref.append((pos, pos + len(s), p["ordinal"]))
            pos += len(s)
        paragraph.clear()
        start = 0
        while start < len(text):
            end = min(start + 350, len(text))
            foreign = text.find("境外", start + 1, end)
            if foreign > start and "用餐补助" in section:
                end = foreign
            elif end < len(text):
                split = max(text.rfind(d, start + 100, end) for d in "。；，")
                if split > start:
                    end = split + 1
            body = text[start:end]
            refs = [
                (ord_, {"start": max(start - i, 0), "end": min(end, j) - i})
                for i, j, ord_ in ref
                if j > start and i < end
            ]
            meal = re.search(r"境内[：:](\d+(?:\.\d+)?)元/天", clean(body))
            spec = notification(body) if supplement else None
            if meal and "用餐补助" in section:
                spec = Standard(
                    kind="LIMIT",
                    expense="MEAL_ALLOWANCE",
                    mode="FIXED",
                    grade="*",
                    unit="天",
                    fen=int(Decimal(meal[1]) * 100),
                )
            issue = "长条款分段，请核对限定条件" if len(text) > 350 else ""
            if body.rstrip().endswith(("流程：", "流程:")):
                issue = (
                    "仅识别到流程标题，请核查图示。无法读取的图示请排除或补充文字版。"
                )
            emit(body, refs, spec, issue=issue)
            start = end

    for block in raw:
        kind = block["kind"]
        if kind == "MARGIN":
            continue
        if kind == "TABLE":
            caption = (
                paragraph[-1]
                if paragraph
                and re.search(
                    "单位|表[一二三四五0-9]|[：:]$", paragraph[-1]["original"]
                )
                else None
            )
            flush()
            h = header(block["grid"])
            is_city = h[0] in {"省份", "行政区划", "地区"}
            if is_city:
                city_head = block
            cont = (
                city_head
                and not is_city
                and previous_table
                and previous_table["page"] + 1 == block["page"]
                and len(city_head["grid"]["x"]) == len(h)
                and all(
                    abs(x - y) < 4
                    for x, y in zip(city_head["grid"]["x"], block["grid"]["x"])
                )
                and bool(
                    re.search(
                        "城市|地区", section + article + city_head["original"][:40]
                    )
                )
            )
            head = city_head if cont else block
            caption = expected_table or caption
            context = article + section + (caption["original"] if caption else "")
            extra = []
            if caption and caption["ordinal"] not in context_refs.values():
                extra.append((caption["ordinal"], {"role": "caption"}))
            following = next(
                (x for x in raw[block["ordinal"] + 1 :] if x["kind"] != "MARGIN"), None
            )
            if (
                following
                and following["kind"] == "TEXT"
                and re.match(
                    r"^(?:表注|注[:：]|备注[:：])", clean(following["original"])
                )
            ):
                extra.append((following["ordinal"], {"role": "note"}))
            expected_table = None
            previous_table = block
            if not is_city and not cont:
                city_head = None
            if (
                head["grid"]
                and (is_city or cont or h[0] in {"城市", "职级", "员工职级"})
                and not re.search(SKIP, article)
            ):
                if cont:
                    notes.append(
                        f"城市续表已关联第 {head['page']}、{block['page']} 页，请核对首尾行"
                    )
                before = len(chunks)
                for spec, refs, error in facts(block, head, context):
                    if spec:
                        emit(spec.describe(), refs + extra, spec)
                    else:
                        emit(
                            error,
                            refs,
                            issue="请确认表内说明或补齐缺失字段",
                            include=True,
                        )
                if len(chunks) == before:
                    emit(
                        "表格没有可用明细",
                        [(block["ordinal"], {})],
                        issue="空表",
                        include=True,
                    )
            else:
                emit(
                    block["original"][:350],
                    [(block["ordinal"], {})],
                    issue="未自动结构化，请审核表格",
                )
            context_refs.pop("title", None)
            continue
        s = block["original"]
        t = clean(s)
        is_section = (
            re.match(r"^\d+[.．](?!\d)", t) and len(t) <= 24 and not t.endswith("。")
        )
        if CHAPTER.match(t) or ARTICLE.match(t) or SUB.match(t):
            flush()
            if expected_table:
                notes.append(f"第 {expected_table['page']} 页表题后未识别到表格")
                emit(
                    expected_table["original"],
                    [(expected_table["ordinal"], {})],
                    issue="表格缺失，请检查原件",
                    include=True,
                )
                expected_table = None
            if CHAPTER.match(t):
                chapter = s[:50]
                article = section = ""
                context_refs = {"chapter": block["ordinal"]}
                continue
            if ARTICLE.match(t):
                article = s if len(s) <= 25 else ARTICLE.match(t)[1]
                section = ""
                context_refs.pop("section", None)
                context_refs.pop("title", None)
                context_refs["article"] = block["ordinal"]
                if article == s and not s.endswith(("。", "；")):
                    continue
            elif is_section:
                section = s
                context_refs["section"] = block["ordinal"]
                context_refs.pop("title", None)
                if re.search("城市级别.*下表", t):
                    expected_table = block
                continue
            if re.search(r"(住宿费标准|市内交通标准|城际交通标准).*(单位|详见)", t):
                expected_table = block
                context_refs["title"] = block["ordinal"]
                continue
        if (
            paragraph
            and (supplement or not section)
            and paragraph[-1]["original"].endswith("。")
        ):
            flush()
        paragraph.append(block)
    flush()
    if expected_table:
        emit(
            expected_table["original"],
            [(expected_table["ordinal"], {})],
            issue="表格缺失，请检查原件",
            include=True,
        )
    check(chunks, "没有可审核的条款")
    return raw, chunks, notes
