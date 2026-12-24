"""识别教学模板的字段。只读本地虚构练习单，无真实票据上传功能。"""

from pathlib import Path
from datetime import date
import json, re, unicodedata, hashlib, subprocess, os
from io import BytesIO

BASE = Path(__file__).resolve().parent
DATA = BASE / "samples"
FIELDS = (
    "发票号码",
    "开票日期",
    "购买方",
    "购买方标识",
    "销售方",
    "项目名称",
    "不含税金额",
    "税额",
    "价税合计",
)
MONEY = FIELDS[-3:]


class Review(ValueError):
    """保留稳定的错误标识，避免把原文或本地路径放进对话。"""


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def load_json(name):
    return json.loads((DATA / name).read_text(encoding="utf-8-sig"))


def load_pdf(live=None):
    blob = (DATA / "training.pdf").read_bytes()
    meta = load_json("text.json")
    if digest(blob) != meta["sha256"]:
        raise Review("SAMPLE_CHANGED")
    if live is not False:
        try:
            from pypdf import PdfReader
        except ImportError:
            if live:
                raise Review("PYPDF_NEEDED_FOR_LIVE")
        else:
            try:
                pages = [p.extract_text() for p in PdfReader(BytesIO(blob)).pages]
            except Exception as exc:
                raise Review("UNREADABLE_PDF") from exc
            if len(pages) != 3:
                raise Review("CHECK_PAGE_COUNT")
            return pages, "PDF 文本层"
    return meta["pages"], "PDF 文本快照"


def pairs(page, first, count):
    raw = [s.strip() for s in page.splitlines() if s.strip()]
    if raw.count(first) != 1:
        raise Review("CHECK_HEADER")
    i = raw.index(first)
    part = raw[i : i + 2 * count]
    if len(part) != count * 2 or len(set(part[::2])) != count:
        raise Review("CHECK_ROWS")
    return dict(zip(part[::2], part[1::2], strict=True))


def read_fields(page):
    rows = pairs(page, FIELDS[0], len(FIELDS))
    if tuple(rows) != FIELDS:
        raise Review("CHECK_LAYOUT")
    return rows


def ocr_words(live=False):
    if not live:
        info = load_json("ocr.json")
    else:
        if os.name != "nt":
            raise Review("REQUIRES_WINDOWS_OCR")
        exe = Path(os.environ["WINDIR"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        cmd = [str(exe), "-NoProfile", "-NonInteractive", "-File", str(BASE / "ocr.ps1")]
        try:
            info = json.loads(subprocess.check_output(cmd, timeout=45))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise Review("OCR_UNAVAILABLE") from exc
    if info["sha256"] != digest((DATA / "scan.png").read_bytes()):
        raise Review("SCAN_CHANGED")
    return info


def read_ocr(info):
    # 本班样例固定为双栏，按文字框中心点组行。原始字符留给核对，绝不把识别出的中点直接改成小数点。
    words = info["words"]
    w, h = info["width"], info["height"]
    lines = []
    for i in range(len(FIELDS)):
        y = 156 + 42 * i
        group = sorted(
            [z for z in words if y - 24 < 620 * (z["y"] + z["h"] / 2) / h < y + 10],
            key=lambda z: z["x"],
        )
        label = "".join(z["text"] for z in group if z["x"] / w < 0.34)
        value = "".join(z["text"] for z in group if z["x"] / w >= 0.34)
        if label != FIELDS[i]:
            raise Review("OCR_LABEL_UNCERTAIN")
        lines.append((label, value))
    return dict(lines)


def normal(s):
    return unicodedata.normalize("NFKC", s).strip()


def fen(s):
    # 仅接收本教学模板的无分隔符、非负、两位小数格式。禁止 float 和猜测小数点。
    s = normal(s)
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\.[0-9]{2}", s):
        raise Review("CHECK_MONEY")
    whole, small = s.split(".")
    return int(whole) * 100 + int(small)


def day(s):
    try:
        dt = date.fromisoformat(s)
        if dt.isoformat() != s:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise Review("CHECK_DATE") from exc
    return dt


def normalize_invoice(fields):
    if set(fields) != set(FIELDS) or any(
        not isinstance(v, str) or not v.strip() for v in fields.values()
    ):
        raise Review("CHECK_FIELDS")
    d = {k: normal(v) for k, v in fields.items()}
    # 这里只检查长度与字符。0000 是故意设置的虚构前缀，没有税务效力。
    if not re.fullmatch("[0-9]{20}", d["发票号码"]):
        raise Review("CHECK_NUMBER")
    day(d["开票日期"])
    net, tax, total = [fen(d[k]) for k in MONEY]
    if total <= 0 or net + tax != total:
        raise Review("TOTAL_CONFLICT")
    return dict(
        kind="DEMO_DIGITAL",
        number=d["发票号码"],
        issued=d["开票日期"],
        buyer=d["购买方"],
        buyer_id=d["购买方标识"],
        seller=d["销售方"],
        item=d["项目名称"],
        net_fen=net,
        tax_fen=tax,
        total_fen=total,
    )


def statement(page):
    rows = pairs(page, "行程编号", 9)
    if (
        list(rows)[:6] != ["行程编号", "住宿城市", "酒店名称", "入住日期", "退房日期", "币种"]
        or list(rows)[-1] != "房费合计"
    ):
        raise Review("CHECK_FOLIO")
    amounts = [(day(k).isoformat(), fen(rows[k])) for k in list(rows)[6:8]]
    return dict(
        trip=rows["行程编号"],
        city=rows["住宿城市"],
        hotel=rows["酒店名称"],
        start=rows["入住日期"],
        end=rows["退房日期"],
        currency=rows["币种"],
        nights=amounts,
        total_fen=fen(rows["房费合计"]),
    )
