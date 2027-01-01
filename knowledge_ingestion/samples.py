"""Synthetic test fixtures. python -m knowledge_ingestion.samples --out var/demo"""

import argparse
import io
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))


def begin():
    data = io.BytesIO()
    pdf = Canvas(data, pagesize=(595, 842), invariant=1)
    pdf.setFont("STSong-Light", 13)
    return data, pdf


def grid(pdf, top, rows):
    for i, row in enumerate(rows):
        for j, word in enumerate(row):
            x, y = 55 + 116 * j, top - 32 * i
            pdf.rect(x, y - 32, 116, 32)
            pdf.drawString(x + 8, y - 20, word)


def base(price="550"):
    data, pdf = begin()
    pdf.drawString(55, 775, "第一条 差旅住宿费管理")
    pdf.drawString(55, 735, "（1）住宿费标准（单位：元/间夜）")
    grid(
        pdf,
        715,
        [
            ["职级", "一线城市", "二线城市", "三线城市"],
            ["其他", price, "450", "350"],
            ["M4", "900", "750", "580"],
            ["M3、P5", "650", "550", "450"],
        ],
    )
    pdf.drawString(55, 550, "（2）住宿费报销须附酒店水单。")
    pdf.drawString(55, 500, "第二条 城市级别定义")
    grid(
        pdf,
        480,
        [
            ["行政区划", "一线城市", "二线城市", "三线城市"],
            ["浙江", "杭州、宁波", "嘉兴", "其他城市"],
        ],
    )
    pdf.showPage()
    pdf.setFont("STSong-Light", 13)
    grid(
        pdf,
        760,
        [["甘肃", "", "兰州", "其他城市"], ["新疆", "", "乌鲁木齐", "其他城市"]],
    )
    pdf.drawString(55, 600, "第三条 差旅报销凭证")
    pdf.drawString(55, 550, "（1）差旅费报销时应提交")
    pdf.showPage()
    pdf.setFont("STSong-Light", 13)
    pdf.drawString(55, 750, "批准的出差申请。")
    pdf.drawString(55, 670, "第四条 固定资产管理")
    pdf.drawString(55, 620, "设备折旧按资产类别归集。")
    pdf.save()
    return data.getvalue()


def notice(body="自七月一日起，其他职级在一线城市的住宿费上限调整为600元。"):
    data, pdf = begin()
    pdf.drawString(55, 720, body)
    pdf.save()
    return data.getvalue()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=Path("var/demo"))
    out = p.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    (out / "basic.pdf").write_bytes(base())
    (out / "notice.pdf").write_bytes(notice())
    (out / "revision.pdf").write_bytes(base("620"))
    print(out.resolve())
