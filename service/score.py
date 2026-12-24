"""给问题与候选正文配对打分。默认练习只读真实推理时保存的分数。"""
import argparse
import hashlib
import json
import math
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
REPO = "Xenova/bge-reranker-base"
REV = "280bcc27a84e0b898c251e06fddb25171bd9b101"
FILES = {
    "model_quantized.onnx": "dd98f3e67837d23210a6b7550c08cced4f61845b940ac45be3565840a10f3244",
    "tokenizer.json": "48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c",
}


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def pair_key(question, text):
    return hashlib.sha256(json.dumps([question, text], ensure_ascii=False).encode()).hexdigest()


def local_scorer(folder):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer
    for name, digest in FILES.items():
        path = Path(folder) / name
        if not path.is_file():
            raise FileNotFoundError(f"未找到 {path}，参见 README.md")
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError(f"模型文件不匹配 {name}")
    tokenizer = Tokenizer.from_file(str(Path(folder)/"tokenizer.json"))
    tokenizer.no_truncation()
    config = ort.SessionOptions()
    config.intra_op_num_threads = 2
    config.inter_op_num_threads = 1
    model = ort.InferenceSession(str(Path(folder)/"model_quantized.onnx"), config,
                                 providers=["CPUExecutionProvider"])
    names = {item.name for item in model.get_inputs()}

    def score(question, text):
        # 对问题和证据一起编码，使用配对输入的特殊分隔符。
        pair = tokenizer.encode(question, text)
        if len(pair.ids) > 512:
            raise ValueError("演示仅处理不超过 512 token 的问句与候选对，请先缩短输入")
        fields = {"input_ids":pair.ids, "attention_mask":pair.attention_mask,
                  "token_type_ids":pair.type_ids}
        feed = {k:np.array([fields[k]], dtype=np.int64) for k in names}
        logit = float(model.run(["logits"], feed)[0].item())
        if not math.isfinite(logit):
            raise ValueError("精排模型返回值无效")
        return logit  # 越高越相关，不表示答案正确的概率
    return score


def cached_scorer():
    saved = load("scores.json")
    if saved["revision"] != REV or saved["model"] != REPO:
        raise ValueError("模型版本已更换，请重新打分")

    def score(question, text):
        key = pair_key(question, text)
        if key not in saved["pairs"]:
            raise ValueError("问题或原文已变动，请重新打分")
        return saved["pairs"][key]
    return score
