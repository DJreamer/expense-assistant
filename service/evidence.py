"""小范围的摘录式回答器。输入已知字段和自然语言，输出可核查的原句与引用。
它不调用生成式 LLM，也不根据案例编号选择答案。只覆盖随包模拟制度的固定写法。
"""
from dataclasses import dataclass
import re
from ranking import DOCS, eligible


@dataclass(frozen=True)
class Need:
    name: str
    # 对本课模板的原句匹配。只在最终保留的候选中定位完整句子。
    clause: str


RULES = {
    "materials": Need("住宿凭证", r"报销时应提交.*住宿发票.*明细单"),
    "excess": Need("超额处理", r"任一晚超出限额.*财务复核"),
    "offset": Need("跨晚抵扣", r"不同住宿夜的额度.*抵扣"),
    "date": Need("选版日期", r"每一晚均按.*日期.*制度执行"),
    "tax": Need("税费说明", r"以上金额均含税"),
    "unlisted": Need("未列情形", r"住宿城市或岗位类别未在.*列明时.*联系财务"),
    "limit": Need("具体限额", r"住宿限额 [0-9]+ 元/人/晚"),
}


def needs(text):
    """用于教学的有限规则，不能替代通用意图理解或完整的证据蕴含校验。"""
    result = []
    if re.search("水单|住宿凭证|住宿明细|酒店.*发票.*(缺|还|材料)|住宿.*(凭证|材料)", text):
        result.append("materials")
    if re.search("超标|超额|超过.*限额|超出.*标准",text):
        result.append("excess")
    if re.search("抵扣|能抵|互抵|省下来|补上|两晚.*(抵|合计|合并)",text):
        result.append("offset")
    if re.search("哪一天|选版|哪个版本|按哪天|哪个月|哪个日期",text):
        result.append("date")
    if "含税" in text:
        result.append("tax")
    if re.search("限额.*多少|最多.*多少|多少钱.*一晚|一晚.*能报多少|住宿标准.*多少",text):
        result.append("limit")
    return list(dict.fromkeys(result))


def dimensions(q):
    """优先使用测试任务的结构化信息。问题中明确给出的已知城市、岗位用于补全或暴露冲突。"""
    found = {}
    for field in ["city","role"]:
        words = {d[field] for d in DOCS.values() if d[field] and d[field] in q["question"]}
        if q.get(field):
            words.add(q[field])
        if len(words) > 1:
            return None
        found[field] = next(iter(words),None)
    return found


def lines(kind, doc, dims):
    if kind in ("limit","tax"):
        if doc["kind"] != "limit" or any(doc[f] != dims[f] for f in ("city","role")):
            return []
    elif doc["kind"] != "clause":
        return []
    parts = doc["text"].split("。")[1:]  # 跳过本模板的章、条、表标题
    quotes = [s+"。" for s in parts if s and re.search(RULES[kind].clause, s)]
    if kind == "limit":
        # 结构列与原文同时匹配才允许返回金额。
        expected = f"{doc['city']}，{doc['role']}，住宿限额 {doc['amount_yuan']} {doc['unit']}。"
        quotes = [s for s in quotes if s==expected]
    return quotes


def validate(q, selected, claims):
    """拒绝编号越界、串用不同候选、版本错配、引用无关或篡改摘录。"""
    refs = {r["ref"]:r["chunk_id"] for r in selected}
    if len(refs)!=len(selected) or sorted(refs)!=list(range(1,len(refs)+1)):
        raise ValueError("候选引用表损坏")
    dims = dimensions(q)
    allowed = set(needs(q["question"]))
    if "limit" in allowed:
        allowed.add("unlisted")
    for c in claims:
        key = c.get("ref")
        if type(key) is not int or key not in refs or refs[key]!=c.get("chunk_id"):
            raise ValueError("引用编号不存在或与知识块不匹配")
        doc = DOCS[refs[key]]
        if not eligible(q,doc):
            raise ValueError("引用不在当前适用范围")
        if not dims or c["kind"] not in allowed or c["quote"] not in lines(c["kind"],doc,dims):
            raise ValueError("原文无法支持该摘录")
    return True


def answer(q, selected):
    """仅摘录原句。信息不足时追问，有一部分依据时明确剩余缺口。"""
    requested = needs(q["question"])
    if not requested:
        return {"status":"ABSTAIN", "claims":[], "message":"这套住宿制度无法确认该问题。"}
    dims = dimensions(q)
    if dims is None:
        return {"status":"CLARIFY", "claims":[], "message":"出现多组城市或岗位，请确认本次适用范围。"}
    if not selected:
        return {"status":"ABSTAIN", "claims":[], "message":"该日期和范围下未检索到可用依据。"}
    lacks_scope = not dims["city"] or not dims["role"]
    claims, gaps = [], []
    def find(kind):
        for r in selected:
            doc = DOCS[r["chunk_id"]]
            if not eligible(q,doc):
                continue
            quotes = lines(kind,doc,dims)
            if quotes:
                return dict(kind=kind, ref=r["ref"], chunk_id=doc["chunk_id"], quote=quotes[0])
        return None

    for kind in requested:
        c = find(kind)
        if c:
            claims.append(c)
        else:
            gaps.append(kind)

    if lacks_scope and any(g in ("limit","tax") for g in gaps):
        fields = [name for field,name in (("city","住宿城市"),("role","出差时的岗位类别")) if not dims[field]]
        status = "PARTIAL" if claims else "CLARIFY"
        message = "请补充"+"和".join(fields)+"，再核对适用标准。"
    elif gaps:
        status = "PARTIAL" if claims else "ABSTAIN"
        message = "现有候选不足以确认"+"、".join(RULES[k].name for k in gaps)+"。"
        if "limit" in gaps:
            # 核对本课结构表的覆盖范围。候选中没找到不能证明整份制度没写。
            scoped = dict(q,**dims)
            covered = any(d["kind"]=="limit" and eligible(scoped,d) for d in DOCS.values())
            general = find("unlisted") if not covered else None
            if general:
                claims.append(general)
                message="该日期下未找到匹配的城市和岗位限额，不给出金额。"
                status="REFER" if len(claims)==1 else "PARTIAL"
    else:
        status, message = "ANSWER", ""
    validate(q,selected,claims)
    return dict(status=status, claims=claims, message=message)


def cite(claim):
    d = DOCS[claim["chunk_id"]]
    note = (f" 表 1，{d['city']}行、{d['role']}列" if d["kind"]=="limit" else "")
    return f"《{d['title']}》{d['version']} 第 {d['page']} 页，{d['article']}{note}"
