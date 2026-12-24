# 主服务 · 从上传住宿票据到拿到模拟财务单号

个人项目的本机教学版。示例行程 T17 在上海住两晚，每晚 400 元。先让报销任务停在待确认，再插问住宿限额。最后分别模拟正常提交、已建单却丢回执、请求没有送达。用同一套代码比较前端看见的状态和模拟财务库中的真实记录。

[桌面预览](proof/preview.png) · [手机宽度预览](proof/mobile.png) · [测试与故障复现](../docs/testing.md) · [返回首页](../README.md)

## 一次演练

按[首页](../README.md)装好依赖后，Windows 用户可以双击 `start.cmd`。也可在 `service/` 目录中运行 `python -B server.py --open`。仅监听本机 127.0.0.1，默认端口 8765。若端口被占用，可加 `--port 8766`。关闭时按 Ctrl+C。

1. 默认实验模拟“已建单，回执丢失”。保留 PDF 和方案 A，点“上传样例并预检”。应看到两晚均通过、待确认、模拟财务库 0 张。
2. 点“插问制度”区域的“查询”，打开原文链接查看表格。问答运行显示 COMPLETED，原任务保持 WAIT_CONFIRM 和版本 v1。
3. 点击“确认提交”。注意应用的 RECONCILING 和观察窗口中的 1 张单。此时只有演示者能看见下游数量，应用恢复逻辑不会读观察窗口。
4. 点“再点一次确认”，然后点“按原请求号查单”。结果为 SUBMITTED，回执 R1，财务端仍为 1 张单。这里的 SUBMITTED 只表示模拟系统已建单。
5. 选择“请求未送达”，点“新建实验”，重复上面的操作。查单为空，任务仍待核实，票据继续占用。实验不自动换号重发。
6. 另开实验，把酒店明细设为“暂缺水单”，再补入方案 A。选择方案 B 时第一晚 450 元超标。选择扫描图片可查看真实 OCR 结果存在歧义时的暂停行为。若想复现跨草稿查重，先点“另建一张草稿”，再分别确认两张草稿。

每次新建实验生成独立空间，当前浏览器在本地保存其编号。刷新页面会从数据库恢复任务。切换端口、浏览器、清除站点存储或新建实验时不会自动恢复原空间。应用库和模拟财务库在 `var/<实验编号>/`，演示数据会保留在本机，不随压缩包发布。当前界面只加载内置样例，服务端核对上传文件的摘要，因此请勿上传真实票据。

## 运行环境

验证使用 Windows、Python 3.13、FastAPI 和 Uvicorn。若在其他电脑解压，可在项目目录建立独立环境。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B server.py --open
~~~

可用以下命令跳过界面，自动请求 HTTP、停止第一个 Uvicorn 进程、从临时数据库启动新进程再查单。脚本只管理自己启动的测试子进程。最后一条命令运行接口和并发测试。

~~~powershell
python -B http_demo.py --case lost
python -B http_demo.py --case before
python -B http_demo.py --case normal
python -B -m unittest -v
~~~

## 哪些部分在实际执行

- 真实执行 FastAPI 路由、multipart 文件上传、PDF 文本提取、票面核对、逐晚限额、工具检查、SQL 事务、重复请求处理、跨草稿占用与按原号查单。扫描图默认读取样例的 Windows OCR 快照。两份数据库相互独立。
- 生成式工具选择由 [脚本策略](runtime.py) 驱动。界面按钮确定本轮意图，工具调用遵循调用编号和回填协议。实际生成模型请求为 0。模拟轮数只描述这个脚本的决策次数。发票台账与财务端均为虚构数据。
- 默认检索模式预存四个问题在上海、普通员工、2026 年 7 月 1 日条件下的两路排名和 24 对真实的 BGE 分数。每次提问都实时执行 RRF、排序、截断、规则摘录和引用检查。可在下文的实时模式运行双编码器、PGlite SQL 和交叉编码器。
- 单用户 E7 的本地演示。X-Lab 只隔离不同实验，不能充当企业身份认证。各实验的查重相互独立。没有真实登录、审批、付费调用、后台常驻恢复、跨实例部署或线上吞吐测试。

## 请求和状态

除创建实验、读取样例和查看配置外，API 请求需在 X-Lab 头中携带创建实验得到的随机编号。实际客户端示例见 [http_demo.py](http_demo.py)。

| 请求 | 处理内容 | 关键读写 |
|---|---|---|
| POST /api/labs | 选择 normal、lost、before 或 verify_timeout，创建实验 | settings |
| POST /api/files | multipart 的 file 与 part，后者选 invoice、folio_a、folio_b 或 scan | files，按用户、页类型和文件摘要复用 |
| POST /api/runs | prepare 预检或 query 查询制度，均携带 client_id | runs、events。预检写 tasks，通过后才有 drafts |
| POST /api/tasks/{id}/confirm | 仅传 version，复核归属、版本和快照，先占票，再发给模拟下游 | actions，独立财务库 orders |
| POST /api/tasks/{id}/reconcile | 按原号查询，无须重新确认 | actions、orders |
| GET /api/state | 获取当前实验的任务、记录数和事件 | 只读 |
| GET /api/observer | 用于演示者核对模拟财务单数 | 只读，不参与业务决策 |

一份练习 PDF 包含发票页与两种水单。界面按所选页用途发送两次文件上传，后端提取对应页。真实的用户操作可以是两个独立附件。本实验只接受提供的样例字节。

[请求入口](server.py) → [Runtime 与工具权限](runtime.py) → [票面与逐晚校验](checks.py) 或 [制度查询](policy.py) → [确认、占票和恢复](ledger.py) → [模拟财务库](storage.py)。[表结构](schema.sql)包含应用库的 7 张表。

### 为什么本轮结束，草稿还能继续

Runtime 是本轮的执行过程。它检查工具名、参数、调用编号、阶段和预算，上限为 4 轮决策、3 次工具调用。生成草稿时第一轮执行 check_expense，第二轮准备快照，第三轮申请确认并结束。决策和工具结果先保存在内存，通过版本检查后，任务、草稿快照、该轮响应和事件一起写入数据库。插问制度单独执行两轮，一次取证、一次输出，通常只写问答运行和事件，原草稿保持不变。

tasks.phase 记录提交前的业务阶段。存在 actions 行时，统一读它的状态作为任务当前状态。重复消息返回原运行结果，其中的任务快照可能已经过期，应通过 GET /api/state 读取最新进度。确认按钮只有后端 HTTP 入口，模型无法直接调用。工具名叫 request_confirmation 表示显示确认卡。

### 三种重复分别在哪里拦截

1. 消息重投按 client_id 复用已经提交的运行结果。同号不同内容返回 409。并发请求可能都做了预检，提交运行结果前会再次查重。
2. 对同一版本重复确认时，先读取已有的 actions 行。请求号由主体、用户、报销任务、版本和动作确定。本例用任务号和版本唯一定位草稿。如 T17 表示预先存在的出差行程，T1 表示此次实验创建的第一笔报销任务。
3. 不同草稿使用同一张票时，依靠 actions 的主体、票种、票号联合唯一约束。并发确认中只有成功登记的请求可以发出。已占用时返回 IN_USE 或 DUPLICATE。

本地事务先持久化 SUBMITTING，再调用独立的财务服务。收到回执写 SUBMITTED，超时写 RECONCILING。重启后仍然按原请求号核对快照和回执。持续未查到的请求保留占用，真实应用还要设计查单调度、人工处理、权限撤回及释放流程。两库不共享事务，无法据此声称所有请求必定且仅执行一次。

## 实时检索选项

准备好下方模型与依赖后，可在本目录运行 `python -B server.py --live --open` 或 `python -B http_demo.py --case lost --live`。这会重新编码问题，启动本机 Node.js，在临时 PGlite 实例执行 pgvector 与全文 SQL，再对融合候选计算 BGE 分数。每次为单个请求重建临时库，仅适合演示。当前页面提供四个问句，实时模式下 HTTP 接口还接受自定义制度提问。回答器仅支持本套制度的一些表达。

仓库不包含模型和 node_modules。若在另一台电脑上重算，需要 Node.js 及下列可选依赖。

~~~powershell
python -m pip install -r live/requirements.txt
npm ci --prefix live
$env:EXPENSE_EMBED = "$PWD/models/embed"
$env:EXPENSE_RERANK = "$PWD/models/rerank"
python -B server.py --live --open
~~~

两个模型目录分别放入对应版本的 model_quantized.onnx 和 tokenizer.json。向量模型使用 [BGE-small-zh-v1.5](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)，精排模型使用 [BGE-reranker-base](https://huggingface.co/Xenova/bge-reranker-base/tree/280bcc27a84e0b898c251e06fddb25171bd9b101)。模型文件在各版本的 onnx 目录，分词器在根目录。脚本会核对摘要。
