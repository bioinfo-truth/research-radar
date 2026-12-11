# #28 多主题收件箱验收索引

以已上线的 M1 与 #26 提交 `8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8` 为产品起点，接入固定 `main@69d9f2178f37d15daa9460a68a1584467935e98d0816a10e54c2b501be41ba63`。M2 仅以 `cherry-pick -x` 应用 `1c32b5c9ad0b853c1beecbcdae59b3ccb94c783d7722364663f8ec864b26813f` 的三个收件箱文件。19,275 条及零集合差异是 M2 历史验收。M3 使用 10,000 条合成窗口和真实一日窗口。拆窗修复另有父窗缺口、重叠与多层拆分的合成回归。 [#28](https://github.com/bioinfo-truth/research-radar/issues/28) · [M2 验收](https://github.com/bioinfo-truth/research-radar/issues/7#issuecomment-7593145959)

## 真实隔离副本

2026-12-10 UTC，Linux x86_64、Python 3.14.4、SQLite 3.46.1。副本权限为 0600，关闭自动轮询。A 继承菌群移植与 IBD 配置。B 聚焦直接建立、比较或评估 FMT 供受体匹配或供者选择的模型、算法与评估。检索命中作为待筛候选。两主题的实际检索式、纳排口径、请求摘要和轮次编号见获准目录中的 `issue28-pubmed-receipt.json`。

| 项目 | 实际结果 | 原始证据索引 |
| --- | --- | --- |
| 迁移 | 首轮 schema 6 → 7。保留原 A 的 65 篇书目及对应主题关联、人工状态、3 轮 PubMed 历史、1 个水位和 1 条 Zotero 绑定。逐行对账及 SQLite 完整性检查通过。修复候选升级至 schema 8，引文在途任务按主题独立。 | `issue28-m3-upgrade.json`、`zotero-final/receipt.json` |
| 闭合日 `[2026-12-09, 2026-12-10)` | 18:31 UTC，显式窗口 A 采回 2、新增 1，水位维持 12-10。B 采回 1、新增 1，水位由未建立到 12-10。以首轮响应同窗重放，各主题新增 0，原决定保留。 | `issue28-pubmed-receipt.json` |
| 常规 PubMed 增量复验 | 在副本预置 12-09 水位及一日起始边界，沿用真实检索式，以 UTC 系统日期由常规入口计算上述闭合窗。A、B 各实际请求一次检索和一次书目接口，分别采回 2、1 篇，各新增 1 篇，水位均从 12-09 推进至 12-10。原 A 水位已覆盖该日，在原设置下正确跳过。 | `pubmed-default-final.json` |
| 当日部分观察 | `[2026-12-10, 2026-12-11)` 在 18:31 UTC 首次尝试时，客户端将有效空结果的附带字段判为失败。窄范围修正后，18:38 UTC 两主题均成功返回 0 条。两轮观察均无入库及水位推进。观察覆盖至实际查询时刻。 | `issue28-partial-diagnostics.json`、`issue28-partial-recheck.json` |
| 真实 Zotero | 旧 A 的既有条目与 PDF 经原入口只读打开，HTTP 200，原绑定保持。该论文研究临床疗效与事后定植相关性，在 B 纳排范围外。 | `issue28-zotero-receipt.json`、[PubMed 43034047](https://pubmed.ncbi.nlm.nih.gov/43034047/) |
| 已知真实交集初验 | 两轮真实增量自然交集为 0。另用 PMID 36472435 的公开书目，在独立副本增加 1 篇全局书目和 A/B 各 1 条关联。A 收录与 B 排除共存，B 恢复后 A 的状态及公开入口仍可查。补充只读核查未确认该篇的正式 Zotero 条目，另两篇分别缺少附件或无法读取 PDF 字节。 | `issue28-cross-sample-receipt.json`、`issue28-cross-authorized-followup.md`、[公开全文](https://pmc.ncbi.nlm.nih.gov/articles/PMC9927247/) |
| 正式 Zotero 交集补验 | 修复版复验通过 PMID 42705024 的已知交集显式回放。全局净增 1 篇，A/B 各净增 1 条关联，共用同一正式 Zotero 条目及唯一全文绑定。A 收录与 B 排除同时成立，B 恢复待筛后 A 仍收录。排除和恢复两个阶段，A/B 明细共四次实读正式 PDF，均为 HTTP 200、15 页，与授权参考 SHA-256 一致。旧 A 逐行对账及原全文入口通过，旧 PDF 字节未重读。 | 原 `targeted-receipt.md`、本轮 `zotero-final/receipt.json`、[PubMed 42705024](https://pubmed.ncbi.nlm.nih.gov/42705024/) |

## 合成回归

- `python3 -m unittest -v inbox.test_topics` 覆盖并发入队及筛选、提交故障回滚、单主题失败与另一主题零新增成功、水位隔离、进程在首批提交后退出并恢复、同窗重放及迟到标识归并。
- `python3 -m unittest -v inbox.test_inbox` 覆盖父窗 6,001 与子窗并集 6,000、总数相同但子窗并集缺少父窗首屏已观察到的 PMID，以及嵌套父窗首屏的编号缺失、重复和条数不符。隔离合成库经 worker 记录失败原因，未建立快照、入库或推进主题水位。修正响应后重试，合法跨窗重叠只入库一次。保留叶窗重复、计数漂移、不可拆单日及有效空结果覆盖。
- 每层拆窗核对父窗报告计数和已观察的首屏编号，trace 保留请求窗口、偏移、计数、返回条数和响应哈希。首屏之外未直接观察到的父窗编号由子窗提供，因此这一核对无法发现只涉及首屏之外且总数保持不变的替换。父窗请求仍限首屏。
- `python3 -m unittest -v inbox.test_tracking` 覆盖旧 `--collect` 和 `--track-once` 在 B 的手动引文或计划引文及 PubMed 已排队时完成 A 的任务，验证 B 的任务及定时状态保持，以及旧 schema 的在途引文迁移。
- `python3 -m unittest -v inbox.test_zotero.ZoteroTest.test_topic_decisions_and_retriage_share_the_same_read_only_binding` 验证一份书目、一条只读 Zotero 绑定、两个筛选决定及同一个 PDF 入口。测试服务只接收到 GET。
- Chrome 155 在合成库通过桌面点击与移动布局检查。全局 3 篇，A、B 各 2 条关联。两主题本期新增、待筛、收录、垃圾箱、关联数逐项对应明细，最近成功检查指向对应轮次。B 恢复后 A 仍收录。 [运行入口](../README.md)
