# #19 独立审查修复复验 · 2026-12-09

独立审查 `b9c7b500-5cef-48be-9bdc-19cf9970b5bf` 对应的暂存差异 SHA-256 为 `87965e4a667f287f54a3554cd81410b706a0795ca91ff474a460d3ae378c7b71`。复验基于 `m1/literature-inbox` 的 `0a822c5c2087a0d844dd4a9930ee13b592f3b8ca2eb807306c41313a06e67c8c`。首轮真实和合成记录保留原样。 [首轮说明](issue19-tracking-2026-12-09.md) · [首轮真源](issue19-live-receipt.json) · [首轮合成](issue19-synthetic-receipt.json) · [#19](https://github.com/bioinfo-truth/research-radar/issues/19) · [#13 种子和候选归档](https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7544251458)

## 审查回归

| 发现 | 隔离回归结果 |
| --- | --- |
| P1 改周期后丢失到期检查 | 2 秒周期在手动任务占用时到期。重开 SQLite，以 86,400 秒启动正式 Worker 入口。先完成手动任务，再按旧计划时间执行一次定期检查。采集开始后变更跟踪标记，已入队的名单和理由保持，下一轮从实际入队起按 86,400 秒计时。重复检查同一时点没有重复轮次。 |
| P2 跨版本新增归属 | v1 引文首入、v2 主题命中，以及 v1 主题首入、v2 引文命中，均可在 v2「所有候选」看到当版路径。两者在 v2 的新增入口和净新增计数均不出现，历史累计按首次来源显示。同版双路命中为一篇并保留两路。迟到的 DOI／PMID 归并保留 v1 首入，v2 原回执的净新增从 2 修正为 1，同时可查原计数。 |
| P2 首次观察被回放时间覆盖 | 用原主题轮次或引文任务的入箱时间恢复显示。合成回放把 14:40 的导入条目复原为 05:37:05 UTC，旧路径缺完成时间的条目显示「未知」，后来重见也保持未知。新主题候选和新引文候选分别核对实际轮次或查询组的完成时间，发表字段独立显示。 |
| P2 旧版添加并跟踪种子 | 离线本地 HTTP 先取 v1 表单，再由另一请求写入 v2。提交 v1 表单收到 HTTP 400 并提示刷新，v2 名单和跟踪标记与提交前相同。读取 v2 表单后可正常保存，队列冻结新种子及跟踪理由。 |

四项用例在修复前均失败，完成修复后合成用例 12/12 通过。[四项合成复验记录](issue19-review-fix-synthetic-receipt.json)保留失败用例名、新用例的回执和版本指纹。完整前后运行日志及合成回执留在本地 `.rr-inbox/issue-19/`，前缀分别为 `review-fix-before-synthetic`、`review-fix-final-synthetic`。

## 真实定时复跑

Linux x86_64，Python 3.14.4，SQLite 3.46.1。按首轮说明从 [#17 冻结回放库](issue17-triage-2026-12-09.md)复制独立 SQLite 库，输入 SHA-256 为 `fa72c921e611cd3f1dd14f45b277e8740e07ff15eadb9db4e4fdb71cc1f74096`，登记的两份原始输入哈希与[冻结记录](issue17-audit-freeze.json)一致。副本迁移 v3 → v4，之后用同样的公开试用课题和种子创建主题 v3。基线仍为 62 篇主题候选、105 篇手动引文候选，按归并身份合计 167 篇。采用 [trial.py](../trial.py) 中归档的三篇种子及跟踪理由。

计时器启动于 `2026-12-09T15:30:49.321978+00:00`，2 秒计划时间为 `2026-12-09T15:30:51.326+00:00`。执行从 `2026-12-09T15:30:51.336Z` 到 `2026-12-09T15:32:03.946Z`，耗时 72.610 秒。六组各一页，采回 2 条，归并候选 2 篇，均已入过箱，本轮净新增 0。[本轮真源原始回执](issue19-review-fix-live-receipt.json)

| 种子 PMID | 来源 | 完成时间 UTC（2026-12-09） | 报告／采回 | 覆盖 |
| --- | --- | --- | --- | --- |
| 42860401 | Europe PMC | 15:31:07 | 0／0 | 完整空结果 |
| 42860401 | OpenAlex | 15:31:08 | 2／2 | 完成 |
| 43034047 | Europe PMC | 15:31:32 | 0／0 | 完整空结果 |
| 43034047 | OpenAlex | 15:31:33 | 0／0 | 完整空结果 |
| 43109530 | Europe PMC | 15:32:03 | 0／0 | 完整空结果 |
| 43109530 | OpenAlex | 15:32:03 | 0／0 | 完整空结果 |

SQL 核对 167 篇、2 次原主题检索及 124 条原主题路径，引文路径由 366 增至 368。62 篇主题候选的原主题轮次均支持首次观察时间 `2026-12-09 05:37:05 UTC`，并在历史页面核对 PMID 42728835。两篇重见引文的首次观察仍为 `2026-12-09 11:05:36 UTC`（原引文查询组完成）。`integrity_check` 为 `ok`，`foreign_key_check` 无结果。

另复制冻结前的 #13 原 PMID 库，输入 SHA-256 为 `f90d15878fb843710dfe0731b56863de386c6f9442fa6e49f98413fe2cac6ed5`。该副本从旧版 v0 升到 v4，保留 62 篇、124 条路径和原阅读决定（待筛 60、收录 1、略过 1），62 篇的首次观察与回放库一致。旧库缺少新增归属标记的候选可在「所有候选」查看。离线服务四个入口均为 HTTP 200，真源副本当前候选 2，两个当前新增入口均为 0，历史累计 167。空库试用入口也成功初始化三篇种子，离线取页前后运行、时钟和种子记录一致。

## 版本与命令

同时覆盖调度、页面和真源客户端的运行代码 SHA-256 为 `0d5c17533d1cc0a550d673b6b46e8e6c0000c0a50b72a766265624a655a19951`。按下列顺序连接文件核对。沿用[首轮复现](issue19-tracking-2026-12-09.md)的只读复制和主题初始化步骤，以新路径 `RR19_DB=.rr-inbox/issue-19/review-fix-live.sqlite3` 代入。

```bash
cat inbox/store.py inbox/trial.py inbox/worker.py inbox/web.py inbox/__main__.py inbox/citations.py | sha256sum
env -u RR_EPMC_ENRICH timeout 600s python3 -m inbox.trial --db "$RR19_DB" --track-once --tracking-interval-seconds 2 \
  > .rr-inbox/issue-19/review-fix-live-receipt.json 2> .rr-inbox/issue-19/review-fix-live-stderr.log
python3 -m inbox --db "$RR19_DB" --offline --port 0
python3 -m inbox.trial --db .rr-inbox/issue-19/review-fix-seed-only.sqlite3
python3 -m inbox --db .rr-inbox/issue-19/review-fix-seed-only.sqlite3 --offline --port 0
python3 -m inbox.test_tracking --receipt .rr-inbox/issue-19/review-fix-final-synthetic.json
python3 -m unittest discover -v
python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --cached --check
```

收件箱 47/47、M0 9/9，编译和暂存差异检查通过。真源命令退出码 0，标准错误为空。实库、逐项断言、离线请求脚本和运行日志留在本地 `.rr-inbox/issue-19/`。

覆盖范围以 Europe PMC 和 OpenAlex 本轮报告数为准。真实复跑使用 2 秒，86,400 秒间隔由合成时钟验证。来源失败、截断及真实零新增以外的分支由固定样例验收。M1 Compose 未运行，环境无 Docker。本轮网络采集限 Europe PMC 和 OpenAlex。
