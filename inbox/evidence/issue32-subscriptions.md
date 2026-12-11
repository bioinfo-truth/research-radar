# #32 期刊与公众号推荐验收

候选基线为 #31 的合并提交 `6d0f9e0f9e56425ba8ca9c04b58b0288fc39b486593f64256b014cb5287b39bc`。[原 Issue](https://github.com/bioinfo-truth/research-radar/issues/32) · [运行入口](../MONITORING.md)

## ① 真实来源

2026-12-11 UTC，通过 MCP stdio 登记跨课题画像 v1 和三份公开期刊订阅。画像覆盖菌群移植、炎症性肠病与供者相关主题。按下表的同一个闭合索引窗读取 Crossref，成功时推进各自水位。索引窗统计包括历史论文重新索引。命中由画像规则计算，人工结果均待复核。

| 来源 | UTC 窗口 | 状态 | 检查 | 命中 | 人工复核 | 保留 |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Gastroenterology，0016-5085 | [2026-12-09, 2026-12-10) | 成功 | 264 | 1 | 0 | 0 |
| Gut，0017-5749 | [2026-12-09, 2026-12-10) | 成功 | 220 | 7 | 0 | 0 |
| Microbiome，2049-2618 | [2026-12-09, 2026-12-10) | 成功 | 132 | 6 | 0 | 0 |
| 真实公众号 | 同目标窗 | 未检查。缺指定账号及授权的完整日窗导出或供给方 | — | — | — | — |

Microbiome 的 DOI `10.1186/s40168-021-01060-7` 在订阅回执中命中。以 DOI 和 PMID 33985595 对照 #28 获准的同期双课题成功检查快照与全文对照快照，两个快照中匹配书目均为 0。该证据支持在这两次主题检查的观察范围内仅由订阅发现。它是历史论文的索引更新，人工决定仍待复核。 [公开书目](https://pubmed.ncbi.nlm.nih.gov/33985595/) · [双课题观察](issue28-topics.md#真实隔离副本)

本轮真实来源没有记录到成功零命中，也没有取得同 DOI 在线优先与卷期更新的真实配对快照。成功零命中、来源失败及恢复在隔离环境另行验证。

## ② 元数据更新和非文献统计

固定合成测试将同 DOI 依次作为在线优先和卷期更新发布，更新缺题名及在线时间时保留原字段；结果为一个书目和一条推荐，补齐卷期，保留首次发现时间、来源、理由及人工保留。获准导出格式的合成公众号活动在推荐中展示，页面全局书目总数保持 1。

## ③ 双课题决定和全文

将 #28 获准双课题隔离副本备份、升级并对账。PMID 42705024 只用于共享书目对照。在回环 Web 中将 B 设为略过，经相关推荐分别选入 A、B，保留 A 收录与 B 略过。移出、恢复、画像重评为 v2、同窗重复与下一窗回放后，原书目总数、两课题决定、共享绑定及操作历史对账通过。两阶段从 A/B 各读一次原历史附件，总计四次 HTTP 200，15 页，SHA-256 与 #28 授权参考相同。使用获准留存字节和只读 Zotero 接口回放。首次关联待筛在独立合成用例核对。Chrome 155 打开隔离推荐页，实际 POST 与回读由回环 HTTP 检查完成。

## ④ 运行与复验

- MCP 实际走 stdio 初始化、列举、登记、更新、读回执。浏览器/HTTP 核对首页入口、推荐、公众号、期刊、审计、课题与原全文路由。
- n8n 2.44.6 与 Node.js 24.22.1 实际导入两份独立工作流。期刊手动执行公开来源，公众号手动执行合成导出。公众号缺下一窗时工作流失败，补同窗完整空导出后成功零命中。失败前后回读水位和窗口。
- 合成验收覆盖旧表向新 schema 迁移、提交事务回滚、进程中止、同窗重试、重复记录、来源及画像并发更新、旧表单拒绝、身份别名归并和重评前未命中记录。复跑 `python3 -m unittest discover -s tests -v`。历史回归沿用[三个固定归档](issue21-upgrade-2026-12-10.md#审查修复复跑)。
- 开发证据保存在任务树私有目录 `.rr-inbox/issue32/`。其中 `live/` 保存真实原始回执与同期主题对照，`replay/` 保存升级、HTTP、Chrome 与 PDF 回放，`n8n/` 保存导入、执行、故障、重试及状态，根目录与 `archives/` 保存原样和补验日志。真实配置、 SQLite 副本和附件保留于授权目录。
- #32 常驻服务与真实公众号轮询未启用。真实人工复核、真实公众号日窗和真实同篇在线优先到卷期更新仍待对应证据。

### 历史库与同版表单回归

Schema 22 升级从成功检查回执恢复 schema 18、19 及过渡 schema 20 的历史判断，也重新核对 schema 21 由旧回执推断的首命中。来源水位逐窗提交，即使时间戳同秒也按该来源的成功窗口顺序定位。若建画像时的重评也可能产生同一首命中，或缺少可归因的成功窗口，首命中快照留空。原生记录的快照不变。同一来源条目的历史题名和摘要按检查时的合并规则还原。来源名通过回执或一致的修订版本核对，历史名称缺失时显示来源 ID。

每次观测的 DOI、PMID 以该原窗回执为证据。来源条目关联推荐时会带入整个观测历史，故已知标识有矛盾的来源条目保留在来源评估和原窗回执中。画像重评或之后采集得到的兼容标识不能用来替代旧观测的标识。标识一致的跨来源条目可归并，书目、已建立的决定与人工操作保留。

网页操作提交时核对该推荐在当前画像下的判断快照、画像版本和人工记录版本。同版改题导致判断变化时，旧表单返回 HTTP 400。刷新后的表单可提交明确选择的人工操作，课题决定仍由课题操作管理。

从仓库根目录复验，测试使用合成 SQLite、副本升级、MCP stdio 和回环 HTTP。

```bash
python3 -m unittest -v \
  tests.test_monitor.MonitorTest.test_upgrade_recovers_earliest_source_and_keeps_first_match_separate \
  tests.test_monitor.MonitorTest.test_upgrade_first_match_uses_serial_windows_and_profile_causality \
  tests.test_monitor.MonitorTest.test_profile_reevaluation_preserves_conflicting_source_observations \
  tests.test_monitor.MonitorTest.test_upgrade_recovers_overwritten_same_version_assessments \
  tests.test_monitor.MonitorTest.test_same_profile_form_rejects_changed_assessment_after_selection \
  tests.test_monitor.MonitorTest.test_recommendation_response_uses_one_snapshot_and_rejects_stale_form
```

## 首命中因果与冲突决定隔离复验

固定起点 `1031d495ece4a8be47415288bec4da1b4429896fbbc35d1bfa2edee9aa35746b`。按独立审查的两个反例，在同一候选上核对以下项目。命令、原始失败、分项退出码、完整候选 SHA 及产物摘要保存在任务私有目录 `.rr-inbox/issue32/final-<候选 SHA>/delivery.json`。

| 原验收 | 本轮复验依据及边界 |
| --- | --- |
| ① 画像与有界来源 | Schema 19 的跨秒重评、后窗才首次命中、同秒连续成功窗、首次接收即命中、混合身份和缺失输入共用一组对照。按持久水位和成功回执恢复先后，核对首次接收、首次命中题名、来源和窗归因；缺证据时保留未知。核对迁移、MCP stdio 和回环网页。三刊沿用 [2026-12-09, 2026-12-10) UTC 冻结输入复验，共检查 616 条、命中 14 条、人工复核和保留均为 0。PMID 33985595 在同期两个课题的对照中为订阅独有，待复核。真实公众号缺获准账号和完整窗导出渠道。 |
| ② 卷期和非文献 | 基于已冻结的公开书目重放在线优先、仅增卷号和卷期出版，核对首次来源及命中依据。真实来源同时提供在线及出版字段。用合成公众号活动检查推荐与文献统计隔离。 |
| ③ 课题决定和共享全文 | 合成矩阵覆盖首窗命中与未命中、既有人工决定有无、正常同 DOI 归并，以及冲突后修正。读取原始窗口、独立回执、推荐和共享书目。PMID 42705024 由获准双课题副本和只读 Zotero 回放核对原决定、选入、移出、恢复、重评与四次全文读取。 |
| ④ 运行和证据 | 复验原生 n8n 的接收、计数、并发失败和同窗续跑，以及既有 MCP 和网页入口。执行 UV、项目门禁及三份固定历史归档。真实人工复核与生产上线尚未发生。 |

`tests.test_monitor.MonitorTest.test_upgrade_first_match_uses_serial_windows_and_profile_causality` 和 `test_conflicting_matched_source_never_borrows_decisions_or_marks_shared_work` 是两条聚焦入口。相关旧版通过固定提交导出到隔离目录，可使用同一测试矩阵及按 Schema 18–22 精确写入版本构造的旧库复验。三份历史归档沿用 [#21 固定输入](issue21-upgrade-2026-12-10.md#审查修复复跑)。已落盘的历史书目状态原样保留，后续冲突来源观察留在来源历史和原始回执。

### 旧回执缺字段复验

固定输入 `2e4aecf220b605e8a8b6e28db2f7aac7438594da292c4b4da6c04e59f630036b`。Schema 19 用两窗接收题名及摘要，保存排除归档条目的 v2 画像时有 0 条推荐，第三窗更新后才首次命中。仅移除第二窗回执的题名或摘要时，旧迁移仍通过对账，MCP 和网页误报画像重评。Schema 24 重新核对包括 Schema 23 已推断的历史。完整组在同秒和跨秒均指向第三窗，缺字段组仍展示已保存的首次接收、发现时间、命中理由、画像版本与人工记录，缺少证据的历史字段和触发途径留为未知。

明确的空字符串按旧合并规则沿用可证的前值。缺字段后的空字符串无法补齐中间失去的证据。后续显式的新值及同窗实际评估快照可以恢复相应字段。原始回执与人工操作逐行对账。使用合成数据、本地 MCP stdio 和回环 HTTP，命令和新旧产物摘要见本轮私有交付清单。

```bash
python3 -m unittest -v \
  tests.test_monitor.MonitorTest.test_upgrade_does_not_carry_fields_across_incomplete_receipts \
  tests.test_monitor.MonitorTest.test_upgrade_uses_explicit_values_or_captured_inputs_after_a_gap
```
