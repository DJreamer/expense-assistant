# 架构与工具调用

[项目首页](../README.md) · [快速回顾](review.md) · [提交防重](submission.md) · [制度检索](knowledge.md)

## 看一笔申请如何穿过系统

网页明确选择 `prepare` 或 `query`。后端把两个意图交给同一个 Runtime。确认和查单各有独立入口，工具循环里没有财务提交工具。

```mermaid
flowchart TD
    UI["网页或 HTTP 客户端"] --> API["FastAPI • server.py"]
    API -->|上传样例| Files["文件校验与保存"]
    API -->|prepare 或 query| R["Runtime.execute"]
    R --> P["plan 选择下一步"]
    P --> G["校验调用 ID、预算、工具名、参数和阶段"]
    G -->|报销| C["核对发票、水单和逐晚限额"]
    G -->|制度| Q["检索、摘录、引用检查"]
    C --> O["按 tool_call_id 回填"]
    Q --> O
    O -->|继续| P
    O -->|本轮结束| DB[("应用库")]
    Files --> DB
    API -->|用户确认| A["Lab.confirm"]
    API -->|按原号查单| L["Lab.reconcile"]
    A --> DB
    L --> DB
    A --> F[("模拟财务库")]
    L --> F
```

图中的两份数据库各自提交事务。预检和制度问答不会向财务库创建订单。[提交时序图](submission.md)展示什么时候先写应用库、什么时候查下游。

## 为什么要分两种状态

一笔业务可以经历多次运行。设用户先交发票，补齐水单后又问限额。追踪同一个 `task_id` 时，能看到下面的变化。

| 用户操作 | 这次运行的结果 | 业务任务 | 版本 | 财务建单 |
|---|---|---|---|---|
| 新实验里只问制度 | `COMPLETED` | 无任务 | 无 | 0 |
| 上传发票，缺水单 | `PAUSED` | `NEED_DETAILS` | v1 | 0 |
| 补上方案 A | `WAITING_CONFIRMATION` | `WAIT_CONFIRM` | v2 | 0 |
| 中途问「一晚能报多少」 | `COMPLETED` | `WAIT_CONFIRM` | v2 | 0 |
| 点击确认，遇到回执丢失 | 走独立确认接口 | `RECONCILING` | v2 | 1 |
| 按原请求号查单 | 走独立查单接口 | `SUBMITTED` | v2 | 1 |

在第一轮就交齐材料时，可确认的版本直接为 v1。每次成功保存新的预检结果都会推进任务版本，有可确认的草稿才向 `drafts` 写快照。问答只记本轮响应和事件，不推进任务版本。

从 [runtime.py](../service/runtime.py) 读 `Runtime.execute` 的最后一段，再看 [ledger.py](../service/ledger.py) 的 `snapshot`。前者把运行结果写到 `runs`，后者把提交前的 `tasks.phase` 和提交后的 `actions.status` 合成当前业务状态。记录一旦进入提交阶段，就优先展示后者。

重启后可读取已经提交的业务进度。单轮执行中的 `messages` 和 `seen` 留在进程内存中，当前实现不会从半次模型响应或某条未完成的工具调用继续执行。

## 固定策略与 Function Calling

先看主服务，再看独立实验，避免把两个入口的能力混在一起。

| 行为 | [主服务](../service/runtime.py) | [独立工具循环](../labs/examples/loop/expense_loop.py) |
|---|---|---|
| 下一步由谁决定 | `plan` 读取显式意图和上一次工具结果 | 默认离线响应，也可显式启用在线模型 |
| 每次决策 | 至多一个工具 | 支持一条回复包含多个工具，按顺序执行 |
| 工具参数 | 只接受 `{}`，提问和材料来自服务端已校验的请求 | 解析 JSON，核对白名单、字段和数据范围 |
| 终止条件 | 预检中断、等待确认、完成问答或触及预算 | 完整回答、异常结束、轮次或调用预算、时间检查 |
| 持久化 | 本轮响应、事件、任务和草稿写数据库 | 便于观察协议的独立进程 |

在主服务中，`prepare` 路径最多使用三次工具调用。`check_expense` 通过后才允许 `prepare_draft`，准备好草稿才允许 `request_confirmation`。最后一个工具仅请求展示确认卡。`query` 路径只允许 `search_policy`。默认最多四轮决策、三次调用。重复调用编号会被拒绝，新的编号仍要经过预算和阶段校验。

### 观察一次回填

以下是从一次预检中摘取的协议字段，省略了其他结果内容。

```json
[
  {
    "role": "assistant",
    "tool_calls": [
      {"id": "c1", "type": "function", "function": {"name": "check_expense", "arguments": "{}"}}
    ]
  },
  {"role": "tool", "tool_call_id": "c1", "content": "{\"state\":\"CHECKED\"}"}
]
```

`c1` 把结果和请求配对。在独立实验中，同一轮可请求两个工具，流式响应先按 `index` 合并参数，完整调用再按 ID 回填。可在仓库根目录运行以下命令并打开 [turns.json](../labs/examples/loop/turns.json) 对照。

```bash
python -B labs/examples/loop/expense_loop.py --stream --verbose
```

## 预检会在哪里暂停

| 情况 | 状态 | 为什么 |
|---|---|---|
| 缺酒店水单 | `NEED_DETAILS` | 缺少逐晚房费 |
| 扫描识别不可靠或票面不一致 | `NEED_REVIEW` | 当前证据不足以继续 |
| 模拟验真超时 | `VERIFY_PENDING` | 查验还没有明确结论 |
| 任一晚超标 | `FINANCE_REVIEW` | 样例制度要求整笔复核 |
| 核验通过并生成草稿 | `WAIT_CONFIRM` | 等待确认时尚未调用财务提交 |

[checks.py](../service/checks.py) 用整数分比较金额，同时检查行程、酒店、币种、日期连续性、合计和适用限额。`FINANCE_REVIEW` 只是原型中的状态标记，当前没有财务人员审批页面。

## 从代码定位问题

- 用户上传的材料没有生效，先查 [Lab.upload 与 fetch](../service/ledger.py)。服务端校验样例摘要、归属和材料用途。新文件上传后还需要发起预检。
- 消息重投后看到旧数据，先查 [Runtime.execute](../service/runtime.py) 的 `replay`。复用的是原响应，最新状态应读 `GET /api/state`。
- 界面刷新后找不到原任务，查 [网页](../service/web/index.html) 保存的实验编号和端口。每个 `X-Lab` 使用独立的本地目录。
- 想看通用工具注册与参数解析，读 [harness.py](../labs/examples/tools/harness.py)。该实验独立运行，主服务直接在 Runtime 内执行检查。
