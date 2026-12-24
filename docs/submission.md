# 提交防重与异常恢复

[项目首页](../README.md) · [快速回顾](review.md) · [架构](architecture.md) · [故障复现](testing.md)

**问题**　用户看到请求超时，又点了一次确认。此时财务系统里可能已经有一张申请。应用怎样避免再建一张？

## 先区分三类重复

| 重复发生在哪里 | 例子 | 控制手段 |
|---|---|---|
| 消息重投 | 网络重试把同一次预检发了两遍 | `runs.client_id` 唯一，同号同内容回放原结果，同号异内容返回 `MESSAGE_ID_CONFLICT` |
| 重复确认同一版草稿 | 两个请求同时点了 v1 | 稳定请求号、`actions.task` 唯一，事务中重新读取已有提交 |
| 不同草稿引用同一张发票 | 一张发票被用于任务 1 和任务 2 | `UNIQUE(org, kind, number)` 占用票据，区分待核实和已建单 |

同一个任务的请求号可以重复算出来。示例 `DEMO-ORG-A:E7:T1:v1:submit` 依次包含单位、员工、任务、草稿版本和操作。请求号让应用与财务端能谈论同一笔提交。另一份草稿会生成另一个请求号，因此仍然需要独立的票据唯一约束。

## 沿确认接口走一遍

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant A as 应用
    participant D as 应用库
    participant F as 模拟财务库
    U->>A: 确认任务 1 的 v1
    A->>D: 读当前版本和已有提交
    D-->>A: WAIT_CONFIRM
    A->>A: 重新核对票据和逐晚限额
    A->>D: 复查版本与快照，登记请求号并占票
    D-->>A: 短事务提交，SUBMITTING
    A->>F: 使用同一请求号提交
    alt 正常返回
        F-->>A: 回执 R1
        A->>D: 保存 R1 和 SUBMITTED
    else 建单后回执丢失
        F--xA: 已建单，响应丢失
        A->>D: 写入 RECONCILING
        U->>A: 按原请求号查单
        A->>F: 查询请求号并核对快照
        F-->>A: R1
        A->>D: 保存 R1 和 SUBMITTED
    else 请求未送达
        Note over A,F: 下游没有生成单据
        A->>D: 写入 RECONCILING
        U->>A: 按原请求号查单
        A->>F: 查询原请求号
        F-->>A: 暂未查到
        A->>D: 保持 RECONCILING 和票据占用
    end
```

对应实现为 [Lab.confirm、record 和 reconcile](../service/ledger.py)、[transaction 和 Finance](../service/storage.py) 以及 [唯一约束](../service/schema.sql)。

### 为什么要在复验前后各查一次版本

假设甲请求读到待确认的 v1，开始核对票据。复验期间，乙请求把水单从 400 + 400 改成 450 + 350，任务变成 v2。甲如果沿用第一次读取的结果，就可能提交一份用户已经修改的申请。

服务端把耗时复验放在写事务之外。再次进入短事务后，重新读取当前版本、状态和请求号，接着比较复验生成的内容与 `drafts.snap`。版本不符返回 `STALE_CARD`，内容对不上返回 `SNAPSHOT_CHANGED`。通过后再尝试占票。

### 为什么在调用财务前登记

两个请求可能同时通过第一次读取，甚至同时完成复验。SQLite 的 `BEGIN IMMEDIATE` 将登记阶段的写入串行化。只有成功写入占用记录的请求才继续调用模拟财务端。另一条同任务请求读到既有记录后直接返回。不同任务争用同一张票时，由票据唯一约束拦截。

财务调用在应用库事务提交之后发生。这样在等待下游时不会一直占着应用库写锁。作为代价，系统必须处理两个数据库之间的中断。

## 把进程停在两个时刻

从仓库根目录运行

```bash
python -B scripts/probe.py --rounds 3
```

[探针](../scripts/probe.py) 使用临时数据库和它自己启动的子进程。阅读输出时，先看 `on_reopen`，再看 `after_lookup`。

| 退出点 | 应用重启时 | 原号查单后 | 模拟财务单数 |
|---|---|---|---|
| 应用登记完成，尚未调用财务 | `SUBMITTING` | `RECONCILING` | 0 |
| 财务建单完成，应用尚未保存回执 | `SUBMITTING` | `SUBMITTED`，回执 `R1` | 1 |

两个退出点在应用库里留下了相同的状态。单靠本地字段无法判定财务端发生了什么，必须核对下游的结果。这也是需要保留原请求号的原因。

## 读表时留意

```sql
SELECT t.id, t.revision, t.phase, a.request_id, a.status, a.receipt,
       COALESCE(a.status, t.phase) AS current_state
FROM tasks AS t
LEFT JOIN actions AS a ON a.task = t.id
ORDER BY t.id;
```

这段只读 SQL 可在本地实验的 `application.sqlite` 里执行。`tasks.phase` 可能还显示 `WAIT_CONFIRM`，当前状态要优先看 `actions.status`。`finance.sqlite` 里的 `orders` 供模拟财务系统使用。页面上的单数观察窗口只供演示，应用按请求号查询实际回执。

## 还不能保证什么

- `SUBMITTED` 代表模拟财务端已建单，审批、付款和到账均未实现。
- 下游通过 `orders.req` 去重。接入其他系统前需要确认它是否支持稳定的业务请求号、按号查询与快照一致性检查。
- 当前由用户或测试脚本发起查单。持续查不到的请求会保留占用。自动调度、超时转人工、撤销和安全释放需要单独设计。
- 两个数据库没有共享事务。这些测试覆盖了选定的并发与故障场景，无法保证任意故障下都恰好成功一次。
