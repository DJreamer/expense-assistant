# 差旅费控助手 · Expense Assistant

一张上海酒店的发票，合计 **800 元**。两晚各 400 元可以进入待确认，改成 450 元和 350 元就要转财务复核。两张明细的总额相同，区别在于制度要求逐晚核算。

跟着这笔报销，在本机试一次材料核验、中途查询制度和提交超时后找回原单。

**Python · FastAPI · SQLite · PGlite / pgvector · BGE**

[快速回顾](docs/review.md) · [架构与工具调用](docs/architecture.md) · [提交防重](docs/submission.md) · [制度检索](docs/knowledge.md) · [测试与复现](docs/testing.md)

**企业场景设计**　[项目需求说明书 v0.2](docs/requirements.md)　[可编辑 Word 版](docs/requirements-v0.2.docx)　[整体模块架构](docs/module-architecture.md)

本页的上海案例使用本地演示规则。需求稿中的杭州案例用于说明企业微信办单、提交前预审和 OA 审批的目标流程。

**M07 制度知识库**　[启动管理后台](knowledge_ingestion/README.md) · [模块需求](docs/m07-requirements.md) · [技术架构](docs/m07-architecture.md)

用独立的 PostgreSQL 环境导入 PDF，核对同为 550 元的两个表格单元格，发布模拟补充通知，再查杭州跨月两晚适用的 550 元和 600 元标准。原有上海案例仍可单独运行。

**M08 制度检索与问答**　[启动联合应用](policy_retrieval/README.md) · [需求](docs/m08-requirements.md) · [架构](docs/m08-architecture.md) · [五类费用必要制度依据清单](docs/m08-evidence-checklist.md) · [回归评测](policy_retrieval/evaluation/protocol.md)

在 M07 发布制度后，试问“杭州酒店一晚多少钱，退房还要水单吗”，再问“如果是 M4 呢”。调试页展示分项回答和原文出处。预审接口逐笔检查依据是否齐全，费用试算与合规结论留给 M09。当前使用模拟身份，企业微信与 OA 尚未接入此模块。

![待确认的 800 元住宿报销，旁边显示执行记录，下方显示制度原文和来源](service/proof/preview.png)

## 先跑一次

在终端中获取项目并进入仓库根目录。

```bash
git clone https://github.com/DJreamer/expense-assistant.git
cd expense-assistant
```

### 只看流程

使用 Python 3.11 至 3.13，在仓库根目录执行。这个独立实验只依赖标准库。

```bash
python -B labs/walkthrough.py --case lost
```

观察提交后先进入 `RECONCILING`，再按原请求号查到回执。把 `lost` 换成 `before`，两次都发生超时，查单结果却不同。

### 打开网页

```bash
python -m venv .venv
```

在 Windows PowerShell 中执行

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B service/server.py --open
```

在 macOS 或 Linux 中执行

```bash
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B service/server.py --open
```

浏览器访问 [127.0.0.1:8765](http://127.0.0.1:8765/)。安装依赖后，默认演示无需模型密钥、Node.js 或外部数据库。按 Ctrl+C 关闭服务。

1. 保留「已建单，回执丢失」和「方案 A」，点击「上传样例并预检」。此时只有草稿，财务单数为 0。
2. 在「插问制度」里查询上海住宿限额。点开原文，核对 V2 第 2 页表 1 的上海行、普通员工列。原草稿仍然等待确认。
3. 点击「确认提交」。此时应用显示待核实，观察窗口显示财务端已有 1 张单。
4. 再点一次确认，然后「按原请求号查单」。确认回执为 `R1`，模拟财务单数仍为 1。
5. 选择「请求未送达」，点击「新建实验」，再走一遍。此时应用会保留待核实状态。

## 按问题找源码

| 想弄清什么 | 先看 | 运行或验证 |
|---|---|---|
| 水单缺失、超标、材料有歧义时如何处理 | [票据核验](service/checks.py) | 网页切换水单方案或扫描图 |
| 一次问答结束后，为什么原任务还在 | [Runtime](service/runtime.py) · [状态表](service/schema.sql) | [状态对照表](docs/architecture.md) |
| 同一张发票生成两份草稿会怎样 | [确认逻辑](service/ledger.py) · [模拟财务库](service/storage.py) | `python -B scripts/probe.py --rounds 3` |
| 制度换版如何影响报销 | [制度入库](labs/examples/ingestion/README.md) | `python -B labs/examples/ingestion/demo.py --case trip` |
| 为什么找到了条款还会答错 | [检索与引用](docs/knowledge.md) | `python -B labs/eval/evaluate.py --case Q11` |
| 模型怎样发出多个工具调用 | [独立 Function Calling 示例](labs/examples/loop/README.md) | `python -B labs/examples/loop/expense_loop.py --stream` |

## 仓库结构

| 目录 | 用途 |
|---|---|
| [service/](service/README.md) | 网页、HTTP 接口、工具执行、制度查询、草稿与提交逻辑 |
| [labs/](labs/README.md) | 分开运行的工具协议、状态机、入库、并发和检索评测实验 |
| [scripts/](scripts/) | 跨模块验证、异常注入、召回分析 |
| [docs/](docs/review.md) | 按业务场景组织的回顾笔记、流程图与排查步骤 |

## 复现与边界

在安装过依赖的环境中运行 `python -B scripts/verify.py --http`，可验证知识块一致性、各组测试、服务重启和并发场景。[测试说明](docs/testing.md)提供分项命令和可选的 PDF 版面解析依赖。

- 主服务由显式意图和固定规则选择工具，执行调用编号检查、结果回填及预算控制。可选在线模型适配器位于独立实验中。
- 默认制度问答回放预先计算的候选和精排分数，运行时执行融合、排序、摘录和引用核对。[本地实时检索](docs/knowledge.md)可以运行两路 SQL 和 BGE 模型。两种模式均使用规则摘录回答。
- 员工、行程、票据、公司制度和财务系统均为虚构样例。程序只接收内置实验材料。`X-Lab` 用来隔离本地实验，未实现企业登录、真实付款或审批。请勿上传真实票据或将该服务直接暴露到公网。
