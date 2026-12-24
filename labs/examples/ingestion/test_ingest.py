"""python -B -m unittest -v。只有实时 PDF 一项需要第三方包。"""
from copy import deepcopy
from importlib.util import find_spec
import unittest
from parse_pdf import register, layouts, Review
from chunking import build, validate, check_dates
from knowledge import connect, publish, limit, clause, assess, NoEvidence


class TestIngest(unittest.TestCase):
    def setUp(self):
        self.m = register()
        self.raw = layouts(self.m)
        self.p2 = self.raw["V2"]["pages"][1]
        self.rows = self.p2["tables"][0]["rows"]
        self.chunks = build(self.m, self.raw)
        self.db = connect()
        self.addCleanup(self.db.close)

    def load(self):
        return publish(self.db, self.m, self.chunks)

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]

    @unittest.skipUnless(find_spec("pdfplumber"), "本环境没有 pdfplumber，跳过实时解析比对")
    def test_real_pdf_layout_equals_snapshot(self):
        self.assertEqual(layouts(self.m, live=True), self.raw)

    def test_distribution_and_stable_ids(self):
        self.assertEqual(len(self.chunks), 22)
        self.assertEqual(sum(c["kind"] == "limit" for c in self.chunks), 12)
        self.assertEqual(self.chunks, build(self.m, self.raw))

    def test_no_header_footer_or_flattened_table(self):
        text = "".join(c["text"] for c in self.chunks)
        self.assertNotIn("财务制度样例", text)
        self.assertNotIn("共 2 页", text)
        self.assertNotIn("上海 400 550", text)

    def test_integrity_of_clauses(self):
        self.load()
        rules = clause(self.db, "2026-06-28", "A03")
        self.assertIn("不得相互抵扣", rules["text"])
        self.assertEqual(rules["page"], 1)
        self.assertIn("水单", clause(self.db, "2026-07-01", "A04")["text"])

    def test_broken_header(self):
        self.rows[0][1], self.rows[0][2] = self.rows[0][2], self.rows[0][1]
        with self.assertRaisesRegex(Review, "表头"):
            build(self.m, self.raw)

    def test_missing_cell(self):
        self.rows[1][1] = None
        with self.assertRaisesRegex(Review, "合并格"):
            build(self.m, self.raw)

    def test_garbled_amount(self):
        self.rows[1][1] = "4OO"
        with self.assertRaisesRegex(Review, "正整数"):
            build(self.m, self.raw)

    def test_missing_note(self):
        self.p2["lines"] = [s for s in self.p2["lines"] if not s.startswith("表注")]
        with self.assertRaisesRegex(Review, "表注"):
            build(self.m, self.raw)

    def test_wrong_unit(self):
        self.p2["lines"] = [s.replace("人 / 晚", "人 / 月") for s in self.p2["lines"]]
        with self.assertRaisesRegex(Review, "单位"):
            build(self.m, self.raw)

    def test_duplicate_city(self):
        self.rows[2][0] = "上海"
        with self.assertRaisesRegex(Review, "城市或岗位组合"):
            build(self.m, self.raw)

    def test_missing_article(self):
        self.p2["lines"] = [s for s in self.p2["lines"] if not s.startswith("第六条")]
        with self.assertRaisesRegex(Review, "缺条"):
            build(self.m, self.raw)

    def test_date_on_paper_must_match(self):
        self.m["versions"][0]["valid_from"] = "2026-01-02"
        with self.assertRaisesRegex(Review, "正文有效期"):
            build(self.m, self.raw)

    def test_intersection_rejected(self):
        self.m["versions"][0]["valid_to"] = "2026-07-02"
        with self.assertRaisesRegex(Review, "重叠"):
            check_dates(self.m["versions"])

    def test_repeated_id(self):
        with self.assertRaisesRegex(Review, "编号"):
            validate(self.m, self.chunks + self.chunks[:1])

    def test_idempotent_import(self):
        self.load()
        self.assertEqual(self.load(), 0)
        self.assertEqual(self.count(), 22)

    def test_same_version_not_overwritten(self):
        self.load()
        self.chunks[0]["text"] = "模拟内容被更改"
        with self.assertRaisesRegex(Review, "回读"):
            self.load()
        self.assertNotIn("被更改", clause(self.db, "2026-02-01", "A01")["text"])

    def test_bad_sample_rolls_back_but_keeps_prior_version(self):
        m = deepcopy(self.m)
        m["versions"] = m["versions"][:1]
        m["checks"] = m["checks"][:1]
        publish(self.db, m, build(m, self.raw))
        self.rows[1][1] = "40"
        with self.assertRaisesRegex(Review, "抽查失败"):
            publish(self.db, self.m, build(self.m, self.raw))
        self.assertEqual(self.count(), 11)
        self.assertEqual(limit(self.db, "2026-06-30", "上海", "普通员工")["amount_yuan"], 350)
        with self.assertRaises(NoEvidence):
            limit(self.db, "2026-07-01", "上海", "普通员工")

    def test_boundary(self):
        self.load()
        for d, ver, value in (("2026-06-30", "V1", 350), ("2026-07-01", "V2", 400)):
            c = limit(self.db, d, "上海", "普通员工")
            self.assertEqual((c["version"], c["amount_yuan"]), (ver, value))

    def test_all_cells_and_sources(self):
        self.load()
        grid = [[[350,500],[400,550],[300,450]], [[400,550],[450,600],[320,480]]]
        for v, night in enumerate(("2026-06-30","2026-07-01"),1):
            for r, city in enumerate(("上海","北京","杭州"),1):
                for j, role in enumerate(("普通员工","部门负责人"),2):
                    c = limit(self.db, night, city, role)
                    self.assertEqual(c["amount_yuan"], grid[v-1][r-1][j-2])
                    self.assertEqual(c["unit"], "元/人/晚")
                    self.assertEqual(c["chunk_id"], f"TRAVEL-V{v}-P2-A05-R{r}-C{j}")
                    self.assertIn("含税", c["text"])
                    self.assertIn(city, c["text"])
                    self.assertIn(role, c["text"])

    def test_missing_context(self):
        self.load()
        for args in [(None,"上海","普通员工"),("2026-07-02",None,"普通员工"),("2026-07-02","上海",None)]:
            with self.assertRaises(NoEvidence):
                limit(self.db, *args)

    def test_no_fallback(self):
        self.load()
        for args in [("2025-12-31","上海","普通员工"),("2026-07-02","成都","普通员工"),
                     ("2026-07-02","上海","临时岗位")]:
            with self.assertRaises(NoEvidence):
                limit(self.db, *args)

    def test_invalid_dates(self):
        self.load()
        for night in ("2026-06-31","20260701","2026-1-1"):
            with self.assertRaises(Review):
                limit(self.db, night, "上海", "普通员工")

    def test_no_offset_between_nights(self):
        self.load()
        status, bills = assess(self.db,"上海","普通员工",[("2026-06-30",40000),("2026-07-01",35000)])
        self.assertEqual(status, "REVIEW")
        self.assertEqual([b["excess_fen"] for b in bills], [5000, 0])
        self.assertEqual(bills[0]["review_basis"],"TRAVEL-V1-P1-A03")
        self.assertEqual(bills[1]["date_basis"],"TRAVEL-V2-P1-A02")

    def test_equality_is_not_over(self):
        self.load()
        status, _ = assess(self.db,"上海","普通员工",[("2026-06-30",35000),("2026-07-01",40000)])
        self.assertEqual(status, "CHECKED")

    def test_duplicate_night_and_negative_amount(self):
        self.load()
        for items in [[("2026-07-01",-10)], [("2026-07-01",1),("2026-07-01",1)]]:
            with self.assertRaises(Review):
                assess(self.db,"上海","普通员工",items)


if __name__ == "__main__":
    unittest.main()
