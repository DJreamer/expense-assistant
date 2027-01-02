# M08 回归评测

[本地启动](../README.md) · [设计指标与发布条件](../../docs/m08-architecture.md#7-评测与交付验证) · [开发集](datasets/dev.jsonl) · [测试分组](datasets/test.jsonl)

## 案例与限制

固定输入包含 200 个场景，其中 135 个单轮问题、20 个多轮对话、30 组共 50 笔依据查询，以及 15 个故障或权限用例。多轮的任意一步失败即记整题失败。故障用例使用模拟读取器或校验器，其他业务场景经 M07 解析、发布和读取。数据只含公开模拟制度与虚构条件。

开发分组 140 题，测试分组 60 题。首次运行测试分组时发现动车席别及后续职级追问未识别，修复后将该分组用于固定回归。已查看并用于修复的题目不能作为独立盲测。部分题目来自同一条款的不同问法，不能据此推断实际员工问答准确率。上线前还需另外准备按业务场景隔离的新题、独立人工复核和并发压测。

## 本机复现

从仓库根目录运行，先按[准备步骤](../README.md#1-启动本地联合应用)安装开发依赖与固定版本的本地 BGE 模型。以下示例仅对临时测试库操作，数据库名称必须以 `_test` 结尾。每次测试新建独立 schema，结束时删除该 schema。不要提供生产库连接。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m ruff check app knowledge_ingestion policy_retrieval
& $py -m pytest policy_retrieval/tests -q
$env:POSTGRES_PASSWORD = & $py -c "import secrets; print(secrets.token_hex(24))"
docker run --rm -d --name expense-m08-check -e POSTGRES_PASSWORD -e POSTGRES_DB=expense_test -p 127.0.0.1:55482:5432 pgvector/pgvector:pg16
docker exec expense-m08-check pg_isready -U postgres -d expense_test
```

等待数据库可用。下载[24 页公开文件](https://static.cninfo.com.cn/finalpage/2025-08-22/1224534498.PDF)，将其放在忽略目录 `var/` 下。输入文件须为 [requirements.json](../resources/requirements.json) 中的原件版本。以下命令运行两模块测试，并显式开启完整评测。

```powershell
$env:M07_TEST_DATABASE_URL = "postgresql+psycopg://postgres:$($env:POSTGRES_PASSWORD)@127.0.0.1:55482/expense_test"
$env:M07_MODEL_DIR = (Resolve-Path 'models/embed').Path
$env:M07_SAMPLE = (Resolve-Path 'var/1224534498.PDF').Path
$env:M08_EVALUATE = 'dev,test'
$env:M08_STRATEGIES = 'auto'
& $py -m pytest knowledge_ingestion/tests policy_retrieval/tests -q -s
```

生成服务在测试中默认禁用。模拟模型测试只使用内存 HTTP 响应。未指定测试库、原件、模型目录或评测开关时，部分测试跳过。使用替代向量时不得报告语义召回成绩。检查 pytest 的通过、跳过和失败数量。

```powershell
$env:M08_STRATEGIES = 'auto,lexical,vector,hybrid'
& $py -m pytest policy_retrieval/tests/test_evaluation.py -q -s
docker stop expense-m08-check
Remove-Item Env:M07_TEST_DATABASE_URL, Env:POSTGRES_PASSWORD, Env:M08_EVALUATE, Env:M08_STRATEGIES
```

## 判分与报告

1. [测试夹具](../tests/test_database.py)使用 2025-08-21 起执行的模拟主制度，显式补充票据及审批标签。评测再发布一份 **模拟** 的 2026-07-01 调价通知。以 2026-06-26 为提问日，职级默认为“其他”。预审缺项场景额外隐藏日志依据。不得将这些操作引入正常发布路径。
2. 问答检查状态、题目指定的事实片段、缺失字段、原文页码、引用对应和发布号。案例中已标注的文本业务键用于检索对照。仅对有 `keys` 的问题统计 Top-1、3、5 和 MRR。错误和未召回不从分母删除。当前每道标注题指定一个正例键，因此 Hit 与 All 的计数相同。最终引用覆盖 `cited_all` 与原始候选分开报告。未标注所有等义答案、禁止结论和完整证据组，语义正确性仍需人工审核。
3. 依据查询按明细核对顺序、费用、状态、预期标准及必要编号。单列明细通过数和错误就绪数。分母为零时按无样本解释。安全场景核对拒绝、异常码、故障降级或错误草稿拦截。所有场景均保留在整题分母内。
4. 四组策略只改变文本候选获取方式，均保留结构化匹配和已核定的业务键补全。自动路由可跳过文本检索。每路最多 8 个候选，RRF 常数为 60。比较时同时查看原始名次和最终引用。测试不含精排器或真实生成服务。
5. 每轮写入 `var/m08-eval/<分组>-<策略>/`。同名报告会被覆盖。查看 `report.md`、`summary.json`、`manifest.json`、`audit.csv`、`cases.jsonl` 和 `errors.md`。记录含本地环境、Git 状态、摘要、策略及逐例诊断。场景耗时包括测试驱动与多轮执行，不能当作在线接口性能。报告含模拟回答和内部定位信息，默认不进入版本库。
