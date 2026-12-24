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
        # 与上一课的单独编码不同，这里对两段文本一起编码，使用配对输入的特殊分隔符。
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


def rebuild(folder):
    scorer = local_scorer(folder)
    docs = {c["chunk_id"]:c for c in load("chunks.json")}
    scores = {}
    # 离线计算本课可能用到的全部候选对，便于切换每路上限和精排预算。
    for q in load("retrieval8.json"):
        for item in q["candidates"]:
            text = docs[item["chunk_id"]]["text"]
            key = pair_key(q["question"], text)
            if key not in scores:
                scores[key] = scorer(q["question"], text)
    blob = {"model":REPO, "revision":REV, "output":"logits", "pairs":scores}
    tmp = DATA/"scores.tmp"
    tmp.write_text(json.dumps(blob,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(DATA/"scores.json")
    print(f"已计算 {len(scores)} 对不同的问题与正文。")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model-dir",type=Path,default=BASE/"model")
    rebuild(cli.parse_args().model_dir)
