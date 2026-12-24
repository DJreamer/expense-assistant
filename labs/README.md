# 独立实验 · 差旅费控助手

本地个人项目，围绕两件事展开。员工可以在报销过程中查住宿制度。提交请求超时时，应用需要查清原单状态，避免重复建单。

[项目首页](../README.md) · [评测与错题复盘](evaluation-notes.md) · [自动化验证](../docs/testing.md)

## 直接演示

本页命令都从仓库的 `labs/` 目录运行，使用 Python 3.11 或更高版本。这里的实验各自维护工具、状态名和样例编号。查看网页实际行为请以 [service](../service/README.md) 为准。离线回放只需要标准库，无需密钥和外部服务。建议先看三条命令。

~~~powershell
python -B walkthrough.py
python -B eval/evaluate.py
python -B examples/submission/demo.py --case race
~~~

[主流程](walkthrough.py) 用上海普通员工的两晚住宿做演示。逐晚金额与按日期查出的结构化限额比较。预检后生成待确认草稿，插入一次带原文出处的制度问答，再由模拟本人点击确认。财务端已建单但响应丢失，再次点击只读取待核实状态，随后按原请求号查到回执。两个 SQLite 库均在临时目录，关闭后清理。

| 追加参数 | 观察内容 |
|---|---|
| `--case hold` | 保持待确认状态，无财务单据 |
| `--case normal` | 正常确认，重复点击仍为一张单 |
| `--case lost` | 建单后丢回执，查询原单后恢复 |
| `--case before` | 请求没到财务端，查询无结果时仍待核实 |
| `--case over` | 450 元和 350 元不能互抵，转复核 |
| `--case stale` | 用户编辑后生成新版草稿，旧卡被拒绝 |

**实现范围。** 使用固定的工具请求和模拟用户操作。对话模型与财务接口均为模拟，没有真实企业部署、外部发票查验、用户数据或线上指标。Python 实际执行工具校验、状态机和事务。两路 SQL 和两个 BGE 模型已在本地运行，默认演示加载检索与打分快照，实时完成融合、排序与原句校验。回答使用有限的中文规则。问答给出条款解释，金额预检独立读取结构化限额，避免依赖文本回答做写入决策。各专题独立运行，主流程将查询、确认和查单串在一起。

## 源码入口

- [Function Calling](examples/loop/expense_loop.py) 及 [流式工具参数合并](examples/loop/chat_io.py)。运行 `python -B examples/loop/expense_loop.py --stream`。
- [工作流](examples/state/workflow.py) 与 [工具权限](examples/tools/harness.py)。运行 `python -B examples/tools/demo.py --case readonly`。
- [提交登记](examples/submission/submission.py) 和 [异常恢复](examples/submission/recovery.py)。运行 `python -B examples/submission/demo.py --case restart`。
- [模拟制度入库](examples/ingestion/README.md)。运行 `python -B examples/ingestion/demo.py --case trip`。解析后的知识块和评测数据一致。
- [检索](eval/live/retrieval.mjs)、[排名](eval/ranking.py)、[原句校验](eval/evidence.py) 和 [评测](eval/evaluate.py)。运行 `python -B eval/evaluate.py --errors`，或用 `--case Q32 --method rrf --k 5` 比较一个配置。
- [费用类别回归](eval/regression.py)。运行 `python -B eval/scope_v2.py` 查看两次测试及差异。

用 `python -B verify.py` 运行 6 组共 113 项测试。未安装 pdfplumber 时会跳过 1 项直接解析 PDF 的比对。可通过 `python -m pip install pdfplumber==0.11.9` 启用。测试数与问答题目数分别统计。

## 如需重算向量、SQL 排名与模型分数

保持 `eval/data` 的文件不变。离线演示无需本节。环境使用 Python 3.13、Node.js 24 和 CPU 版 ONNX Runtime。模型不包含在压缩包内。可按下面的固定版本链接准备公开文件，程序校验摘要后加载。路径按 `labs/` 目录计算。

1. 把 [向量模型](https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/75c43b069aac4d136ba6bc1122f995fedcfd2781/onnx/model_quantized.onnx) 和 [对应分词器](https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/75c43b069aac4d136ba6bc1122f995fedcfd2781/tokenizer.json) 放进 `models/embed`。
2. 把 [精排模型](https://huggingface.co/Xenova/bge-reranker-base/resolve/280bcc27a84e0b898c251e06fddb25171bd9b101/onnx/model_quantized.onnx) 和 [对应分词器](https://huggingface.co/Xenova/bge-reranker-base/resolve/280bcc27a84e0b898c251e06fddb25171bd9b101/tokenizer.json) 放进 `models/rerank`。两个目录各有 model_quantized.onnx 和 tokenizer.json。
3. 安装依赖并重算，向量编码会和原快照比对，SQL 在临时 PGlite 实例执行。为保持实验可复现，修改冻结文件或自动切换换行符会触发校验。

~~~powershell
python -m pip install -r eval/live/requirements.txt
npm ci --prefix eval/live
python -B eval/rebuild.py --embed-dir models/embed --rerank-dir models/rerank
python -B eval/evaluate.py --snapshot eval/recomputed --write eval/recomputed/report
~~~

主实验为每路至多 8 条、RRF 后精排前 8 条、保留前 5 条。[原始标签](eval/data/cases.csv) 先于模型运行写入。两路各取 3 条的对照实验在报告中作为单独配置记录。快照只保存模型分数和检索结果。判分时每次重新比较状态、原句及来源。
