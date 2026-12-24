# 用一笔 800 元住宿费看懂 Function Calling

这个实验只做两件事，核对住宿限额和查询原单。所有员工、单据及规则均为虚构样例。默认使用脚本模拟模型返回的消息。Python 会实际运行工具、校验参数、累计历史、判断能否继续。你可以改一晚的费用，观察校验结果怎样影响下一轮回答。

## 先跑一遍

在这个目录打开 PowerShell。使用 Python 3.10 或更新版本，只依赖标准库。

```powershell
python expense_loop.py
python expense_loop.py --step --verbose
```

第一条命令打印精简的调用记录。第二条在每轮模型请求之前暂停，按回车继续。想直接读请求体，打开 [三轮请求与回复](turns.json)。文件由默认离线样例生成，只包含教学用的协议字段。

| 要观察的情况 | 运行命令 | 预期结果 |
|---|---|---|
| 两晚各 400 元 | `python expense_loop.py` | 通过住宿限额预检 |
| 450 元加 350 元 | `python expense_loop.py --case over` | 第一晚超标 |
| 只有发票总额 | `python expense_loop.py --case missing` | 请用户补充酒店水单 |
| 提交超时后查到原单 | `python expense_loop.py --case timeout` | 原请求 K17 对应 R52，待审批 |
| 原单状态仍然未知 | `python expense_loop.py --case unknown` | 提示待核实，不再次提交 |
| 参数分多段交错到达 | `python expense_loop.py --stream` | 合并后与普通模式得到相同消息 |
| 工具预算为 1 | `python expense_loop.py --max-calls 1` | 首轮申请两次，整批停止 |
| 模型预算为 2 | `python expense_loop.py --max-rounds 2` | 已有校验结果，还没生成自然语言答复 |

最后两条命令故意触发异常退出，进程返回码为 1。

## 对照代码，跟一次请求

打开 [expense_loop.py](expense_loop.py)，先读 `run_agent`。暂时把 `complete(payload, deadline)` 当作一次模型调用。

### 第一轮，模型拿到什么

用户说「上海出差两晚，附件 invoice_001 合计 800 元。帮我核对住宿标准，先别提交。」

请求体里的 `messages` 有两条，分别是 `system` 和 `user`。`tools` 和 `messages` 是同级字段，三个工具声明不会算成三条聊天消息。点进 `declare` 可以看到，工具名称来自函数名，用途来自文档字符串，参数名来自 `inspect.signature`。本例只处理必填的字符串参数。

下面是 `get_trip_record` 的完整工具声明。模型能看到城市参数和说明，后端保留实际 Python 函数。

```json
{
  "type": "function",
  "function": {
    "name": "get_trip_record",
    "description": "按城市查询本人唯一匹配的出差记录，返回 trip_id 和晚数。",
    "strict": true,
    "parameters": {
      "type": "object",
      "properties": {"city": {"type": "string"}},
      "required": ["city"],
      "additionalProperties": false
    }
  }
}
```

### 第二轮，为什么消息从 2 条变成了 5 条

在 `turns.json` 的第一个 `response` 中，找到 `choices[0].message.tool_calls`。一条 assistant 消息里同时有两次请求。主循环先把整条 assistant 消息加入历史，再分别填回两条 tool 消息。

| 消息序号 | role | 具体内容 |
|---|---|---|
| 1 | system | 只允许读取和校验，不允许提交 |
| 2 | user | 询问上海两晚的住宿标准 |
| 3 | assistant | 同时请求查行程和读票据 |
| 4 | tool | 对应 call_trip，返回 TRIP_001 |
| 5 | tool | 对应 call_invoice，返回 INV_001 |
| 6 | assistant | 使用两个返回的编号请求核对标准 |
| 7 | tool | 对应 call_check，返回 PASS |
| 8 | assistant | 给出最终答复 |

三次发送分别携带前 2、5、7 条消息。第 8 条是最后一次收到的回答。第一轮里的两个工具可以独立查，代码为便于单步观察按顺序执行。第二轮要等前两项拿到真实编号。

工具参数 `function.arguments` 在这个协议中是 JSON 字符串。后端调用 `json.loads` 得到 Python 字典，再通过白名单、字段和数据范围检查。工具结果用 `json.dumps` 转回字符串，放进工具消息的 `content`。本例把 800 元保存为 80000 分。

### 第三轮，如何结束

`finish_reason="tool_calls"` 表示这轮模型输出结束，程序还有工具要处理。`finish_reason="stop"` 且有正文、没有待处理调用时，程序把正文返回。拒答、截断、调用编号冲突和预算耗尽会明确停止。工具名未知或参数不合法时，程序把带错误码的工具结果交还模型，允许在预算内纠正。

对比 `--case missing` 和 `--case normal`。两次对话都正常结束，但一次需要补材料，一次通过预检。业务状态来自校验结果，不能把模型生成结束当成审批结论。

## 看懂两个 ID 和一个索引

| 字段 | 用途 | 生命周期 |
|---|---|---|
| `index` | 在同一轮流式回复中把参数碎片归到对应工具 | 当前回复 |
| `tool_call_id` | 将一条工具结果与 assistant 提出的具体调用配对 | 聊天消息历史 |
| `request_id` | 示例中的 K17，查询原来那笔业务提交 | 业务系统 |

打开 [chat_io.py](chat_io.py)。`simulate_chunks` 将两个请求的参数交错切开，`merge` 先按 `index` 分组，再拼接字符串。合并后才进入同一个 `run_agent`。本例演示上游流式接收，没有实现网页逐字展示。超时样例从查单开始，模拟已有提交记录，未实现真实写入、幂等存储或自动重试。

## 两个小实验

1. 在副本中把 `over` 的 `[45000, 35000]` 交换为 `[35000, 45000]`。保持发票总额不变，先预测 `over_nights`，再运行 `python expense_loop.py --case over`。应得到 `[2]`。
2. 在 `run_agent` 的 `messages.append(assistant)` 和 `messages.append({"role": "tool", ...})` 处打断点。单步观察一条含两次请求的消息如何产生两条结果。如果按工具名关联，同一轮查两张发票就会出现歧义。

运行 `python -B -m unittest -v` 可重复验证历史、越界编号、截断、预算、分片、查单和模拟 HTTP 响应。测试不读取真实密钥发请求。

## 可选的在线模式

只在你希望调用付费模型时使用。先在本机环境中提供 `OPENAI_API_KEY`，并将 `OPENAI_MODEL` 设为账户中支持 Chat Completions 和函数调用的模型 ID。仅有密钥不会触发联网，必须显式给出 `--live`。在线模式会向 OpenAI 发送本实验的演示问题、工具声明和工具结果，可能产生费用。请保持样例数据为虚构内容。

```powershell
python expense_loop.py --live --model $env:OPENAI_MODEL
python expense_loop.py --live --model $env:OPENAI_MODEL --stream
```

真实模型可以选择不同的调用顺序与轮数。这里只替换模型，后端仍然读取教学样例，未连接公司、票据平台或财务系统。示例只展示 Chat Completions 的单候选文本及函数工具子集。轮次、次数、时间检查都在应用端，耗时检查在调用边界进行，不能强制终止任意阻塞的 Python 代码。

更多细节见 OpenAI 的 [函数调用指南](https://developers.openai.com/api/docs/guides/function-calling?api-mode=chat)、[Chat Completions 请求格式](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/) 和 [API 快速入门](https://developers.openai.com/api/docs/quickstart)。
