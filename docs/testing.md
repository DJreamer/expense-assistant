# 测试与故障复现

本文覆盖原有服务与实验。M07 的 PDF 解析、PostgreSQL 发布事务、权限和批量查询测试单独运行，见[制度知识库验证说明](../knowledge_ingestion/README.md#运行测试)。

[项目首页](../README.md) · [快速回顾](review.md) · [提交时序](submission.md) · [制度检索](knowledge.md)

## 一次跑完

从仓库根目录执行。以下命令中的 `python` 指安装了根目录 [requirements.txt](../requirements.txt) 依赖的 Python。在 Windows 中可以替换为 `.\.venv\Scripts\python.exe`，在 macOS 或 Linux 中可以替换为 `.venv/bin/python`。

```bash
python -B scripts/verify.py --http
```

[验证脚本](../scripts/verify.py) 会比较入库、问答、预检和评测使用的知识块，在单独进程运行主服务与各组实验测试，再运行三种 HTTP 场景和进程中断探针。省略 `--http` 可跳过最后两部分。测试不会调用付费模型，也不会改写网页正在使用的本地实验库。

| 只想验证某一项 | 在根目录运行 |
|---|---|
| 主服务接口、状态和并发 | `python -B -m unittest discover -s service -v` |
| 独立实验和离线评测 | `python -B labs/verify.py` |
| 从制度 PDF 重新提取表格（需 pdfplumber） | `python -B labs/examples/ingestion/demo.py --pdf --case row` |
| 工具调用分片合并 | `python -B labs/examples/loop/expense_loop.py --stream` |
| 版本切换与逐晚核算 | `python -B labs/examples/ingestion/demo.py --case trip` |
| 双击确认、修改材料和进程中断 | `python -B scripts/probe.py --rounds 3` |
| 定位检索错题 | `python -B labs/eval/evaluate.py --errors` |

## 可选的制度 PDF 解析

主服务用 pypdf 读取样例票据。独立入库实验默认读版面快照。若要从两份制度 PDF 重新提取表格，并运行相应的版面对照测试，请先在当前环境追加安装 pdfplumber。未安装时会跳过这一个测试。

```bash
python -m pip install pdfplumber==0.11.9
python -B labs/examples/ingestion/demo.py --pdf --case row
python -B -m unittest discover -s labs/examples/ingestion -v
```

## 重启后为什么出现不同结果

```bash
python -B service/http_demo.py --case normal
python -B service/http_demo.py --case lost
python -B service/http_demo.py --case before
```

[HTTP 演练脚本](../service/http_demo.py) 先在临时目录启动 Uvicorn，发起真实的本机 HTTP 请求。完成两次确认后停止原服务，用同一个目录启动新进程，再按原请求号查单。

| 场景 | 第一次确认 | 重启查单 | 回执 | 财务单数 |
|---|---|---|---|---|
| `normal` | `SUBMITTED` | `SUBMITTED` | `R1` | 1 |
| `lost` | `RECONCILING` | `SUBMITTED` | `R1` | 1 |
| `before` | `RECONCILING` | `RECONCILING` | 暂无 | 0 |

测试在三种情况下都断言只有一条提交记录。要确认应用究竟向下游发出了几次请求，看 [probe.py](../scripts/probe.py) 的 `count_submit`。仅凭财务单数看不出重复调用是否被下游去重。

## 手动验证清单

每行从网页上的「新建实验」开始，避免上一次的票据占用影响下一次。

| 操作 | 应观察到 | 对应的 [测试用例](../service/test_service.py) |
|---|---|---|
| 只问制度 | 没有生成任务 | `test_prompt_only` |
| 暂缺水单，随后补交方案 A | 任务编号不变，版本增加，进入待确认 | `test_missing_then_resume` |
| 方案 A 通过后插问制度 | 问答结束，原任务和草稿不变 | `test_qa_read_only` |
| 先选方案 A，再改成方案 B | 需要财务复核，旧确认请求会被拦截 | `test_changed` |
| 选择扫描图 | 识别结果有歧义，转人工核对 | `test_scan` |
| 选择票据查验超时 | `VERIFY_PENDING`，尚未提交 | `test_registry_timeout` |
| 正常场景为同一张票建两份草稿，先后确认 | 后一次提交被拦截 | `test_other_card` |

## 遇到异常时

| 现象 | 先查这里 |
|---|---|
| 导入模块失败 | `python -m pip --version` 所示环境是否与运行服务的 Python 一致 |
| 端口已被使用 | 用 `python -B service/server.py --port 8766 --open`。浏览器按端口分别保存实验编号 |
| `USE_DEMO_QUESTION` | 默认模式只接受 `GET /api/info` 返回的固定问句 |
| `LIVE_RAG_UNAVAILABLE` | 逐项检查 Node 依赖、模型目录、文件摘要和 [实时模式说明](knowledge.md) |
| `STALE_TASK` 或 `STALE_CARD` | 读取 `GET /api/state` 并核对最新任务和草稿版本 |
| `IN_USE` 或 `DUPLICATE` | 查看原任务是否待核实或已有回执。先查原单，再决定是否需要人工处理 |
| PDF 比对测试被跳过 | 确认当前 Python 已安装 `pdfplumber==0.11.9` |
| 冻结基线文件不一致 | 对照 [摘要清单](../labs/eval/data/frozen.json) 检查是否改动过原文件或换行符，保留原基线后另存新实验结果 |

网页默认在 `service/var/` 下保存各实验的数据库。HTTP 演练和探针另用临时目录。模型、依赖、数据库以及本地凭据均不应提交到仓库。
