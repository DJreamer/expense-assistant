"""第 3 到 7 步。本解析器只接受本练习的两页制度模板。"""
from datetime import date, timedelta
import re
from parse_pdf import check, Review


def day(s):
    try:
        d = date.fromisoformat(s)
    except (TypeError, ValueError) as ex:
        raise Review("日期须为 YYYY-MM-DD") from ex
    check(s == d.isoformat(), "日期须为 YYYY-MM-DD")
    return d


def check_dates(versions):
    seen = set()
    latest_end = None
    for v in sorted(versions, key=lambda x: x["valid_from"]):
        check(v["version"] not in seen, "版本标识重复")
        start = day(v["valid_from"])
        end = day(v["valid_to"]) if v["valid_to"] is not None else None
        check(end is None or start < end, "版本有效期无效")
        if seen:
            check(latest_end is not None and latest_end <= start, "同一制度的生效区间重叠")
        latest_end = end
        seen.add(v["version"])


def clean(manifest, v, pages):
    """只清理模板中能确认的噪声。保留版本、金额、表注和否定词。"""
    ver = v["version"]
    check([p["page"] for p in pages] == [1, 2], "页面缺失或页码顺序异常")
    cleaned = []
    for p in pages:
        n = p["page"]
        lines = [" ".join(s.split()) for s in p["lines"] if s.strip()]
        check(len(lines) >= 3, f"第 {n} 页缺少正文，需检查文本层或 OCR")
        check(lines[0] == "财务制度样例 仅供教学 / 模拟数据", "页眉异常")
        footer = f"{manifest['title']} {manifest['doc_id']} / {ver} 第 {n} 页 / 共 2 页"
        check(lines[-1] == footer, "页脚中的标题、版本或页码不匹配")
        lines = lines[1:-1]
        if n == 1:
            check(lines[:2] == [manifest["title"], ver] and len(lines) > 3, "版本标题不匹配")
            # 纸面上的最后一天包含在内，数据库的 valid_to 为首个无效日。
            if v["valid_to"]:
                last_day = day(v["valid_to"]) - timedelta(days=1)
                period = f"有效期 {v['valid_from']} 至 {last_day}（含）"
            else:
                period = f"有效期 {v['valid_from']} 起，结束日期未定"
            check(lines[2] == period, "正文有效期与登记表不一致")
            lines = lines[3:]
        else:
            check(lines[0].endswith(" " + ver), "第 2 页的版号不匹配")
            lines[0] = lines[0].removesuffix(" " + ver)
        cleaned.append({**p, "lines": lines})
    return cleaned


def structure(pages):
    """从章、条和表头恢复层次。本模板只有第五条带一张实线表。"""
    articles = []
    for p in pages:
        n, lines, tables = p["page"], p["lines"], p["tables"]
        check(len(tables) == (1 if n == 2 else 0), "表格缺失、跨页或数量异常")
        check(re.fullmatch(r"第[一二]章 .+", lines[0]), "章节标题缺失")
        current = None
        for line in lines[1:]:
            if re.fullmatch(r"第[一二三四五六]条 .+", line):
                current = dict(page=n, chapter=lines[0], article=line, body="")
                articles.append(current)
            elif current is None:
                raise Review("出现没有条款归属的正文")
            elif line.startswith("表 1 "):
                check(current["article"].startswith("第五条 ") and tables, "表格归属异常")
                parts = line.split(" 单位 ")
                check(len(parts) == 2 and parts[1].replace(" ", "") == "元/人/晚", "计量单位异常")
                current.update(table=parts[0], unit="元/人/晚", rows=tables[0]["rows"])
            elif line.startswith("表注 "):
                check("table" in current, "表注归属异常")
                current["note"] = line.removeprefix("表注 ")
            else:
                current["body"] += line
    check([a["article"][:3] for a in articles] == ["第"+x+"条" for x in "一二三四五六"],
          "缺条、重条或顺序异常")
    check([a["page"] for a in articles] == [1, 1, 1, 1, 2, 2], "条款页码异常")
    check(all(a["body"] for a in articles), "条款正文为空")
    check(articles[4].get("note") and articles[4].get("rows"), "缺少表注或表格内容")
    return articles


def split(articles, manifest):
    """短条款整条保留。第五条的正文随每个限额格一起保留。"""
    for i, a in enumerate(articles, 1):
        core = {"page": a["page"], "chapter": a["chapter"], "article": a["article"]}
        head = f"{a['chapter']} / {a['article']}"
        if "rows" not in a:
            yield dict(**core, kind="clause", locator=f"A{i:02}", city=None, role=None,
                       amount_yuan=None, unit=None, note=None, text=f"{head}。{a['body']}")
            continue
        header, *rows = a["rows"]
        check(header == ["城市"] + manifest["expected_roles"], "表头错位或岗位缺失")
        for r, row in enumerate(rows, 1):
            check(len(row) == len(header) and all(row), "存在空格、合并格或列数错误")
            for j in range(1, len(header)):
                city, role, value = row[0], header[j], row[j]
                check(re.fullmatch(r"[1-9][0-9]{0,5}", value), "限额须为正整数元")
                text = (f"{head} / {a['table']}。{a['body']}"
                        f"{city}，{role}，住宿限额 {value} {a['unit']}。{a['note']}")
                # R1 是首行数据，C2 为含城市列在内的第二列。
                yield dict(**core, kind="limit", locator=f"A{i:02}-R{r}-C{j+1}",
                           city=city, role=role, amount_yuan=int(value), unit=a["unit"],
                           note=a["note"], text=text)


def annotate(manifest, v, parts):
    for part in parts:
        prefix = f"{manifest['doc_id']}-{v['version']}-P{part['page']}"
        cid = f"{prefix}-{part['locator']}"
        yield dict(chunk_id=cid, doc_id=manifest["doc_id"], title=manifest["title"],
                   version=v["version"], valid_from=v["valid_from"], valid_to=v["valid_to"],
                   file=v["file"], **part)


def validate(manifest, chunks):
    check_dates(manifest["versions"])
    check(chunks and len({c["chunk_id"] for c in chunks}) == len(chunks), "知识块编号缺失或重复")
    required = {(c, r) for c in manifest["expected_cities"] for r in manifest["expected_roles"]}
    for v in manifest["versions"]:
        group = [c for c in chunks if c["version"] == v["version"]]
        facts = [(c["city"], c["role"]) for c in group if c["kind"] == "limit"]
        check(len(facts) == len(required) and set(facts) == required, "城市或岗位组合缺失、重复")
        check(len(group) == len(required) + 5, "正文块数异常")
        for c in group:
            check(0 < len(c["text"]) <= 300, "模板条款为空或过长，需人工检查")
            check(c["page"] and c["locator"] and c["file"] == v["file"], "引用信息不完整")


def build(manifest, layouts):
    check_dates(manifest["versions"])
    result = []
    for v in manifest["versions"]:
        pages = clean(manifest, v, layouts[v["version"]]["pages"])
        articles = structure(pages)
        parts = split(articles, manifest)
        result.extend(annotate(manifest, v, parts))
    validate(manifest, result)
    return result
