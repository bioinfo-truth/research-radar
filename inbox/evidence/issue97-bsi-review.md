# #97 英国 BSI 目录复查隔离验收

2026-12-12（香港时间）。[事项 #97](https://github.com/bioinfo-truth/research-radar/issues/97)，基线 `99a3077842acc5b9ee148c82e3b460ad1f22cb35fd23eab3ac7cfc41469504a6`（含 #95），功能提交 `5005e46a45152a5f9b749b2b3f16a18d08e2a5f4fd0684a64586ba7d5f62adb7`。环境为 Linux x86_64 任务 worktree、Python 3.14.4、SQLite 3.46.1、Chrome 155.0.8059.84、Node 22.22.3。实取与回放各用独立 SQLite 库。Chrome 回放由合成课题和回环服务提供。生产实例和调度未变更。

## 公开依据与可点入口

- 沿用 [#76 已登记的 BSI 目录和英国版关系](issue76-standard-directions.md#导航与官方依据)。2026-12-12 的 BSI 公开页文本第 14–18 行为英国版编号、题名及 `Current`，第 67–78 行记载等同采用关系与发布方。分别保留英国版本复查和国际版采用关系。状态词取自 BSI 对产品目录的说明。页面版权归发布方，库内只记录公开事实字段和响应摘要。 [BSI 官方目录](https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry) · [BSI 目录字段说明](https://knowledge.bsigroup.com/articles/how-to-navigate-the-bibliographic-information-of-a-standard)
- Chrome 以 375 像素视口实际点击 [收件箱](http://127.0.0.1:8765/) → [益生菌相关](http://127.0.0.1:8765/standards/probiotics) → [BS ISO 19344:2015 详情](http://127.0.0.1:8765/standards/probiotics/bs-iso-19344-2015) → 「BSI 官方目录 · BS ISO 19344:2015」。外链主文档返回 HTTP 200，最终地址为原官方 URL，页面显示英国版编号及 `Current`。本地链接对应下方复现服务。 [BSI 官方入口](https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry)

## 真实请求

独立的 Python GET 返回 HTTP 200、UTF-8 HTML、94,256 字节，SHA-256 为 `f5a12ecf95a114264d844899e2b56ba804108512eeafcd89b469526a9708dc0d`。该响应第 259 行的商品标题区包含 `h1[data-testid=standard-designator]`、题名 `h2` 和状态 `h3`。功能解析器复跑该响应，三项与正式记录一致。检查绑定精确英国版编号，缺字段、其他版本或只出现国际版编号时记为字段证据不足。

在另一个新隔离库直接运行 `standard-check`，两来源按下表交错请求各自发布方，四次退出码均为 0。真实 BSI 请求成功解析三个字段，观察状态为 `Current`，本轮没有遇到读取限制或观察到状态变化。

| 完成时间 UTC（2026-12-12） | 来源 | 回执 | 结果 | 待核 |
| --- | --- | ---: | --- | ---: |
| 02:47:02.515350 | BSI | 1 | baseline | 0 |
| 02:47:02.958463 | 国标 | 2 | baseline | 0 |
| 02:47:04.153641 | BSI | 3 | unchanged | 0 |
| 02:47:04.519376 | 国标 | 4 | unchanged | 0 |

两条 BSI CLI 响应 SHA-256 均为 `1e865cd64b7d8eb15ebf81a474a31a6a5f611dee972d39c0143d37657eacf725`，两条国标 CLI 响应均为 `892d6f24853ad91261c6ec7dde525f973fef0876585abff400206e02a57a0988`。CLI `status`、MCP `monitor_status` 和两个 HTTP 详情分别显示 BSI 回执 3 和国标回执 4 的依据，页面显示「直接读取」，两页读前读后 SQLite dump 一致。首次探测给负责人数据库指定了读者模式，服务器按原规则拒绝启动。以负责人模式重开同一隔离库后，两页均返回 HTTP 200。 [国标详情](http://127.0.0.1:8765/standards/fecal-transplant/gb-t-41910-2022)

## 固定输入与失败模拟

[BSI 固定样本](issue97-fixtures/bsi-directory.html) 是按实测标题区构造的最小 HTML，SHA-256 为 `127013fc5bf76c9705634e1384dee6b85cbc61df8abe38bc9b7f8958377635f5`。用该样本及其确定性替换依次回放，Chrome 每轮从收件箱实点至 BSI 详情，显示对应状态、最近成功响应指纹和待核条数。每轮浏览前后 SQLite dump 一致，详情在 375 像素视口无横向溢出。以下回执编号来自 Chrome 回放库，状态变化与限制均为模拟输入。

| 场景 | BSI 本次回执与结果 | 最近成功 / 最近一致 | BSI 待核 |
| --- | --- | --- | --- |
| 未查 | 无，显示「未检查」 | 无 / 无 | 0 |
| 首次固定输入 | #2 `baseline` | #2 / #2 | 0 |
| 相同输入 | #3 `unchanged` | #3 / #3 | 0 |
| 模拟 Current → Withdrawn | #5 `changed` | #5 / #3 | 1 条（#2） |
| 重复同一变化 | #6 `changed` | #6 / #3 | 同一条（#2） |
| 模拟受限 | #7 `read_failed`，HTTP 403 | #6 / #3 | 保留 #2 |
| 模拟读取超时 | #9 `read_failed`，TimeoutError | #6 / #3 | 保留 #2 |
| 模拟状态字段缺失 | #10 `missing_fields` | #6 / #3 | 保留 #2 |

国标回执 #1、#4、#8 在回放序列中交错执行，国标两次变化均关联其自身的待核 #1。自动化专项另外通过 CLI 入口选择来源，固定输入经测试适配器写入回放库。专项校对每次状态和退出码、两份详情的独立指纹、两名读者看到的同一公开详情，以及并发中仅同来源后启动的检查取代先启动的检查。SQLite 完整性检查为 `ok`，外键检查为空。

## 既有回执复验与复现

用 `git archive` 从上述基线导出 `inbox` 和 `research`，运行旧版 `replay_sequence` 在新库生成 9 条国标回执和 2 条待核差异。以功能提交打开同一库，国标状态 JSON 与旧版逐字段相同，BSI 初始为未检查。运行 BSI 后国标状态仍逐字段相同，再次运行同一国标变化沿用原待核 #1。原有两表记录逐行一致，schema 保持 32，完整性和外键检查通过。

在仓库根目录可用新隔离库复现手动检查和可点入口。每个来源复查以 `--source` 显式选择，`status` 在 `standard_sources` 逐来源返回回执。

```bash
umask 077
mkdir -p .rr-inbox
trial_dir=$(mktemp -d "$PWD/.rr-inbox/issue97.XXXXXXXX")
db="$trial_dir/inbox.sqlite3"
python3 -m inbox.monitor_cli --db "$db" status
python3 -m inbox.monitor_cli --db "$db" standard-check --source bs-iso-19344-2015
python3 -m inbox.monitor_cli --db "$db" standard-check --source gb-t-41910-2022
python3 -m inbox.monitor_cli --db "$db" status
python3 -m inbox --db "$db" --offline --interval-seconds 0 --tracking-interval-seconds 0 --port 8765
```

固定输入专项命令为 `python3 -m unittest inbox.test_standard_review inbox.test_standards -v`，11 项通过。历史归档按 [#21 的固定版本与变量](issue21-upgrade-2026-12-10.md#审查修复复跑) 复跑 `python3 -m unittest -v inbox.test_maintenance`，16 项通过。首次专项运行的浏览路径断言使用了链接简称，改为完整链接标题后通过。首次 Chrome 脚本点在折行链接的外接矩形中部，详情未打开，改用首行实际链接区域后完整复跑通过。

Antumi 配置检查首轮在既有引文回执用例失败，基线归档单独运行同一用例也失败。用例将首次观察设为当天 UTC 04:05:06，重复观察使用运行时钟，导致该时刻前运行时重复观察的时间更早。测试数据将重复观察固定为 UTC 04:05:07，保持原断言，单独复跑通过。

```bash
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

上述配置检查完整复跑退出码 0。主套件 233 项，230 项通过，3 项按原规则跳过并由前述历史归档复跑补验。采集套件 9 项通过，差异检查通过。

原始浏览和测试日志、真实请求 HTML 与实取库保留在忽略目录 `.rr-inbox/issue97/`，浏览器回放库随试验结束清理。提交包括代码、合成输入和上述公开字段验收记录。
