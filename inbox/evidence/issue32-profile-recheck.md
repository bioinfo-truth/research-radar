# #32 画像排除与固定候选复验

基线为 #31 `6d0f9e0f9e56425ba8ca9c04b58b0288fc39b486593f64256b014cb5287b39bc`。首轮版本 `66ab6c6abe6db22d606e2b94ac6ca4b849a9cf288247369aadf0fb08b162679d` 的结果单独保留。本轮完整提交、工具版本、命令、退出码和原始回执见任务私有目录 `.rr-inbox/issue32/followup/`。[原 Issue](https://github.com/bioinfo-truth/research-radar/issues/32) · [首轮验收](issue32-subscriptions.md)

## ① 有界来源与画像

- 公开期刊使用 Crossref 索引时间检查 UTC 日窗，按来源核对检查、命中、排除、复核、保留和水位。同一闭合窗口重新检查返回 `up_to_date`。首轮 PMID `33985595` 的同窗归因限于获准双课题检查快照，结合本轮回执核对。真实人工操作以使用者回执为准。未收到操作时标为待复核。
- 隔离画像 v1 表达肠道微生态、菌群移植、免疫、代谢，探索空间组学、类器官，排除心血管影像。经 MCP stdio 登记及查看，通过合成公众号日窗让「代谢专题」进入推荐。「心血管影像中的代谢指标」同时保留正向依据和排除依据，推荐命中计数只增加一条。通过正常收件箱 HTTP 页面查看画像、命中和排除明细。升级场景从首轮 schema 18 建出的存量库起步，复验旧正向规则、人工保留和移出、操作历史与水位。
- 真实公众号未检查。真实增量需要已获授权的账号标识、可访问渠道，以及能按完整日窗自动交付导出的供给方。合成导出及研讨会回放覆盖导入和统计。真实账号与常驻运行信息保存在各自授权环境。

## ② 在线优先、卷期与非文献

2026-12-11 UTC 对《Gut》公开目录按在线日 **2025-11-26** 查询，未加主题词。HTTP 200，总数和实收均为 2，响应 SHA-256 `84858a717e15a1840f52f634e5b23a02f1685a3863397cb356bf21544d199c02`。两条 DOI `10.1136/gutjnl-2025-336532`、`10.1136/gutjnl-2025-336715` 的在线日相同。`336532` 的印刷日期精度为 2026-03，卷期为 75(3)。实际订阅入口另按 UTC 索引窗 `[2026-11-24, 2026-11-25)` 对账。当前源记录同时提供两类日期，在线优先到卷期的先后更新采用隔离回放。`336532` 的订阅独有性缺少同窗主题对照，人工结果待复核。[公开历史查询](https://api.crossref.org/journals/0017-5749/works?filter=from-online-pub-date:2025-11-26,until-online-pub-date:2025-11-26&rows=100&select=DOI,title,published-online,published-print,volume,issue) · [Issue 来源记录](https://github.com/bioinfo-truth/research-radar/issues/32#issuecomment-7609153119)

用 `336532` 的公开书目信息构造仅在线和已分卷期两种输入。核对一个 DOI、一个书目、一条推荐，保留 Radar 首次接收写入的时间、首个来源和命中理由，重跑关闭窗不增行。合成公众号活动经原生工作流进入推荐，网页文献统计口径沿用唯一书目。

## ③ 人工决定、两个课题与全文

合成用例从推荐页选入已建课题，验证首次待筛和既有决定保护。获准的 #28 双课题隔离副本用 PMID `42705024` 核验共享书目和全文，经原网页入口复跑选入、移出、恢复、画像重评及窗口重复运行。核对两课题决定、人工操作历史、原 Zotero 绑定与本地全文回放。该 PMID 已有主题发现路径。真实课题配置、库副本和全文均留在获准证据位置。

## ④ 入口、归档与运行边界

- 通过 `python3 -m inbox.monitor_cli --db <隔离库> mcp` 登记并查看画像，通过 `python3 -m inbox --db <隔离库> --offline --tracking-interval-seconds 0 --port 0` 打开网页。[运行说明](../MONITORING.md)
- 在隔离 n8n 2.44.6 导入两份提交内工作流，手动依次跑公众号首窗、缺导出、期刊独立检查及公众号同窗恢复。另用隔离调度器触发两个闭合日窗，临时副本只调整触发间隔。实际窗口、水位、原生执行模式和文件摘要见 `followup/n8n/`。仓库工作流频率为每小时 `:17`（期刊）和 `:37`（公众号），时区 UTC。生产或常驻调度未上线，真实上游尚待接通。
- 从候选提交的任务树运行 `uv run --frozen python -m unittest discover -s tests -v`，再执行下列项目门禁、与 #21 相同的[三个历史归档](issue21-upgrade-2026-12-10.md#审查修复复跑)，及首轮提交到新 schema 的定向复验。分项执行日志、输入来源及结果见 `followup/`，首轮记录仍在原位置。

```bash
test -f inbox/__main__.py && python3 -m unittest discover -v && \
  python3 -m unittest discover -s research/m0/collection -v && git diff --check
```
