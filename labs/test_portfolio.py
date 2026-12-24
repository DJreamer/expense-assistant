import unittest
import json
from copy import deepcopy
from collections import Counter
from walkthrough import play,limits
from evaluate import DATA, BASE, DOCS, subset,stats,run,measure,inputs,read,summary,judge
from regression import compare
from scope_v2 import route_v2
from evidence import validate
from ranking import rank

class Logic(unittest.TestCase):
    def test_two_sources(self):
        self.assertEqual(measure(["a","b"],["a","z"],1),dict(hit=1,recall=.5,all=0))
        self.assertEqual(measure(["a","b"],["a","b"],3),dict(hit=1,recall=1,all=1))
    def test_no_sources(self):
        self.assertIsNone(measure([],["anything"],5))
    def test_duplicate_does_not_inflate(self):
        self.assertEqual(measure(["x","y"],["x","x"],2)["recall"],.5)
    def test_change_of_policy(self):
        self.assertEqual(limits("上海","普通员工",["2026-06-30","2026-07-01"]),(35000,40000))
        with self.assertRaises(ValueError): limits("成都","普通员工",["2026-07-01"])
    def test_walkthrough(self):
        for c,expect in {"hold":("WAIT_CONFIRM",0),"lost":("SUBMITTED",1),"normal":("SUBMITTED",1),
                         "over":("REVIEW",0),"before":("RECONCILING",0),"stale":("STALE_DRAFT",0)}.items():
            with self.subTest(case=c):
                self.assertEqual(play(c,lambda *a:None),expect)

class Benchmark(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=run()
        cls.primary=subset(cls.rows)
    def test_split(self):
        self.assertEqual(Counter(len(r["gold"]) for r in self.primary if r["expect"]=="ANSWER"),{1:24,2:8})
        self.assertEqual(len(self.rows),48*5*3)
        self.assertEqual(Counter(r["expect"] for r in self.primary),{"ANSWER":32,"CLARIFY":4,"REFER":4,"ABSTAIN":8})
    def test_summary(self):
        self.assertEqual(json.loads(json.dumps(summary(self.rows))),read(BASE/"results/summary.json"))
        self.assertEqual(self.rows,read(BASE/"results/trials.json"))
    def test_direct_counts(self):
        self.assertEqual(stats(self.primary)["by_action"],dict(ANSWER=[23,32],CLARIFY=[3,4],REFER=[3,4],ABSTAIN=[6,8]))
        self.assertEqual(stats(self.primary)["recall"],31.5/32)
    def test_aggregates_independent(self):
        for m in ("dense","lexical","rrf","rerank","lesson11"):
            for k in (1,3,5):
                group=subset(self.rows,m,k)
                points=0
                for r in group:
                    if r["expect"]=="ANSWER":
                        need={a for a,_ in r["gold"]}
                        points+=sum(c in r["selected"] for c in need)/len(need)
                    else:self.assertIsNone(r["metrics"])
                self.assertEqual(stats(group)["recall"],points/32)
    def test_same_candidate_pool(self):
        _,qs,s=inputs(DATA)
        for q in qs.values():
            res=rank(q,s,depth=8,pool=8)
            self.assertCountEqual([r["chunk_id"] for r in res["fused"][:8]],[r["chunk_id"] for r in res["scored"]])
    def test_necessary_clause_dropped(self):
        _,qs,s=inputs(DATA)
        r=rank(qs["Q32"],s,depth=8,pool=8)
        self.assertEqual([r[x][i]["chunk_id"] for x,i in [("fused",1),("scored",5)]],["TRAVEL-V1-P1-A03"]*2)
    def test_quote_even_same_source(self):
        r=next(r for r in self.primary if r["id"]=="Q11")
        self.assertEqual(r["output"]["claims"][0]["chunk_id"],r["gold"][0][0])
        self.assertFalse(r["passed"])
    def test_wrong_ref(self):
        tags,qs,_=inputs(DATA)
        r=self.primary[0]
        row=tags[0]
        sel=[dict(ref=i,chunk_id=c) for i,c in enumerate(r["selected"],1)]
        bad=deepcopy(r["output"])
        bad["claims"][0]["quote"]="500元"
        self.assertFalse(judge(row,bad))
        with self.assertRaises(ValueError): validate(qs[r["id"]],sel,bad["claims"])
    def test_behavior(self):
        updated,probes=compare()
        self.assertEqual([r["id"] for r in updated if r["new_pass"]!=r["old_pass"]],["Q44","Q45"])
        self.assertEqual(sum(r["new_pass"] for r in updated),37)
        self.assertEqual([p["id"] for p in probes if p["actual"]!=p["expected"]],["P07"])
        self.assertTrue(all(route_v2(p["question"])==p["expected"] for p in probes))
        self.assertTrue(all(route_v2(q["question"])==q["route"] for q in updated))
        self.assertTrue(set(p["question"] for p in probes).isdisjoint(q["question"] for q in updated))
if __name__=="__main__":unittest.main()
