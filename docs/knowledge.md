# 从制度 PDF 到带出处的回答

[项目首页](../README.md) · [快速回顾](review.md) · [入库代码](../labs/examples/ingestion/README.md) · [评测与错题](../labs/evaluation-notes.md)

## 先区分两个问题

「上海住一晚可以报多少钱？」需要给出可核对的制度条款。「这笔住宿是否超标？」需要按每晚的日期、城市、岗位和实付金额计算。两条路径使用同一套样例制度，输出和出错后果不同。

```mermaid
flowchart TD
    PDF["V1 和 V2 制度 PDF"] --> Parse["解析章节、条款、表格与表注"]
    Parse --> Chunks["校验后发布知识块快照"]
    Chunks --> Exact["按日期、城市和岗位读取结构化限额"]
    Exact --> Pre["逐晚比较整数分，生成预检结果"]
    Chunks --> Filter["生效区间与适用范围过滤"]
    Filter --> Dense["pgvector 语义召回"]
    Filter --> Text["PostgreSQL 全文召回"]
    Dense --> Fuse["按知识块编号去重，RRF 融合"]
    Text --> Fuse
    Fuse --> Rank["BGE Reranker 精排"]
    Rank --> Ans["检查费用范围，规则摘录，校验出处"]
```

入库由独立实验完成。服务读取预备好的快照，默认问答会复用预先得到的召回列表和模型分数。网页上传接口只接收样例票据，不负责重新发布制度。

## 翻一遍原文

打开 [旧版 V1](../service/samples/lodging-v1.pdf) 和 [新版 V2](../service/samples/lodging-v2.pdf)。第 1 页说明如何选版和处理超额，第 2 页给出住宿额度。两版规定均为本项目的虚构样例。

| 住宿夜开始日期 | 命中的版本 | 上海普通员工限额 | 这晚实付 | 预检 |
|---|---|---|---|---|
| 2026-06-30 | V1 | 350 元 | 400 元 | 超额 50 元 |
| 2026-07-01 | V2 | 400 元 | 350 元 | 未超标 |

两晚合计 750 元，整笔仍需复核。把两晚金额互换，总额不变，逐晚都通过。可通过以下独立实验验证换版边界。

```bash
python -B labs/examples/ingestion/demo.py --case trip
```

[版本登记表](../labs/examples/ingestion/manifest.json) 以左闭右开区间表示生效日期，即 `valid_from <= night` 且 `night < valid_to`，结束日期为空时没有上界。[预检](../service/checks.py) 每晚分别取限额。主服务的演示问答使用样例行程开始日 2026-07-01、上海、普通员工。跨版本日期来自独立实验，网页没有自由编辑行程的入口。

### 为什么不能只保存一个 400

[版面解析](../labs/examples/ingestion/parse_pdf.py) 从带文本层的固定模板中提取正文和实线网格。[分块程序](../labs/examples/ingestion/chunking.py) 按条文结构切分，短条款整条保留，限额表按城市和岗位拆成单元格，随数字保存单位、表注、版号及定位信息。

从 [知识块文件](../service/data/chunks.json) 搜索 `TRAVEL-V2-P2-A05-R1-C2`。它定位到新版第 2 页第五条、第一行数据第二列。预检读 `amount_yuan`，问答读携带口径的 `text`。表格转写句由字段拼成，引用时可以回到原表核对。

## 跟一次问答

以「上海普通员工住酒店，一晚能报多少钱？」为例，入口是 [policy.search](../service/policy.py)。

1. **先限制范围。** [向量 SQL](../service/live/dense.sql) 和 [全文 SQL](../service/live/lexical.sql) 都带版本日期与适用条件。通用条款可以保留，限额表按已知城市和岗位筛选。排序前还会再次检查候选资格。
2. **两条路线分别取候选。** 向量路线用 BGE 编码问题，按余弦距离排序。全文路线利用预分词的正文和查询词，按全文相关度排序。实时模式在本地临时 PGlite 实例中执行。
3. **合并排名。** [fuse](../service/ranking.py) 让每路名次 `r` 对该块贡献 `1 / (60 + r)`。同一路重复出现只计第一次，未命中的路线贡献为零。两路分别排第 1、第 3 的块得分约为 0.03227，单路第 1 约为 0.01639。
4. **精排并固定引用序号。** 主服务每路最多取 8 条，融合后最多让 [BGE Reranker](../service/score.py) 对 8 组问题和正文打分，保留前 5 条。这里的数值是配置上限。
5. **检查费用范围和原句。** [scope_v2.py](../service/scope_v2.py) 和 [evidence.py](../service/evidence.py) 判断能否回答，检查候选编号、适用版本、摘录与结构化金额。只有住宿制度时，询问晚餐限额应得到 `ABSTAIN`。

## 用两道错题定位问题

### Q11 找到了正确条款，但没有答到问题

```bash
python -B labs/eval/evaluate.py --case Q11
```

问题问水单上要列出哪些内容。候选中已有第四条，程序摘录了需要提交发票和水单的句子，漏掉下一句的入住日期、退房日期和逐晚房费。这个例子应该优先检查需求识别和句子选择。

### Q32 精排后少了一条必要证据

```bash
python -B labs/eval/evaluate.py --case Q32 --method rrf --k 5
python -B labs/eval/evaluate.py --case Q32 --method rerank --k 5
```

问题同时问水单内容和超额后果。融合结果含第四条和第三条，精排把第三条排到第六，截取前五后只能部分回答。即使把第三条保留下来，还需要修复 Q11 暴露的句子选择问题。

[题集](../labs/eval/data/cases.csv) 和 [判分程序](../labs/eval/evaluate.py) 用来比较离线方案。样例由同一方编写和检查，不能据此推断真实员工问答表现。

## 默认模式与实时模式

| 环节 | 默认模式 | 主服务 `--live` |
|---|---|---|
| 问题 | 仅四个预存问句 | 网页仍有四个选项，HTTP 允许自定义提问 |
| 召回 | 读已保存的两路候选 | 实时编码问题、执行两路 SQL |
| 排名 | 实时融合，读取预存精排分数 | 实时融合，运行本地 BGE 精排 |
| 回答 | 规则摘录与出处校验 | 同一套规则摘录与出处校验 |

若要重算，请按[主服务说明](../service/README.md)的固定版本准备模型及分词器。根目录下，向量模型放入 `service/models/embed/`，精排模型放入 `service/models/rerank/`。每个目录各含一份 `tokenizer.json` 和 `model_quantized.onnx`。也可设置 `EXPENSE_EMBED` 与 `EXPENSE_RERANK` 指向本地模型目录。

```bash
python -m pip install -r service/live/requirements.txt
npm ci --prefix service/live
python -B service/http_demo.py --case lost --live
```

在运行输出中检查 `mode` 为 `live`。用 `python -B service/server.py --live --open` 可打开网页。临时库每次查询都会重建，只适合小规模演示。独立工具循环的同名 `--live` 参数会调用外部模型，详见[工具实验说明](../labs/examples/loop/README.md)。
