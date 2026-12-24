"""重算检索、精排快照。对模型只传入问题、过滤字段和知识块。"""
from pathlib import Path
import argparse, csv, hashlib, json, subprocess, sys
base=Path(__file__).resolve().parent
data=base/"data"
live=base/"live"
models=base.parent/"models"
sys.path.insert(0,str(live))
from encode import encoder
from score import local_scorer, pair_key, REPO, REV

def read(path): return json.loads(path.read_text("utf8"))
def run(folder, embed_dir, rerank_dir):
    for f,digest in read(data/"frozen.json").items():
        if hashlib.sha256((base/f).read_bytes()).hexdigest()!=digest:
            raise ValueError("题集或基线文件与冻结记录不一致 "+f)
    embed=encoder(embed_dir)
    docs=read(data/"chunks.json")
    assert docs==read(live/"data/chunks.json")
    saved=read(live/"data/features.json")["docs"]
    for doc in docs:
        actual=embed(doc["text"],False)
        known=saved[doc["chunk_id"]]
        if actual["terms"]!=known["terms"] or max(abs(a-b) for a,b in zip(actual["vector"],known["vector"],strict=True))>0.00001:
            raise ValueError("文档编码与已验证快照不符")
    req=[]
    with (data/"cases.csv").open(encoding="utf-8-sig",newline="") as f:
        for row in csv.DictReader(f):
            q={k:row[k] or None for k in ("id","question","night","city","role")}
            q["features"]=embed(q["question"],True)
            req.append(q)
    print("已核对知识块编码并完成问题编码",len(docs),len(req),flush=True)
    recalled=json.loads(subprocess.check_output(["node",str(live/"batch.mjs")],
                            input=json.dumps(req,ensure_ascii=False).encode()))
    index={d["chunk_id"]:d["text"] for d in docs}
    score=local_scorer(rerank_dir)
    pairs={}
    for i,q in enumerate(recalled,1):
        for r in q["candidates"]:
            text=index[r["chunk_id"]]
            key=pair_key(q["question"],text)
            if key not in pairs:
                pairs[key]=score(q["question"],text)
        if i%12==0: print("精排",i,"题",len(pairs),"组输入",flush=True)
    assert len(recalled)==len(req)
    folder.mkdir(parents=True,exist_ok=True)
    for name,obj in [("retrieval8.json",recalled),("scores.json",{"model":REPO,"revision":REV,"output":"logits","pairs":pairs})]:
        (folder/name).write_text(json.dumps(obj,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,default=base/"recomputed")
    p.add_argument("--embed-dir",type=Path,default=models/"embed")
    p.add_argument("--rerank-dir",type=Path,default=models/"rerank")
    args=p.parse_args()
    run(args.output,args.embed_dir,args.rerank_dir)
