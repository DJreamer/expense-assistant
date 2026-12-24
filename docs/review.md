# 快速回顾 · 一笔 800 元的报销

[项目首页](../README.md) · [架构](architecture.md) · [提交](submission.md) · [制度](knowledge.md) · [测试](testing.md)

## 只剩五分钟时

先关掉编辑器里的其他文件，运行这条命令。它会启动本地服务，提交一笔申请，重启服务，再用原请求号查单。命令需要先安装[项目依赖](../README.md)。

```bash
python -B service/http_demo.py --case lost
```

在输出中找到 `WAITING_CONFIRMATION`、`RECONCILING`、`SUBMITTED`。能说清每一步是谁推动的，就能重新串起整个项目。

| 时间 | 看什么 | 记住什么 |
|---|---|---|
| 第 1 分钟 | [预检](../service/checks.py) 中的 `precheck` | 发票只有合计，酒店水单记录逐晚房费 |
| 第 2 分钟 | [运行循环](../service/runtime.py) 中的 `execute` | 本轮可以结束，业务仍然可以等用户 |
| 第 3 分钟 | [确认入口](../service/ledger.py) 中的 `confirm` | 重新检查材料、任务版本和草稿快照，再占用票据 |
| 第 4 分钟 | [模拟财务系统](../service/storage.py) 中的 `submit` 和 `lookup` | 超时有两种结果，用原请求号核实 |
| 第 5 分钟 | [制度检索](../service/policy.py) 中的 `search` | 查询输出带出处的解释，预检读取独立的结构化限额 |

## 从头讲一次

员工 E7 于 7 月 1 日入住上海的酒店，7 月 3 日退房。行程号是 `T17`。提交住宿发票时，如果没有酒店明细单，系统看不到每天的房费，任务停在 `NEED_DETAILS`。酒店明细单也叫水单，样例要求列出入住日期、退房日期和逐晚房费。可以直接翻看[同一份三页练习票据](../service/samples/training.pdf)。

补交材料时，客户端带回原任务编号与当前版本。方案 A 两晚各 400 元，符合当晚适用的限额，系统生成可确认的草稿。方案 B 为 450 元和 350 元，第一晚超了 50 元，第二晚的节余不能抵扣，整笔转复核。两者的发票总额都是 800 元。

用户可以先问「上海普通员工住酒店，一晚能报多少钱？」本轮读取制度，展示条款和表格位置，原任务保持待确认。只有点击确认并通过服务端复核后，提交记录才会写入数据库。财务端如果建单后丢了回执，页面提示等待查单，重新获取原回执即可恢复。

## 最容易混淆的六个编号

| 标识 | 示例 | 解决的问题 |
|---|---|---|
| `X-Lab` | 创建实验时生成 | 这次访问属于哪一套本地数据库 |
| `client_id` | `m1` | 同一条消息重投时，是否已有结果 |
| `tool_call_id` | `c2` | 这条工具结果属于本轮哪次调用 |
| `task_id` | `1` | 继续办理哪一笔申请，与出差行程 `T17` 分开 |
| `revision` / `version` | `1` | 修改材料时带当前任务版本，点击确认时带卡片版本 |
| `request_id` | `DEMO-ORG-A:E7:T1:v1:submit` | 对应哪次业务提交，重启后用它查原单 |

`R1` 是模拟财务系统返回的回执。提交前应用已经有请求号，回执要等财务建单并返回或查到后才有。

## 先猜再看

<details>
<summary>只查询报销制度，会创建草稿吗？</summary>

不会。没有关联任务时，返回 `task = null`。本轮运行可以成功结束，数据库只有运行记录和相关事件。验证入口是 [test_prompt_only](../service/test_service.py)。
</details>

<details>
<summary>预检通过后插问制度，为什么界面同时显示「已完成」和「等待本人确认」？</summary>

已完成描述刚结束的问答，等待确认描述原申请。读取 [Runtime.execute](../service/runtime.py) 中的 `if not query` 分支，观察哪些业务写入被跳过。
</details>

<details>
<summary>同一笔申请换了水单，金额还是 800 元，能沿用旧确认吗？</summary>

不能。相同总额可能对应不同的逐晚费用。确认前后都查版本，并比较复验得到的内容和草稿快照。旧按钮返回 `STALE_CARD`。运行 `python -B scripts/probe.py --rounds 1` 可以观察确认途中换水单的情况。
</details>

<details>
<summary>财务接口超时，查单还没查到，为什么不马上重发？</summary>

目前只能确定没有拿到回执。临时查不到原单也可能与下游延迟有关。原型保留 `RECONCILING` 和票据占用。生产化还需限定查单时间、人工核对、撤销或释放策略。
</details>

<details>
<summary>模型能越过确认接口吗？</summary>

主服务的工具集合不包含财务提交。`request_confirmation` 只让界面展示卡片。实际提交走单独的 HTTP 接口。演示环境只隔离实验空间，正式系统还要做身份校验与业务授权。
</details>

<details>
<summary>哪些代码真的用到了模型？</summary>

主服务的实时检索可调用向量模型和精排模型。工具选择采用固定策略，回答采用规则摘录。独立的 [Function Calling 实验](../labs/examples/loop/README.md) 另有可选在线调用模式。主服务开启 `--live` 只改变检索路径。
</details>

## 下次改动之前

1. 先运行 [验证脚本](../scripts/verify.py)，把当前能复现的情况记下来。
2. 动工具与模型接口时，保留「查询不能改草稿」「工具不能直接提交」两条约束。
3. 动提交逻辑时，同时跑 `normal`、`lost`、`before` 和 [并发探针](../scripts/probe.py)。
4. 动检索时，先看 [Q11 和 Q32 的失败原因](knowledge.md)，分别检查候选是否齐全和摘录是否答对问题。
