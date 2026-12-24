# 工具调用控制与报销确认

用同一张 800 元住宿发票观察两条路径。模型可以申请预检、创建草稿、展示确认卡。只有本人在界面上确认当前版本，应用后端才会发起正式提交。

本目录是独立的离线练习，使用 Python 3.10 及以上版本的标准库。无需 API 密钥。每次运行使用临时数据库并在退出后清理。模型选择、身份、制度、票据、网络故障和财务系统均为模拟。Python 实际执行工具、校验、事务、并发测试与查单。

## 建议先跑两次

```powershell
python demo.py --case lost
python demo.py --case before
```

也可以打开 [两次实际执行记录](trace.txt)。在「用户点击确认」这一行，应用端观察到的状态都是 RECONCILING。看下一行的财务端单据数，再看末尾查单后的状态。模拟故障开关只供教学程序使用，模型不接触这些开关。

| 情况 | 财务端实际结果 | 应用能确认什么 |
|---|---|---|
| lost，回执在返回途中丢失 | 已创建 1 张单据 | 按原请求号查到 R1，记录 SUBMITTED |
| before，请求没有到达财务端 | 没有创建单据 | 查单暂无记录，继续 RECONCILING |

第二个案例里的观察者知道请求没有到达，应用只能看到超时与暂无结果。真实系统可能有延迟，只有下游协议给出明确结论，才能决定重试或人工处理。

## 一次工具请求怎样执行

1. [harness.py](harness.py) 的 `@tool` 在模块加载时登记函数、参数、用途、副作用、重试次数和终止标记。`schemas()` 生成五个工具的声明。函数第一个参数 `ctx` 由后端注入，省略在模型声明之外。
2. `Harness.invoke` 接收模型一整批调用。先验证调用编号、白名单、批次组合，再解析每个工具的参数。这个教学接口只接受必填字符串和无参对象。仅独立的只读请求可以在同批出现，样例按序执行。
3. [business.py](business.py) 的 `Workflow.guard` 比较当前状态、用户权限、任务意图和本次请求范围。即使已有通过预检的任务，用户临时查询制度时传入的 `scope="query"` 也禁止生成草稿。身份、请求范围和发起模型调用时的修订号由后端提供。
4. `Harness.execute` 按策略执行。示例仅允许制度查询在暂时超时时重试一次，每次尝试都扣预算。数据库中的状态迁移在同一个短事务中复核及更新。`audit` 用内存记录调用编号、工具名和结果码。
5. 看到 `RETURN_TO_MODEL` 时，上层 Runtime 先保留带 tool_calls 的 assistant 消息，再追加结果并继续推理。单次参数错误和缺少预检可以回填错误供模型修正。遇到 `STOP` 就退出，遇到 `WAITING_CONFIRMATION` 就把卡片返回给用户，结束这次 Run。

## 接入前一课的主循环

下面的代码假定一个助手回复中的流式片段已合并，并且服务端已经选定用户本次请求的范围。推荐在每个 Run 开始时建立一个 Harness。示例中的消息是字典。

```python
# 模型调用前保留任务版本
revision = flow.get()["revision"]
assistant = await complete(messages=messages, tools=schemas())
calls = assistant.get("tool_calls") or []
if not calls:
    return assistant["content"]

# 模型返回后仍然用此前保存的 revision 检查是否过期
decision = await harness.invoke(calls, revision=revision, scope=scope)
if decision["next"] == "RETURN_TO_MODEL":
    messages.append(assistant)
    messages.extend(decision["messages"])
else:
    return decision
```

上层继续负责模型轮数、总 Token 和任务截止时间。本实验只展示对工具尝试次数及异步查询超时的局部控制。模拟程序为便于复现而使用固定请求序列。

## 两类编号各自负责什么

一次模型推理中，`c2` 表示这次创建草稿的工具调用。结果用 `tool_call_id=c2` 返回。用户下一次进来可能已经换了会话和调用编号。

正式提交时，后端依据用户、任务、草稿、版本、动作构造 `E7:T17:D17:v1:submit`。同一份草稿重复点击会得到同一个业务请求号。修改项目后必须重新校验、生成新版本、重新确认。下游对于相同请求号但内容不同的提交会拒绝。

在 [submission.py](submission.py) 中按顺序看 `confirm`、`Finance.submit`、`record` 和 `reconcile`。

- 应用事务里复核归属、权限、草稿版本和内容快照，登记唯一请求号并改为 SUBMITTING。
- 应用事务提交后，才向另一份数据库代表的财务端发起操作。财务端对请求号设置唯一约束。
- 正常收到回执时记录 SUBMITTED。超时则保存 RECONCILING。若财务端已建单而应用尚未记录回执，重建对象后可以按原请求号查单。
- 界面重复点击只查询已有本地动作。查单暂无结果时不会偷偷重发。示例没有后台定时查单、人工处置队列或跨服务原子事务。

## 更多命令

| 在 python demo.py 后追加 | 可观察的现象 |
|---|---|
| `--case normal` | 预检、草稿、确认卡、本人确认依次完成 |
| `--case invented` | 模型自行生成 submit_expense，注册表拒绝 |
| `--case bad_args` | 试图传入自报金额，返回 INVALID_ARGUMENTS |
| `--case skip` | 跳过预检时收到 PRECHECK_REQUIRED |
| `--case mixed` | 同批预检和建草稿，全部拒绝 |
| `--case readonly` | 查询期间尝试建草稿，范围校验拒绝 |
| `--case retry` | 只读服务第一次超时，第二次成功 |
| `--case over` | 450 元加 350 元，进入待复核状态 |
| `--case stale` | 修改项目后点击旧版确认，被拒绝 |
| `--case revoke` | 确认前权限被撤销，被拒绝 |
| `--case repeat` | 再次点击后返回原回执，单据数仍为 1 |
| `--all` | 运行全部 13 个案例 |

运行 `python -B -m unittest -v` 验证 [自动化测试](test_harness.py)。并发测试使用两个线程和两条独立的应用数据库连接，既检查财务接口收到的请求数，也检查最终单据数。故障测试覆盖回执丢失、请求未到达、财务建单后本地保存中断及迟到的超时通知。

这个模型没有真实登录认证、生产审批、远程服务或持久审计。一个数据库只承载一笔教学任务，财务端支持按请求号查单和去重是显式假设。真实项目应先核实下游接口是否提供这些能力。
