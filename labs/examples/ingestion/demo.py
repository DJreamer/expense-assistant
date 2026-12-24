"""运行 python -B demo.py --all。加 --pdf 可从 PDF 重建版面，需 pdfplumber。"""
import argparse
from contextlib import closing
from copy import deepcopy
import json

from parse_pdf import register, layouts, Review
from chunking import build
from knowledge import connect, publish, clause, limit, assess, NoEvidence

CASES = {
    "pipeline": "从文件到发布",
    "row": "表格单元格如何变成知识块",
    "switch": "同一城市和岗位，跨越换版日",
    "trip": "相同总价，两种逐晚分配",
    "materials": "提交凭证与引用",
    "missing": "没有证据时不猜测金额",
    "rollback": "抽查未通过时保留原版",
}


def cite(fact):
    loc = f"表 1，{fact['city']}行、{fact['role']}列" if fact["kind"] == "limit" else fact["article"]
    return f"《{fact['title']}》{fact['version']} 第 {fact['page']} 页，{loc}"


def show_limit(db, night, city, role):
    try:
        hit = limit(db, night, city, role)
        print(f"  {night} | {hit['amount_yuan']} {hit['unit']} | {cite(hit)}")
    except (NoEvidence, Review) as ex:
        print(f"  {night or '日期缺失'} | {city or '城市缺失'} | {role or '岗位缺失'} | {ex}")


def demo(name, db, m, layout, chunks, live):
    print(f"\n案例 {name} · {CASES[name]}")
    if name == "pipeline":
        print("  1 登记文件    ", len(m["versions"]), "版 PDF，核对文件摘要")
        print("  2 提取版面    ", "实时解析 PDF" if live else "读取已提取的版面快照",
              "，共", sum(len(v["pages"]) for v in layout.values()), "页")
        print("  3 清洗正文     移除模板页眉页脚，核对版本日期")
        print("  4 还原结构     每版 2 章、6 条、1 张限额表")
        print("  5 切分知识块  ", sum(c["kind"] == "clause" for c in chunks),
              "个条款块 +", sum(c["kind"] == "limit" for c in chunks), "个限额块")
        print("  6 标注元数据   版号、有效期、页码、条号和单元格位置")
        print("  7 检查质量     校验城市、岗位、金额、单位和版本区间")
        print("  8 写入数据库  ", db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], "个知识块")
        print("  9 回读并发布  ", len(m["checks"]), "个预设抽查点全部通过")
        print("  重复导入新增", publish(db, m, chunks), "条记录")
    elif name == "row":
        rows = layout["V2"]["pages"][1]["tables"][0]["rows"]
        print("  原表表头", " | ".join(rows[0]))
        print("  原表首行", " | ".join(rows[1]))
        fact = limit(db, "2026-07-01", "上海", "普通员工")
        print("  入库记录")
        print(json.dumps(fact, indent=2, ensure_ascii=False))
    elif name == "switch":
        for night in ("2026-06-30", "2026-07-01"):
            show_limit(db, night, "上海", "普通员工")
        print("  选版依据", cite(clause(db, "2026-07-01", "A02")))
    elif name == "trip":
        print("  上海 · 普通员工 · 7 月 2 日退房 · 7 月 8 日提交")
        for amounts in ((40000, 35000), (35000, 40000)):
            state, bills = assess(db, "上海", "普通员工",
                                  list(zip(("2026-06-30", "2026-07-01"), amounts)))
            for bill in bills:
                f = bill["evidence"]
                print(f"  {bill['night']}  {f['version']}  房费 {bill['paid_fen']/100:.0f} 元"
                      f"  限额 {f['amount_yuan']} 元  超额 {bill['excess_fen']/100:.0f} 元"
                      f"  [{f['chunk_id']}]")
            print(f"  总价 {sum(amounts)/100:.0f} 元，逐晚预检结果 {state}")
        print("  两版第 1 页第二、三条给出选版和逐晚核算依据。")
    elif name == "materials":
        hit = clause(db, "2026-07-01", "A04")
        print(" ", hit["text"])
        print(" ", cite(hit))
    elif name == "missing":
        for args in [(None, "上海", "普通员工"), ("2026-07-01", "上海", None),
                     ("2026-07-01", "成都", "普通员工"), ("2025-12-31", "上海", "普通员工")]:
            show_limit(db, *args)
    elif name == "rollback":
        first = deepcopy(m)
        first["versions"] = first["versions"][:1]
        first["checks"] = first["checks"][:1]
        with closing(connect()) as test:
            publish(test, first, build(first, layout))
            bad = deepcopy(layout)
            bad["V2"]["pages"][1]["tables"][0]["rows"][1][1] = "40"
            try:
                publish(test, m, build(m, bad))
            except Review as ex:
                print("  模拟把上海 V2 的 400 误读为 40，", ex)
            print("  库内仍有", test.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], "个块")
            show_limit(test, "2026-06-30", "上海", "普通员工")
            show_limit(test, "2026-07-01", "上海", "普通员工")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true")
    group.add_argument("--case", choices=CASES, default="pipeline")
    group.add_argument("--night", help="查询某个住宿夜，如 2026-07-01")
    parser.add_argument("--city", default="上海", help="自选查询的城市，教学默认值为上海")
    parser.add_argument("--role", default="普通员工", help="自选查询的岗位，教学默认值为普通员工")
    parser.add_argument("--pdf", action="store_true", help="直接解析 PDF 文件")
    args = parser.parse_args()
    m = register()
    layout = layouts(m, args.pdf)
    chunks = build(m, layout)
    with closing(connect()) as db:
        publish(db, m, chunks)
        if args.night:
            show_limit(db, args.night, args.city, args.role)
        else:
            for name in CASES if args.all else [args.case]:
                demo(name, db, m, layout, chunks, args.pdf)


if __name__ == "__main__":
    main()
