# M08 制度检索与问答

[项目首页](../README.md) · [业务需求](../docs/m08-requirements.md) · [技术架构](../docs/m08-architecture.md) · [必要制度依据清单](../docs/m08-evidence-checklist.md) · [评测方法](evaluation/protocol.md)

**在杭州住一晚能报多少，退房时还需要拿水单吗？** 先按城市、职级和费用日期匹配标准，再查凭证条款。即使还不知道出差城市，已经核实的水单要求也可以先答。预审用同一批已发布制度，另外逐项检查审批、票据和例外依据。

M08 与 M07 共用 PostgreSQL、pgvector 和本地 BGE 编码模型。M08 没有独立数据库，不向 M07 写入知识。原型 `service/`、`labs/` 及 M07 独立启动方式仍可使用。M03 会话保存、M04 调度、M09 试算与合规判断、企业微信、HR 和 OA 暂用调用契约或模拟输入。

## 1 启动本地联合应用

在仓库根目录执行。需要 Python 3.12 或 3.13、Docker Compose v2。首次下载模型和安装依赖需要联网。已有 M07 虚拟环境和模型时可复用。

```powershell
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r knowledge_ingestion/dev-requirements.txt
& $py -m knowledge_ingestion.setup --download
& $py -m knowledge_ingestion.samples
if (!(Test-Path -LiteralPath '.env.enterprise')) {
    & $py -c "import secrets; print('M07_DB_PASSWORD='+secrets.token_hex(24))" | Set-Content -Encoding ascii .env.enterprise
}
$env:M08_DEBUG = '1'
$dc = @('compose','--env-file','.env.enterprise','-f','compose.enterprise.yaml')
docker @dc build api
docker @dc up -d --no-build
docker @dc ps -a
```

联合应用使用独立项目 `expense-enterprise` 和独立数据卷，默认监听本机 8768 端口。其他 Compose 项目中的已发布数据不会自动出现。保留首次生成的数据库密码。在新终端重新定义 `$dc` 和调试开关。使用 `docker @dc stop` 停止服务。

等 `init` 正常退出且 `api` 健康后，在本机私密终端读取模拟财务管理员的登录口令。不要把口令放入仓库、截图或日志。

```powershell
$users = (docker @dc exec -T api cat /data/access.json | ConvertFrom-Json).users
$token = ($users | Where-Object role -eq 'admin').token
$token
```

1. 用该口令[登录财务后台](http://127.0.0.1:8768/login)，按 [M07 收录与审核步骤](../knowledge_ingestion/README.md#走一遍财务审核)完成发布。没有已发布制度时会提示无依据。
2. 先用 `var/demo/` 的模拟主制度和通知体验跨月调标。页面选择 2026 年 6 月 26 日，问“杭州住宿标准”和“7 月 1 日呢”。仅在模拟调标通知已发布时才有 7 月的新金额。演示主制度缺少完整通用条款，预审会报告依据不足。
3. 打开[制度问答](http://127.0.0.1:8768/policy)。试问“住宿上限是多少，退房要拿水单吗”，然后只回复“杭州”。展开引用可核对页码和原文坐标。切换测试身份或时钟会清除页面对话。

调试页面与两个 POST 接口默认关闭，开启后仅 M07 管理员可用。关闭时将 `M08_DEBUG` 设为 `0` 并重新执行 `docker @dc up -d --no-build`。只需查看服务状态可用 [健康检查](http://127.0.0.1:8768/health)。生成配置状态不代表已经验证上游服务连通性。

## 2 在独立环境核对 24 页原件

完整用例使用[公开模拟制度](https://static.cninfo.com.cn/finalpage/2025-08-22/1224534498.PDF)。请与微型演示制度分开发布，避免同时匹配两套标准。登记为主制度 `FIN`，执行起点为 2025 年 8 月 21 日，保留原始文件。原件摘要和核定映射见 [requirements.json](resources/requirements.json)。

- 核对第 45 条第 2 项的共用票据要求。保留其适用范围并补充 `GENERAL`，确保各类费用都能查到。
- 逐页核查第 46 条。流程图只有标题时不能将其当作完整流程。复核城际交通表下的超标说明、乘机条件、跨页订票流程、住宿水单及城市续表。
- 第 49 条第 2 项审批权限表含跨页内容，默认筛选可能漏掉。按[清单](../docs/m08-evidence-checklist.md)逐块核对表头、续表和共用标签。未核实的内容不要强行收录。未收齐时 M08 应返回缺口。

测试专用发布程序只在隔离测试库内设置模拟审核结果。正式发布始终由 M07 管理。清单中的 106 个编号包含必查、条件、边界和参考，按明细判定适用性。Q01～Q12 为项目处理决定，不能充当制度证据。正文映射绑定原件摘要、条款键及去空白文本摘要。金额从发布标准读取，单纯调价可继续匹配。新原件、条款替换或适用条件变化后，需复核关联、更新映射及版本，并重跑评测。尚未适配的新条文可能返回无依据或不完整。

## 3 接入与调试

模块内直接复用 [PolicyService](service.py) 和 [Pydantic 契约](schemas.py)。服务启动时注入 M07 的 `Reader(db)`。每次请求从可信上游取得调用方、员工、范围和带时区时间。禁止用员工提交的 JSON 构造可信身份。

| 调用方 | 异步方法 | 交付内容 |
|---|---|---|
| M04 | `ask_policy(PolicyQuestionRequest)` | 分项目标、答案、引用、待补字段和建议会话更新。M03 保存上下文，M04 负责交付。 |
| M09 | `get_policy_basis(PolicyBasisRequest)` | 每批 1～100 条，按原序返回标准、缺口、依据摘要和共享证据池。M09 拆分住宿夜、校验票据与计算金额。 |

`ESTIMATE` 和 `PRECHECK` 共用依据查询。使用唯一的 `line_id`，指定发生日，按字段附 `fact_sources`。所需职级必须经过核实。省份兜底只接受可信的城市和省份。历史职级无法核实时追问，不直接套用现职级。只有 `READY` 表示依据完整，不能据此推断合规或自动提交。

本机调试使用模拟身份 `staff`、`manager`、`senior`、`executive`。下例只需在前述 PowerShell 中运行。

```powershell
$base = 'http://127.0.0.1:8768/api/v1/policy'
$headers = @{Authorization = "Bearer $token"}
$question = @{question='杭州酒店一晚上限是多少？'; clock='2026-06-26'} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$base/ask?diagnostics=true" -Headers $headers -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($question))
$batch = @{purpose='PRECHECK'; lines=@(
    @{line_id='night-1'; fee='HOTEL'; city='杭州'; expense_date='2026-06-30'}
    @{line_id='night-2'; fee='HOTEL'; city='杭州'; expense_date='2026-07-01'}
)} | ConvertTo-Json -Depth 5
Invoke-RestMethod -Method Post -Uri "$base/basis" -Headers $headers -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($batch))
```

浏览器调试使用签名会话保存最近一轮模拟条件。接口拒绝由请求体传入发布号、真实员工身份、范围、提示词与模型配置。原文另由 M07 按访问者当前权限核验。业务无依据与系统读取失败分别返回业务状态和错误响应。

## 4 检索、模型与验证

- 结构化标准走精确查询。明确制度用语先走全文，口语或文本证据不足时补向量，双路候选按 RRF 合并。查询只使用同一发布批次、范围及费用日期。清单关联可补全低排名的必要条款。预审不受候选数限制。
- 默认规则理解、模板和已核实原文即可工作。BGE 只用于编码。需要可选生成时，在安全环境配置 `M08_ALLOW_MODEL=1`、`M08_LLM_URL`（完整 HTTPS Chat Completions 地址）、`M08_LLM_MODEL` 和 `M08_LLM_KEY`。只使用已获准接收相应数据的服务。理解阶段可能发送脱敏问题，组织阶段会发送必要的制度摘录。
- 模型只可建议已知主题或排列完整候选结论，每次咨询最多两次调用。未知引用、擅改事实或生成失败时退回已核实内容。M09 依据接口不调用生成模型。没有引入常驻精排服务。
- 运行 `python -m pytest policy_retrieval/tests -q` 做离线检查。数据库、真实向量、固定题集和检索对照的复现步骤在[评测协议](evaluation/protocol.md)。
