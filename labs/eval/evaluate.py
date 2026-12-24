"""48 道模拟制度题。固定先验标签和基线，只读快照，可从命令行筛选单题。"""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
from statistics import mean
from math import isfinite
import score
from evidence import answer, validate
from ranking import DOCS, rank, eligible

BASE=Path(__file__).resolve().parent
DATA=BASE/"data"
NAMES={"dense":"向量","lexical":"全文","rrf":"RRF","rerank":"RRF + BGE 精排","lesson11":"对照组每路 3 条 + 精排"}
METRICS=("hit","recall","all")
TARGETS={"ANSWER":"直接回答","CLARIFY":"追问","REFER":"请财务确认","ABSTAIN":"拒答"}
def read(path):
    return json.loads(path.read_text("utf8"))
def check_frozen():
    manifest=read(DATA/"frozen.json")
    for name,h in manifest.items():
        if hashlib.sha256((BASE/name).read_bytes()).hexdigest()!=h:
            raise ValueError("题集或基线文件与冻结记录不一致 "+name)
    if read(BASE/"live/data/chunks.json")!=list(DOCS.values()):
        raise ValueError("检索和评测使用的制度不同")
def inputs(folder):
    check_frozen()
    rows=read(folder/"retrieval8.json")
    queries={q["id"]:q for q in rows}
    with (DATA/"cases.csv").open(encoding="utf-8-sig",newline="") as f:
        tags=list(csv.DictReader(f))
    if len(rows)!=len(queries) or len(tags)!=len(queries) or {t["id"] for t in tags}!=set(queries):
        raise ValueError("题号不完整或重复")
    facts=read(DATA/"facts.json")
    by_alias={}
    for d in DOCS.values():
        loc=d["locator"]
        if d["kind"]=="limit":loc=loc.split("-",1)[1].replace("-","")
        alias=d["version"]+"-"+loc
        if alias in by_alias: raise ValueError("证据编号冲突")
        by_alias[alias]=d
    old={q["question"] for q in read(BASE/"live/data/questions.json")}
    seen=set()
    for row in tags:
        q=queries[row["id"]]
        if q["question"] in old or q["question"] in seen:raise ValueError("重复问句")
        seen.add(q["question"])
        if any(q[k]!=(row[k] or None) for k in ("question","night","role","city")):
            raise ValueError("快照指向了其他题目")
        for route in ("dense","lexical"):
            ids=[r["chunk_id"] for r in q[route]]
            if len(ids)!=len(set(ids)) or len(ids)>8:raise ValueError("检索结果重复或超量")
            if not all(eligible(q,DOCS[c]) for c in ids):raise ValueError("快照混入其他制度或岗位")
        row["gold"]=[]
        for token in row["targets"].split():
            alias,key=token.split("/")
            doc=by_alias[alias]
            if not eligible(q,doc):raise ValueError("标注与范围不符")
            if doc["kind"]=="limit" and any(
                doc[k] != q[k] if q[k] else doc[k] not in q["question"] for k in ("city","role")):
                raise ValueError("限额与问题范围不符")
            if key.isdigit():
                quote=f"{doc['city']}，{doc['role']}，住宿限额 {key} 元/人/晚。"
            else:quote=facts[key]
            if quote not in doc["text"]:raise ValueError("预期原句与已标注条款不符")
            row["gold"].append([doc["chunk_id"],quote])
        if row["expect"] not in TARGETS or bool(row["gold"])!=(row["expect"] in ("ANSWER","REFER")):
            raise ValueError("标注缺少状态或证据")
    cache=read(folder/"scores.json")
    if cache["model"]!=score.REPO or cache["revision"]!=score.REV:
        raise ValueError("模型版本不符")
    def scorer(question,text):
        key=score.pair_key(question,text)
        s=cache["pairs"][key]
        if not isfinite(s):raise ValueError("分数非有限值")
        return s
    return tags,queries,scorer

def measure(gold,ordered,k):
    if k<1: raise ValueError("k 必须为正")
    gold=set(gold)
    if not gold: return None
    found=gold.intersection(ordered[:k])
    return dict(hit=int(bool(found)),recall=len(found)/len(gold),all=int(found==gold))

def judge(row,reply):
    if row["expect"]!=reply["status"]:return False
    actual=sorted([c["chunk_id"],c["quote"]] for c in reply["claims"])
    if sorted(row["gold"])!=actual:return False
    if row["expect"]=="CLARIFY":
        got={k for k in ("住宿城市","岗位类别") if k in reply["message"]}
        return got==set(row["required"].split())
    if row["expect"]=="ABSTAIN":return bool(reply["message"]) and not actual
    return True

def trial(q,tag,method,k,ordered):
    ids=ordered[:k]
    selected=[dict(chunk_id=c,ref=i) for i,c in enumerate(ids,1)]
    a=answer(q,selected)
    validate(q,selected,a["claims"])
    expected={pair[0] for pair in tag["gold"]}
    missing=sorted(expected.difference(ids))
    metrics=measure(expected,ids,k) if tag["expect"]=="ANSWER" else None
    ok=judge(tag,a)
    if ok:reason="通过"
    elif missing:reason="缺少必要证据"
    elif tag["expect"]=="ABSTAIN" and a["claims"]:reason="范围外误答"
    elif tag["expect"]=="CLARIFY":reason="未正确追问"
    elif tag["expect"]=="REFER":reason="未正确转财务"
    else:reason="证据已齐，摘录或意图有误"
    return dict(id=q["id"],question=q["question"],method=method,k=k,
                expect=tag["expect"],gold=tag["gold"],selected=ids,
                metrics=metrics,output=a,missing=missing,passed=ok,reason=reason)

def run(folder=DATA):
    tags,queries,scorer=inputs(folder)
    rows=[]
    for t in tags:
        q=queries[t["id"]]
        wide=rank(q,scorer,depth=8,pool=8,keep=5,constant=60)
        shallow=rank(q,scorer,depth=3,pool=8,keep=5,constant=60)
        groups={"dense":q["dense"],"lexical":q["lexical"],"rrf":wide["fused"][:8],
                "rerank":wide["scored"],"lesson11":shallow["scored"]}
        for m,candidates in groups.items():
            ordered=[r["chunk_id"] for r in candidates]
            for k in (1,3,5):
                rows.append(trial(q,t,m,k,ordered))
    return rows

def subset(rows,m="rerank",k=5):
    return [r for r in rows if r["method"]==m and r["k"]==k]
def stats(group):
    direct=[r for r in group if r["expect"]=="ANSWER"]
    behavior={n:[sum(r["passed"] for r in group if r["expect"]==n),
                 sum(r["expect"]==n for r in group)] for n in TARGETS}
    return dict(**{i:mean(r["metrics"][i] for r in direct) for i in METRICS},
                direct=len(direct),found_all=sum(r["metrics"]["all"] for r in direct),
                n=len(group),ok=sum(r["passed"] for r in group),by_action=behavior,
                errors=dict(Counter(r["reason"] for r in group if not r["passed"])))
def summary(rows):
    return {m:{k:stats(subset(rows,m,k)) for k in (1,3,5)} for m in NAMES}
def compact(cid):
    d=DOCS[cid]
    return d["version"]+"-"+d["locator"]
def case_text(r):
    out=r["output"]
    message=[r["id"]+"  "+r["question"],"方案  "+NAMES[r["method"]]+"  Top"+str(r["k"]),
             "预期  "+r["expect"],"实际  "+out["status"]+"  "+r["reason"]]
    for cid,quote in r["gold"]:message.append("依据  "+compact(cid)+"  "+quote)
    for i,cid in enumerate(r["selected"],1):
        message.append(f"[{i}]   "+compact(cid)+"  "+DOCS[cid]["article"])
    for claim in out["claims"]:message.append(f"摘录  [{claim['ref']}] "+claim["quote"])
    if out["message"]:message.append("提示  "+out["message"])
    if r["metrics"]:
        m=r["metrics"]
        message.append(f"找到任一条 {m['hit']}    召回比例 {m['recall']:.1%}    证据齐全 {m['all']}")
    return "\n".join(message)
def table(rows):
    print("阶段  每题召回率 @1 / @3 / @5  |  齐全@5  |  严格通过@5")
    for m,v in summary(rows).items():
        p=v[5]
        print(NAMES[m],*(f"{v[k]['recall']:.2%}" for k in [1,3,5])," | ",
              str(p["found_all"])+"/"+str(p["direct"])," | ",str(p["ok"])+"/"+str(p["n"]))
    print("精排 Top5 按类别",stats(subset(rows))["by_action"])
def write(rows,path):
    path.mkdir(parents=True,exist_ok=True)
    for name,value in [("summary",summary(rows)),("trials",rows)]:
        (path/(name+".json")).write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    with (path/"audit.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.writer(f)
        w.writerow(["题号","问题","检索方案","K","预期","实际","必要块","入选顺序","召回比例","证据齐全","严格通过","判分说明","预期原句","实际摘录及出处","提示"])
        for r in rows:
            a=r["output"]
            met=r["metrics"] or {}
            w.writerow([r["id"],r["question"],NAMES[r["method"]],r["k"],r["expect"],a["status"],
                        " ".join(compact(c[0]) for c in r["gold"])," ".join(map(compact,r["selected"])),
                        met.get("recall",""),met.get("all",""),int(r["passed"]),r["reason"],
                        " ".join(c[1] for c in r["gold"]),
                        " ".join(compact(c["chunk_id"])+" "+c["quote"] for c in a["claims"]),a["message"]])
    (path/"cases.txt").write_text("\n\n".join(map(case_text,subset(rows)))+"\n",encoding="utf-8")
if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot",type=Path,default=DATA)
    parser.add_argument("--method",choices=list(NAMES),default="rerank")
    parser.add_argument("--k",type=int,choices=[1,3,5],default=5)
    parser.add_argument("--case",help="题号，例如 Q25")
    parser.add_argument("--errors",action="store_true")
    parser.add_argument("--write",type=Path,help="另存统计与逐题明细")
    args=parser.parse_args()
    rows=run(args.snapshot)
    if args.write:write(rows,args.write)
    if args.case or args.errors:
        results=subset(rows,args.method,args.k)
        if args.case:
            results=[r for r in results if r["id"]==args.case.upper()]
            if not results:parser.error("未知题号")
        elif args.errors:results=[r for r in results if not r["passed"]]
        for r in results: print(case_text(r),"\n")
    else:table(rows)
