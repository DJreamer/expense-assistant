"""CPU-only, pinned local ONNX model. No automatic file or network downloads."""

import hashlib
import logging
import os
import re
from functools import lru_cache
from pathlib import Path

from .db import check, digest

MODEL = "Xenova/bge-small-zh-v1.5@75c43b069aac4d136ba6bc1122f995fedcfd2781"
FILES = {
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    "model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
}


@lru_cache
def segmenter():
    import jieba

    jieba.setLogLevel(logging.ERROR)
    words = jieba.Tokenizer()
    for word in [
        "住宿费",
        "水单",
        "间夜",
        "住宿明细",
        "出差补助",
        "职级",
        "一线城市",
        "登机牌",
        "城际交通",
        "票据",
        "市内交通费",
    ]:
        words.add_word(word)
    return words


def terms(text):
    return " ".join(
        x
        for x in segmenter().lcut(text.lower(), HMM=False)
        if re.fullmatch(r"[\w]+", x)
    )


@lru_cache
def load_model():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    root = Path(os.environ.get("M07_MODEL_DIR", "models/embed"))
    for name, sha in FILES.items():
        check(
            (root / name).is_file()
            and hashlib.sha256((root / name).read_bytes()).hexdigest() == sha,
            f"请在 M07_MODEL_DIR 安装校验通过的 {name}，然后重试索引",
        )
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer, ort.InferenceSession(
        str(root / "model_quantized.onnx"), opts, providers=["CPUExecutionProvider"]
    )


def vector(text, query=False):
    import numpy as np

    tokenizer, session = load_model()
    ids = tokenizer.encode(
        ("为这个句子生成表示以用于检索相关文章：" if query else "") + text
    ).ids
    check(len(ids) <= 512, "超过 512 个词元，请按完整语义拆分后重审", 422)
    data = np.array([ids], dtype=np.int64)
    inputs = {
        "input_ids": data,
        "attention_mask": np.ones_like(data),
        "token_type_ids": np.zeros_like(data),
    }
    y = session.run(
        ["last_hidden_state"], {i.name: inputs[i.name] for i in session.get_inputs()}
    )[0][0, 0]
    check(
        y.shape == (512,) and np.isfinite(y).all() and np.linalg.norm(y) > 0, "向量异常"
    )
    return (y / np.linalg.norm(y)).tolist()


def build(chunks, cache):
    result = []
    for c in chunks:
        if c["included"]:
            text = c["path"] + " " + c["body"]
            key = digest(text.encode())
            if key not in cache:
                cache[key] = vector(text)
            result.append((c["id"], key, terms(text), cache[key]))
    return result
