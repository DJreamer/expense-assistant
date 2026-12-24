"""第 1、2 步。读取教学登记表，按页分别提取正文和带实线的表格。"""
import hashlib
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent


class Review(ValueError):
    """源文件或结构没有通过检查，停止本批发布，交给人检查。"""


def check(ok, message):
    if not ok:
        raise Review(message)


def register():
    manifest = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
    for v in manifest["versions"]:
        raw = (BASE / v["file"]).read_bytes()
        check(hashlib.sha256(raw).hexdigest() == v["sha256"],
              f"{v['version']} 的文件与登记内容不一致")
    return manifest


def parse_file(path):
    try:
        import pdfplumber
    except ImportError as e:
        raise SystemExit("重新解析需安装 pdfplumber。去掉 --pdf 可使用附带版面快照。") from e
    pages = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            check(page.chars, f"第 {page.page_number} 页缺少文本层，需 OCR 或人工核验")
            tables = page.find_tables({
                "vertical_strategy": "lines_strict", "horizontal_strategy": "lines_strict"
            })
            boxes = [table.bbox for table in tables]

            def outside_tables(obj):
                if obj["object_type"] != "char":
                    return True
                x = (obj["x0"] + obj["x1"]) / 2
                y = (obj["top"] + obj["bottom"]) / 2
                return not any(l <= x <= r and t <= y <= b for l, t, r, b in boxes)

            # 先读表格，再剔除表格内字符，避免数字被重复拼到正文。
            text = page.filter(outside_tables).extract_text()
            pages.append({
                "page": page.page_number,
                "lines": text.splitlines(),
                "tables": [{"bbox": [round(x, 2) for x in t.bbox],
                            "rows": t.extract()} for t in tables],
            })
    return pages


def layouts(manifest, live=False):
    if live:
        return {v["version"]: {"sha256": v["sha256"], "pages": parse_file(BASE / v["file"])}
                for v in manifest["versions"]}
    cache = json.loads((BASE / "output/layout.json").read_text(encoding="utf-8"))
    for v in manifest["versions"]:
        check(cache[v["version"]]["sha256"] == v["sha256"], "版面快照与登记文件不匹配")
    return cache
