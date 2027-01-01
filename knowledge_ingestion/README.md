# M07 制度知识库

[项目首页](../README.md) · [业务需求与验收案例](../docs/m07-requirements.md) · [技术设计](../docs/m07-architecture.md) · [整体架构](../docs/module-architecture.md)

**一笔跨月住宿能否用同一批制度查出两晚不同的标准？** 在这里上传完整制度，发布后再导入调标通知。员工查 6 月 30 日和 7 月 1 日的杭州住宿时，可以分别看到旧表格和新通知，财务能核对原始单元格和每次变动的原因。

本模块有独立的管理后台、只读查询接口、后台进程和数据库。仓库原有 `service/` 仍使用原始演示数据。这里的日期和调标通知均为模拟数据。

![财务管理员核对模拟制度中金额相同、职级和城市等级不同的两个表格单元格](../docs/m07-review.png)

## 本地启动

从仓库根目录执行。需要 Docker Compose v2、Python 3.12 或 3.13。以下以 PowerShell 为例，首次运行安装依赖和模型需要联网。网页和数据库都不需要外部生成模型密钥。

```powershell
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r knowledge_ingestion/dev-requirements.txt
& $py -m knowledge_ingestion.setup --download
& $py -m knowledge_ingestion.samples
```

`setup --download` 把[固定版本的本地编码模型](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)安装到 `models/embed/` 并校验 SHA-256。已有模型时可将 `M07_MODEL_DIR` 指向同时含 `tokenizer.json` 和 `model_quantized.onnx` 的目录。生成的三份演示文件位于 `var/demo/`，不会进入版本库。

```powershell
if (!(Test-Path -LiteralPath '.env.m07')) {
    & $py -c "import secrets; print('M07_DB_PASSWORD='+secrets.token_hex(24))" | Set-Content -Encoding ascii .env.m07
}
$dc = @('compose','--env-file','.env.m07','-f','compose.m07.yaml')
docker @dc build api
docker @dc up -d --no-build
docker @dc ps -a
```

`init` 以状态码 0 退出代表初始化完成。`db` 和 `api` 应为 healthy，`worker` 持续运行。默认只监听 [127.0.0.1:8767](http://127.0.0.1:8767/login)。如需修改端口，在 `.env.m07` 中另起一行设置 `M07_PORT=8769`，再执行 `up`。

**登录容器版**时在本人终端读取以下两个随机口令。选择对应身份的 `token` 粘贴进登录页。`finance` 可管理制度，`employee` 仅可查询发布结果。请勿把输出贴到日志、工单或 GitHub。容器的 `init` 服务自动初始化身份，宿主机只需使用 `--download` 安装模型。

```powershell
$users = (docker @dc exec -T api cat /data/access.json | ConvertFrom-Json).users
$users | Select-Object name, role, token
```

使用 `docker @dc stop` 停止服务，`docker @dc up -d --no-build` 恢复。在新终端中先重新定义 `$dc`。保持数据库密码与现有数据卷一致。代码更新后重新构建镜像并启动，原件及历史发布结果保存在两个持久卷中。

## 走一遍财务审核

首次演示建议使用生成的样本，以下流程无需改代码。进入管理后台后点击 **上传制度**。演示范围保留 `*`，失效日期留空。

| 文件 | 登记方式 | 核对要点 |
|---|---|---|
| `basic.pdf` | 完整制度，名称“差旅制度”，编号 `FIN`，版本 `V1`，2026-01-01 生效 | 搜索 `550.00`，逐一选择两个命中。一个是一线城市“其他”组，另一个是二线城市 M3、P5 组。核对高亮、职级、表头和单位，再看兰州的跨页表头。 |
| `notice.pdf` | 补充通知，选择上一步发布的基础版本，名称“住宿调整通知”，编号 `NT`，版本 `V1`，2026-07-01 生效 | 核对“替换”目标 `HOTEL:其他:T1`、600 元和原文，填写原因后 **确认并保存本条**。发布预览应展示一段旧区间拆成两段。 |
| `revision.pdf` | 可选。沿用编号 `FIN` 和名称“差旅制度”，版本 `V2`，2027-01-01 生效 | 整版给出 620 元。财务若选“继续适用”，原通知的 600 元仍有效。若确认废止通知，新版按 620 元查询。 |

每份文件都要单独完成以下操作，再上传下一份。

1. 等待后台解析。查看“待处理”“已收录”和“已排除”列表。点出处定位原页，逐项确认费用类型、金额、单位、例外和适用条件。修正需要填写原因。
2. 打开 **发布预览** 检查变更。点击 **审核通过** 后，后台为已收录的内容建立分词和向量索引。此时员工仍只能查旧批次。
3. 状态到达 **待发布** 后，点击 **确认发布**，填写说明。若另一名管理员刚发布了新批次，先更新基准并重新确认。已批准内容需创建修订稿才能修改。
4. 打开 **查询依据** 或使用员工口令登录。输入杭州、职级组“其他”，对比两晚的标准。点“查看原文”可看适用依据，替换过的条目还能另查历史来源。

也可以用[公开的 24 页《财务管理制度》](https://static.cninfo.com.cn/finalpage/2025-08-22/1224534498.PDF)代替 `basic.pdf`，建议使用独立的演示环境。重点核对第 16 页交通表底部的跨列说明、第 17 页两个 550 元单元格，以及第 18、19 页的城市续表。流程图若只能提取标题，需要补充文字版或明确排除。不要把演示通知当作原公司的实际调整。

## 如何读取发布结果

用浏览器登录后可在同一站点访问查询接口。脚本可发送 `Authorization: Bearer <token>`。查询范围取自服务端配置的账号，调用方不能通过请求体扩大范围。

```powershell
$headers = @{ Authorization = 'Bearer ' + ($users | Where-Object name -eq employee).token }
$body = @{
    lines = @(
        @{ day='2026-06-30'; fee='HOTEL'; grade='其他'; city='杭州' },
        @{ day='2026-07-01'; fee='HOTEL'; grade='其他'; city='杭州' }
    )
} | ConvertTo-Json -Depth 4
$result = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8767/api/published/batch -Headers $headers -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body))
$result.lines | Select-Object day,release_id,status,@{Name='yuan';Expression={$_.standard.spec.fen / 100}}
```

| 住宿夜 | 发布批次 | 适用标准 | 原文 |
|---|---|---|---|
| 2026-06-30 | R2 | 550 元/间夜 | 完整制度原表 |
| 2026-07-01 | R2 | 600 元/间夜 | 补充通知 |

上表假设从空库只发布前两份文件。金额字段 `fen` 是整数分。`ACTUAL` 代表实报实销，金额为空。每晚实际房费 580 元时，示例下游按两晚分别取低得到 1,130 元。M07 提供依据，核算和预审属于 M09。

| 调用 | 契约 |
|---|---|
| `GET /api/published` | `day` 为费用发生日，`fee` 使用 `HOTEL`、`TRAIN`、`FLIGHT`、`LOCAL_TRANSPORT` 或 `MEAL_ALLOWANCE`。住宿和市内交通需要 `city`，用餐补助之外需要 `grade`。 |
| `POST /api/published/batch` | 同一请求的 1 到 100 条明细固定同一 `release_id`。每条返回 `standard`、适用条款 `clauses`、必要时的 `city_basis` 和 `basis_hash`。 |
| `GET /api/search` | 指定 `day`、`q`。默认使用中文分词和 PostgreSQL 全文检索，`semantic=true` 使用本地 BGE 和 pgvector 精确向量检索。两条路径独立，精确金额不使用相似度排名。 |
| `GET /api/evidence/{release_id}/{entry_id}` | 再次校验范围，仅返回相关片段、单元格及页码。被替换条目的 `replaced_basis` 指向历史依据。员工不能访问管理端整页预览。 |
| `GET /api/snapshots/{id}` | 管理员查看快照、逐项建议、修正记录、审核操作和后台任务。完整接口定义可读 `/openapi.json`。 |

遇到 `MISSING` 先补充条件，未知地名不能直接套用“省内其他城市”。`NO_BASIS` 与 `AMBIGUOUS` 均需财务核实。下游可以按明细保存发布号、引用编号和依据摘要，提交前再比对摘要。原有报销服务尚未接入这一流程。

## 维护与故障排查

| 位置 | 责任 |
|---|---|
| [parse.py](parse.py) · [tables.py](tables.py) | 解析文字型 PDF，按条款和句群分块。原始块与知识块多对多关联。表格按坐标恢复合并单元格，跨页续表保留各页来源。 |
| [catalog.py](catalog.py) · [domain.py](domain.py) · [assist.py](assist.py) | 文件登记、候选提取、建议校验、人工核对与修订。未经人工批准及发布的内容不会出现在员工查询中。 |
| [worker.py](worker.py) · [indexing.py](indexing.py) | PostgreSQL 行锁领取任务。租约 90 秒，每 20 秒续租。进程退出后允许接管，旧令牌不能写入。索引按输入摘要和模型版本复用。 |
| [release.py](release.py) · [迁移](migrations/versions/0001_policy.sql) | 14 张业务表。日期包含起始日，不含结束日。审查有效期、权限范围、引用、职级交叉、审核摘要及索引完整性，事务内切换批次。 |
| [published.py](published.py) · [web.py](web.py) | 已发布内容查询、历史证据、财务工作台和 HTTP 访问控制。 |

- **后台等待或失败**　用 `docker @dc logs --tail 60 worker` 查看进程。原件限 20 MiB、150 页，扫描件和无可用文字的正文页需换可读版本。模型缺失或校验失败时先修复挂载，再从快照页重试任务。未切换批次前旧发布结果继续按原有效期提供查询。
- **修正、换版和停用**　修订保留原件和旧快照。临时通知需明确到期恢复或终止。整版更新须指定既有通知的去留。停用生成新批次并截断区间，历史批次仍可回查。
- **可选生成模型**　默认使用程序建议与人工审核。仅在允许发送制度片段时为 worker 配置 `M07_LLM_URL`、`M07_LLM_MODEL`、`M07_LLM_KEY`。URL 需为完整的 HTTPS Chat Completions 接口。只向该接口发送相关片段和有限候选。模型标签、关系和变更均需核实，服务失败时保留待办项。
- **运行边界**　当前使用本地模拟身份，职级由用户输入供试查。企业上线前需对接 M02 和可信员工目录，按组织配置权限以及 HTTPS、监测与备份。备份需同时覆盖 PostgreSQL、`/data/originals` 和单独保管的身份密钥。表格提取按已验证版面实现，其他排版需人工复核。未实现 OCR、企业微信入口、OA 写入或自动判定报销合规。

## 运行测试

在已安装开发依赖的环境执行下面的命令。未设置测试库时只运行不依赖 PostgreSQL 的用例，未提供公开 PDF 时跳过实际版面用例。

```powershell
& $py -m pytest -q knowledge_ingestion/tests
& $py -m ruff check knowledge_ingestion
```

完整验证请使用独立的 PostgreSQL 16 测试库，库名以 `_test` 结尾。测试会为每个用例创建随机 schema 并在完成后清理。以下示例在本机临时启动专用容器，端口冲突时需更换映射和连接串。

```powershell
$env:POSTGRES_PASSWORD = & $py -c "import secrets; print(secrets.token_hex(24))"
docker run --rm -d --name expense-m07-check -e POSTGRES_PASSWORD -e POSTGRES_DB=expense_test -p 127.0.0.1:55438:5432 pgvector/pgvector:pg16
docker exec expense-m07-check pg_isready -U postgres -d expense_test
```

等待数据库就绪，再运行以下命令。可先将 `$env:M07_SAMPLE` 指向本地的 24 页公开制度 PDF。未设置 `M07_MODEL_DIR` 时测试使用替代向量，实际服务始终要求可校验的本地模型。

```powershell
$env:M07_TEST_DATABASE_URL = "postgresql+psycopg://postgres:$($env:POSTGRES_PASSWORD)@127.0.0.1:55438/expense_test"
$env:M07_MODEL_DIR = (Resolve-Path 'models/embed').Path
& $py -m pytest -q knowledge_ingestion/tests
docker stop expense-m07-check
```

测试覆盖上传去重、跨页引用、无证据的模型建议、旧租约和旧页面写入、并发首发、审核失效、通知换版、停用、索引失败回滚、跨月批量读取及范围隔离。模拟生成模型使用 HTTP 测试响应。前端随包提供 [HTMX 2.0.8 许可](static/vendor/htmx-LICENSE)。
