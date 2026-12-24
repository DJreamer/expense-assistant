"""在固定结果上比较费用范围检查前后。另行报告 24 个新问句的分流测试。"""
from pathlib import Path
import argparse,csv,hashlib
from evaluate import BASE,DATA,inputs,run,subset,judge,validate
from expense_scope import route,guarded_answer

RULE_SHA="210e7ede2d0d37d2b6accefe8bafadf5bf4d54af7f328e9bb6e2857846982317"
def compare():
    tags,queries,_=inputs(DATA)
    original=subset(run())
    results=[]
    for row,r in zip(tags,original,strict=True):
        assert r["id"]==row["id"]
        q=queries[row["id"]]
        chosen=[{"chunk_id":c,"ref":i} for i,c in enumerate(r["selected"],1)]
        updated=guarded_answer(q,chosen)
        validate(q,chosen,updated["claims"])
        results.append(dict(id=r["id"],question=r["question"],route=route(q["question"]),
                            before=r["output"],after=updated,old_pass=r["passed"],new_pass=judge(row,updated)))
    with (DATA/"route_probes.csv").open(encoding="utf-8-sig",newline="") as f:
        probes=[dict(p,actual=route(p["question"])) for p in csv.DictReader(f)]
    return results,probes
def describe(results,probes):
    current=hashlib.sha256((BASE/"expense_scope.py").read_bytes()).hexdigest()
    if current!=RULE_SHA:print("当前费用范围规则和最初记录不同。")
    print("基线题回放 48 题，严格通过",sum(r["old_pass"] for r in results),"→",sum(r["new_pass"] for r in results))
    for r in results:
        if r["before"]!=r["after"]:print(r["id"],r["question"],r["before"]["status"],"→",r["after"]["status"],"判分",r["new_pass"])
    print("新增费用类别用例，只评估入口决策",sum(r["expected"]==r["actual"] for r in probes),"/",len(probes))
    for r in probes:
        if r["expected"]!=r["actual"]:print("不符",r["id"],r["question"],"预期",r["expected"],"实际",r["actual"])
if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write",type=Path)
    args=parser.parse_args()
    results,probes=compare()
    describe(results,probes)
    if args.write:
        import json
        args.write.mkdir(parents=True,exist_ok=True)
        (args.write/"regression.json").write_text(json.dumps(dict(baseline=results,probes=probes),ensure_ascii=False,indent=2)+"\n",encoding="utf8")
