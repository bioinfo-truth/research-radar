# 期刊与公众号订阅

在 Web 的「相关推荐」核对画像、公众号、推荐理由和操作历史。「监测与配置」列出期刊及检查回执。保留、移出、恢复作用于推荐。选入的书目进入一个已建立的课题，首次关联为待筛。已有决定保留原样，可点进该课题显式修改。同一本地书目和既有 Zotero 绑定可由多个课题共用。公众号文章按推荐内容保存，文献统计只计书目。

## 网页管理期刊

在「订阅中心」展开「登记期刊」，输入名称、带校验位的 ISSN 和首个 UTC 窗口的起始日。带连字符和不带连字符的同一 ISSN 只登记一次。暂停后不再启动新窗口，恢复时沿用上次成功水位。旧表单被拒绝时请刷新确认当前状态。

登记和刷新不会执行采集。实际检查仍依赖监测画像和既有检查任务。外部排期未经核实时显示「排期未知」。期刊新增按各刊最近成功窗口内首次在期刊监测中命中的书目计算，点击日期对应的来源链接可核对窗口覆盖和归并依据。

## 启动隔离试用

在仓库根目录准备私有路径。使用已有库时，按[升级演练](UPGRADE.md#在授权副本上演练)备份并升级到独立副本。下面的命令也可从空库试用。

```bash
umask 077
mkdir -p .rr-inbox/monitor-demo
export RR_MONITOR_ROOT="$PWD"
export RR_MONITOR_DB="$PWD/.rr-inbox/monitor-demo/inbox.sqlite3"
export RR_WECHAT_EXPORTS="$PWD/.rr-inbox/monitor-demo/exports"
mkdir -p "$RR_WECHAT_EXPORTS"
python3 -m inbox --db "$RR_MONITOR_DB" --offline --tracking-interval-seconds 0 --port 0
```

在 MCP 客户端顺序启动 `python3 -m inbox.monitor_cli --db /绝对路径/inbox.sqlite3 mcp`，工作目录为仓库根目录。入口使用 MCP 2025-11-25 的 stdio 传输，也接受列于实现中的旧版协议协商。以下是可以发送给该进程的合成 JSON Lines。实际使用时从 `monitor_status` 读出版本，首次登记传 0。保存新的画像版本会重评已检查内容，包括过去未命中的内容。命中规则在标题和摘要中匹配同一组全部词条，任一组合命中即推荐。名字、词条和理由按私有配置管理。

```jsonl
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"local-test","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"monitor_save_profile","arguments":{"name":"示例画像","expected_version":0,"rules":[{"all":["microbiota","donor"],"reason":"供者相关证据","category":"core"},{"all":["orbital","webinar"],"reason":"示例活动","category":"exploratory"}],"exclusions":[{"all":["cardiovascular imaging"],"reason":"心血管影像"}]}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"monitor_save_source","arguments":{"id":"microbiome","kind":"journal","name":"Microbiome","locator":"2049-2618","start":"2026-12-09","expected_revision":0}}}
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"monitor_save_source","arguments":{"id":"wechat-example","kind":"wechat","name":"合成公众号","locator":"demo-publisher","start":"2026-12-09","expected_revision":0}}}
{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"monitor_status"}}
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"monitor_assessments","arguments":{"version":1,"excluded_only":true}}}
```

正向规则可标为 `core` 或 `exploratory`，既有未标组的规则继续作为核心兴趣运行。规则逐来源记录评估。标题与摘要的合并文本满足排除词组时，该记录计入排除并退出推荐命中计数，仍保存同时触发的正向依据。期刊书目继续以已解析的书目标识归并。更新时省略 `exclusions` 会沿用上一版，显式传 `[]` 可清除。`monitor_status` 返回当前画像、历史画像及运行回执。`monitor_assessments` 返回指定画像版本的正向与排除依据及当时的题名、摘要和来源名称。默认当前版本，每页最多 100 条，使用 `next_before_id` 读取下一页。同版本后续收到更题或更名时，`history` 保留此前的判断输入。

网页「相关推荐」显示画像规则、版本历史和当前最多 20 条排除记录。当前画像不再推荐、但已有人工操作的条目，可在当前未推荐的人工记录或已移出推荐中查阅。推荐保留和移出状态、历版依据、课题纳排与 Zotero 绑定由各自的既有记录保留。页面分别显示 Radar 首次订阅接收的 UTC 时间与来源，以及首次命中的画像版本、时间、依据和触发途径。最初未命中的条目经重评进入推荐时仍沿用最初接收记录。对应画像版本的 MCP 评估记录提供首次接收 `first_observation`、首次命中快照 `first_match`、触发途径 `first_match_origin`（`profile` 或 `window`）和成功窗口 `first_match_window`。画像重评没有订阅窗口。升级从成功回执恢复可证实的接收信息和命中输入，证据不足的字段标为未知。运行回执保留当轮命中、排除及来源快照。每次推荐页响应使用同一数据库读快照；画像更新后提交旧表单会提示刷新。

订阅身份由固定类型与定位符定义。期刊用 ISSN，公众号用获准导出目录内的稳定账号别名。可用最新 `expected_revision` 修改名称和暂停状态。更换来源应登记新来源，以便分别保存水位和发现来源。暂停后续启会从原水位继续。画像和来源修改采用版本检查，过期修改会被拒绝。

## 登记监测课题

同一负责人 MCP 进程提供 `topic_register`、`topic_read`、`topic_revise`，登记的是 PubMed 课题而非订阅画像；沿用收件箱配置、版本与既有调度。详见 [登记与修订试用](evidence/issue68-topic-registration.md)。MCP 不对读者监听器开放，只有负责人授权的本地进程可访问私有数据库。

## 登记关键文献与管理跟踪标记

- `topic_seed_read` 必须传 `topic_id`，返回该课题当前 `version` 和 `seeds`，每条包含 `id`、书目标识、入选理由、布尔值 `tracking` 及 `tracking_reason`。未保存配置的课题返回 `version: null` 和空列表；先保存配置再登记。网页登记的种子也在同一列表。
- `topic_seed_register` 必须传 `topic_id`、当前 `expected_version`、稳定的 `request_key`、`title`、`direction`（研究方向）和 `reason`（入选理由），并至少提供 `pmid`（正整数的十进制字符串）或 `doi`。可带 `url`；省略时使用 PubMed 或 DOI 链接。不联网补齐元数据；新种子初始不跟踪。同版本已有相同 PMID 或 DOI 时拒绝新登记，请回读并使用已有种子。
- `topic_seed_set_tracking` 使用同样的课题、版本和请求键参数，另传当前列表中的 `seed_id` 和显式布尔值 `tracking`。开启必须提供非空 `tracking_reason`，取消时省略；取消只改标记，保留最后一次跟踪理由、种子、既有引文路径和文献决定。理由是否保留不能代替读取标记。
- 两种写入都返回 `{topic_id, version, seed_id}`，不是当前状态。版本仍有效时，同课题同键同规范化请求返回原回执，不重做写入；即使后来网页或 MCP 已改变标记也不覆盖。同键改变操作或参数会拒绝，新的决定使用新键。配置换版后旧版本请求（含重放）均拒绝；先回读，确认实际状态并选用新版本的种子 ID，再决定是否提交新操作。

登记、开启、取消都**不启动采集、不写采集队列、不改变定时设置**。如果负责人已另行启用定时前向引文，原调度器仍在到期时读取当前标记；已入队的轮次沿用冻结的名单。最小 stdio 调用、[原网页](evidence/issue91-seed-mcp.md#原网页核对路径)及逐项验收见 [#91 隔离试用](evidence/issue91-seed-mcp.md)。

## 数据范围、窗口和重试

- 期刊通过 [Crossref 的期刊接口](https://www.crossref.org/documentation/retrieve-metadata/rest-api/)按索引时间枚举 `journal-article`。卷号、期号、在线发表日期和卷期出版日期分别按源记录更新，同 DOI 归并。仅提供卷号和在线日期时，继续显示在线日期与卷号，等待明确的卷期出版日期。保留日期原有精度。索引窗可命中旧论文的元数据更新。业务窗口是左闭右开的 UTC 日，服务端包含终点时会在本地剔除终点记录。每页核对总数、长度、重复 DOI 和时间边界。索引是动态的，索引变更而条数未变时，单次扫描无法证明源端为事务快照。
- 公众号入口消费账号主方或项目已授权导出器交付的完整日窗。导出方应原子发布 UTF-8 JSON 到 `$RR_WECHAT_EXPORTS/<账号别名>/<开始>_<结束>.json`。推迟补交时流程继续等待同窗。公共文章链接可作溯源，完整日窗覆盖由授权导出方确认。缺少完整导出的账号保持未检查或检查失败。项目不得用单条文章链接冒充完整列表。
- 每次执行至多为每个订阅提交一个闭合 UTC 日。事务同时写入已检查记录、画像结果、回执和水位。源端失败、窗口不完整或发布回滚时水位保持，后续从同一日起重试。进程退出时保留未完成回执，重跑可接续。并发提交以水位、画像版本和来源版本为准，过期结果记为已失效。只有同一来源、同一窗口有持久成功回执时，该失效执行才可视为窗口已完成，回执提供 `committed_run_id`。成功的零命中照常提交。
- 回执锁定当轮画像版本、检查数、命中数和记录快照。人工复核和保留数是这些命中对应推荐的当前去重状态，后续人工操作会改变读数。只有标识与共享书目相容的观察才能计入其决定。同一来源记录发生标识冲突时，保留原始窗口和画像判定；后窗修正标识也保留既有冲突证据。选入课题是独立操作。推荐区的主题发现标记依据本库路径，判断订阅独有收益还需对照同期主题检查成功回执。

从「相关推荐 → 期刊窗口回执」选择 UTC 日期，也可点击「监测与配置」逐刊回执内的日期。窗口汇总使用各刊成功回执的当轮画像命中，排除当轮已排除的来源记录，按相容的既有书目身份跨刊合并。点击计数可定位同一组题录，逐条回查当轮来源、画像版本、发表日期和已有阅读决定。

首次命中取订阅历史中最早有证据的采集日窗。画像重评和论文发表日期各有独立记录。每刊历史从其登记的起始日算起；缺失或不完整的日窗会标出覆盖缺口。已有更早命中证据的文献归入「此前已命中」。此前覆盖不足或存在未能核实身份的历史命中时，无法确认的文献归入「历史不足」。本窗身份待核的来源记录单独展示，唯一文献计数只统计已归并的书目。本窗部分来源尚无完整成功回执时，页面显示已核实的部分结果及各刊状态。完整日窗可以成功且零命中。[隔离验收与可复现入口](evidence/issue96-journal-windows.md)

公众号合成导出示例，保存为 `demo-publisher/2026-12-09_2026-12-10.json`。

```json
{"account":"demo-publisher","start":"2026-12-09","end":"2026-12-10","complete":true,"items":[{"id":"example-event","date":"2026-12-09","title":"Orbital webinar","url":"https://example.invalid/event","summary":"An example event notice."}]}
```

直接检查并回读 JSON 回执。退出码 1 表示至少一来源失败、失效窗口待重试或无可执行来源。故障修正后发起同一检查命令。

```bash
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" check --source microbiome --until 2026-12-10
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" check --source wechat-example \
  --until 2026-12-10 --wechat-dir "$RR_WECHAT_EXPORTS"
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" status
```

## n8n 手动复验

在私有自托管 n8n 进程中导入[期刊](workflows/journal.json)与[公众号](workflows/wechat.json)工作流。两个文件分别可导入，有手动入口和各自的 UTC 定时触发器，导入后保持未发布。执行进程需要 Python 3、仓库目录、同一隔离库和已授权导出目录。n8n 2.x 默认禁用 Execute Command，需在获准隔离实例的节点配置中显式启用。启动时将前面的 `RR_MONITOR_ROOT`、`RR_MONITOR_DB` 和 `RR_WECHAT_EXPORTS` 传入该进程。更多用法见 [n8n CLI](https://docs.n8n.io/hosting/cli-commands/)。

```bash
export N8N_USER_FOLDER="$PWD/.rr-inbox/monitor-demo/n8n"
export N8N_RUNNERS_BROKER_PORT=38971 # 在本机选用空闲端口
export N8N_RUNNERS_BROKER_LISTEN_ADDRESS=127.0.0.1
export NODES_EXCLUDE='["n8n-nodes-base.localFileTrigger"]'
n8n import:workflow --input=inbox/workflows --separate
n8n execute --id=RadarJournals032
n8n execute --id=RadarWeChatWf032
```

CLI 和手动工作流都可复跑。若继续检查下一日，公众号需要下一日的完整导出。两套工作流分别只覆盖启用的同类来源。以上入口无需发布工作流或切换常驻服务。 [#32 验收索引](evidence/issue32-subscriptions.md)

## 发布方标准目录复查

手动复查按 `standard-check --source` 选择一个已登记的来源，或用 `standard-check --all` 顺序尝试全部已登记来源。每项读取其各自的公开目录，并独立写入回执。CLI `status` 与负责人 MCP `monitor_status` 在 `standard_sources` 按 `source_id` 返回回执，继续在 `sources` 返回既有订阅项。标准复查使用独立的时点快照，可在没有研究画像的库运行。

| 来源 ID | 标准方向 | 核对字段 |
| --- | --- | --- |
| `gb-t-41910-2022` | 粪菌移植相关 | 标准号（含年份版本）、中文名称、标准状态、发布日、实施日、发布单位 |
| `bs-iso-19344-2015` | 益生菌相关 | BSI 英国版文号、目录题名、英国版状态 |
| `pd-cen-ts-17626-2021` | 肠菌检测 | BSI 英国版文号、目录题名、英国版状态 |

在独立私有库（或按 [UPGRADE](UPGRADE.md) 升级、对账后的隔离副本）复验：

```bash
umask 077
mkdir -p .rr-inbox/standard-check
export RR_MONITOR_ROOT="$PWD"
export RR_MONITOR_DB="$PWD/.rr-inbox/standard-check/inbox.sqlite3"
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" status
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" standard-check --source pd-cen-ts-17626-2021
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" status
python3 -m inbox --db "$RR_MONITOR_DB" --offline --interval-seconds 0 --tracking-interval-seconds 0 --port 8765
```

从收件箱侧栏「标准」进入所选方向和文件详情，查看已存回执。上例对应 [肠菌检测技术规范详情](http://127.0.0.1:8765/standards/gut-testing/pd-cen-ts-17626-2021)。有明确国标版本书目的课题仍可从 [标准筛选](http://127.0.0.1:8765/?filter=all&type=standard) 进入原版本详情并返回原筛选。

- BSI 两个来源分别核对完整英国版文号。其他产品、其他年份和仅有国际版文号均记为字段证据不足。国标仍按已登记文号系列核对。原始响应 SHA-256 用于存证，字段差异按规范化后的元数据判断。
- 正式目录和原核对日期不由抓取自动改写。首次与正式记录一致时为 `baseline`，之后一致为 `unchanged`；即使首次成功已观察到差异也标为 `changed`，不能将未经复核的观察冒充正式基线。分别保留最近尝试、最近成功及最近与正式记录一致的检查、UTC 时间、官方 URL 和响应摘要指纹。待复核差异按正式前值和规范化观察值唯一入库，同一差异重试新增检查回执而不重复新增差异。若后续观察恢复一致，历史差异仍可复核，页面将其标为历史观察；本轮没有人工确认或自动正式目录更新操作。
- `read_failed` 与 `missing_fields` 分开记录，并保留最近成功观察；同来源较新的开始会取代仍在途的旧检查，旧执行不得覆盖新结果；进程中断后可手动重跑。成功比较（包括待核变化）退出 0，读取/字段失败或被取代退出 1。回放适配器只在隔离测试中使用，有测试标记且与实取不能混用同一库；不作为生产 CLI 参数。

### 一次维护复查三个方向

在获准的隔离自托管 n8n 中，按上文配置 `N8N_USER_FOLDER`、回环 broker、Execute Command 节点、`RR_MONITOR_ROOT` 和 `RR_MONITOR_DB`。单独导入[标准目录维护工作流](workflows/standard.json)。导入后为未发布状态，唯一入口是手动触发，工作流没有定时节点。

```bash
n8n import:workflow --input=inbox/workflows/standard.json
n8n execute --id=RadarStandard087 --rawOutput
# 无 n8n 时可直接执行同一批次
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" standard-check --all
```

n8n 的 `Check all publisher directories` 节点在 `stdout` 返回 JSON 汇总。n8n 执行成功表示已生成汇总。三项复查结果以汇总的 `status` 和计数为准。直接使用 CLI 时，全部成功退出 0，有失败退出 1，退出前仍会输出汇总。

| 本轮结果 | 识别方式 |
| --- | --- |
| 全成功 | `status=succeeded`、`succeeded=3`。单项 `baseline`、`unchanged`、`changed` 均表示完成比较，`changed` 仍需复核差异。 |
| 部分失败 | `status=partial_failure`，按 `results` 查失败项的 `source_id`、`state` 和回执。若 `status=failed`，三项均未成功。 |
| 未运行或运行中断 | 尚未触发时没有本轮执行和汇总，来源从未检查时详情显示「未检查」。如果启动失败或执行中断，可能没有完整汇总。按各详情的开始、完成时间和 CLI `status` 核对本轮是否留下个别回执。`check_error` 表示该来源调用抛出异常，汇总无单项回执可确认，需回读详情。 |

从汇总的每项 `detail_path` 打开详情，用 `receipt.started_at`、`receipt.finished_at` 和存在时的 `receipt.raw_sha256` 核对该轮结果。CLI `status` 可按 `latest_attempt.id` 对照汇总的 `receipt.id`。详情只显示各来源最新尝试及最近成功等历史回执，后续复查会推进这些记录。超时项的「本次检查」显示读取失败，「最近成功检查」仍显示上次已存回执。

[三方向维护隔离验收](evidence/issue109-standard-maintenance.md) · [国标隔离验收](evidence/issue87.md) · [益生菌隔离验收](evidence/issue97-bsi-review.md) · [肠菌检测隔离验收](evidence/issue103-bsi-gut-testing-review.md)
