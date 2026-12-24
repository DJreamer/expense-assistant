"""可选的本地编码入口。固定问题的两路 SQL 查询只需要 node demo.mjs。"""
import argparse
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess
import sys
import warnings

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
MODEL = "Xenova/bge-small-zh-v1.5"
ASSETS = {
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    "model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
}
INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
STOP = set("什么 可以 怎么 怎么办 哪些 多少 多少钱 能否 是否 一个 需要 如何 还是 是不是 "
           "第一章 第二章 第一条 第二条 第三条 第四条 第五条 第六条".split())
DOMAIN = "普通员工 部门负责人 水单 明细单 逐晚 住宿 限额 生效日 抵扣 超标 发票 宾馆 含税".split()


def validate_model(folder):
    for name, digest in ASSETS.items():
        path = folder / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise SystemExit(f"缺少已核验的 {path}。请参见 README.md 的本地编码一节。")


def encoder(folder):
    """每条文本独立推理。中文词项和模型输入分别由 Jieba 和模型自己的 tokenizer 处理。"""
    validate_model(folder)
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        import jieba
    jieba.setLogLevel(logging.ERROR)
    cut = jieba.Tokenizer()
    for word in DOMAIN:
        cut.add_word(word, freq=200000)
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = 2
    settings.inter_op_num_threads = 1
    model = ort.InferenceSession(str(folder / "model_quantized.onnx"), settings,
                                 providers=["CPUExecutionProvider"])
    names = {i.name for i in model.get_inputs()}

    def encode(text, is_query):
        # 词项保留重复出现的位置，构造 tsquery 时再去重。
        terms = [s for s in cut.lcut(text.lower(), HMM=False)
                 if re.fullmatch(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}|[未无不非]", s) and s not in STOP]
        tokenized = tokenizer.encode((INSTRUCTION if is_query else "") + text)
        if len(tokenized.ids) > 512:
            raise ValueError("此练习单条上限为 512 token，请先拆分长文本")
        fields = dict(input_ids=tokenized.ids, token_type_ids=tokenized.type_ids,
                      attention_mask=tokenized.attention_mask)
        inputs = {k: np.array([v], dtype=np.int64) for k,v in fields.items() if k in names}
        output = model.run(["last_hidden_state"], inputs)[0]
        embedding = output[0, 0]  # CLS
        norm = np.linalg.norm(embedding)
        if embedding.shape != (512,) or not np.isfinite(norm) or norm == 0:
            raise ValueError("向量维度或范数异常")
        return {"text": text, "terms": terms,
                "vector": [round(float(x), 8) for x in embedding / norm]}
    return encode


def load(filename):
    return json.loads((DATA / filename).read_text(encoding="utf-8"))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model-dir", type=Path, default=BASE / "model")
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", action="store_true", help="重新计算全部知识块和样例问题的向量及词项")
    mode.add_argument("--question", help="在本机编码自定义问题并调用两路 SQL")
    cli.add_argument("--night", help="具体的住宿日期，格式 YYYY-MM-DD")
    cli.add_argument("--city")
    cli.add_argument("--role")
    args = cli.parse_args()
    if args.question is not None and (not args.question.strip() or not args.night):
        cli.error("自定义检索需要非空的 --question 和 --night")
    encode = encoder(args.model_dir)
    if args.build:
        docs, queries = {}, {}
        for c in load("chunks.json"):
            docs[c["chunk_id"]] = encode(c["text"], False)
        for q in load("questions.json"):
            queries[q["id"]] = encode(q["question"], True)
        data = {"model":MODEL, "revision":REVISION, "prefix":INSTRUCTION,
                "docs":docs, "queries":queries}
        out = DATA / "features.json"
        temp = out.with_suffix(".tmp")
        temp.write_text(json.dumps(data, separators=(",",":"), ensure_ascii=False), encoding="utf-8")
        temp.replace(out)
        print(f"完成 {len(docs)} 个知识块和 {len(queries)} 个问题的离线编码。")
    else:
        q = {"id":"local", "night":args.night, "city":args.city, "role":args.role,
             "question":args.question, "features":encode(args.question, True)}
        ret = subprocess.run(["node", str(BASE / "demo.mjs"), "--stdin"],
                             input=json.dumps(q, ensure_ascii=False).encode("utf-8"))
        sys.exit(ret.returncode)


if __name__ == "__main__":
    main()
