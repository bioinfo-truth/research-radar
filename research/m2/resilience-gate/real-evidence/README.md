# M2 墙钟、PubMed 与通知补证

补充 [Issue #7](https://github.com/bioinfo-truth/research-radar/issues/7) 的三类证据。原 [M2 协议](../PROTOCOL.md) 和 [固定输入](../protocol.json) 沿用 `74625f8`。本次从 [PR #9](https://github.com/bioinfo-truth/research-radar/pull/9) 的 `6d5009e` 继续，Docker 29.1.3、Compose 2.40.3、PostgreSQL 17.5、Temporal 1.29.7、Python SDK 1.15.0。使用同一套固定镜像和依赖锁。

## 墙钟停机补窗通过隔离实测

在专用 Docker 环境执行。该入口保留原测试脚本默认模式，只切换调度器的时钟来源。控制器预先登记未来三个实际时刻，然后操作容器并读回状态。调度服务自己通过 PostgreSQL 墙钟判断到期，读取持久日历，发现并提交缺窗。Temporal Worker 和 PostgreSQL 在调度服务停机期间持续运行。

```bash
RR_M2_WALL_CLOCK=1 bash research/m2/resilience-gate/run.sh /tmp/rr-m2-wall-clock
```

实测日期 2026-12-08。下表为上海时区（UTC+08:00），[原始调度审计](evidence/wall/wall-proof.json)使用 UTC。逻辑日只用于选择合成书目窗口。

| 逻辑日 | 预定触发 | 实际派发 | 完成 |
| --- | --- | --- | --- |
| `2025-01-05` | 18:50:21.037 | 18:50:21.074 | 18:50:22.202 |
| `2025-01-06` | 18:50:40.037 | 18:50:56.173 | 18:50:57.256 |
| `2025-01-07` | 18:50:54.037 | 18:50:57.262 | 18:50:58.355 |

18:50:22.669 发出停止请求，调度器记录正常退出，18:50:23.407 确认容器已停并读取到退出码 0。18:50:55.294 读回已到期的后两个窗口仍未物化。18:50:55.680 请求启动，18:50:56.167 记录恢复进程启动，只有调度进程创建并派发缺窗。按停止请求和停机确认两端标记估计，停机至恢复进程启动约 **32.8–33.5 秒**。两个缺窗分别在启动后约 **1.1、2.2 秒**完成。时间来自同一 PostgreSQL 墙钟，调度检查间隔为 0.25 秒，耗时四舍五入至 0.1 秒，墙钟未做外部校准。本试验没有正式 RTO。[停机时的持久列表](evidence/wall/outage.json) · [恢复过程](evidence/wall/recovered.json)

三个窗口各派发一次。恢复后再正常重启，持久窗口、尝试、只读导出的摘要相同。墙钟与原模式回归各使用新 Compose 项目，零公开端口且清理通过。原 M2 模式的 13 份语义回执与既有首轮一致。[重启验证](evidence/wall/process-verification.json) · [清理](evidence/wall/cleanup.json) · [原模式回归](evidence/regression-comparison.json)

## PubMed 官方探针证实计数超限与边界短页

六次 ESearch 请求均返回 HTTP 200，每次最多请求 2 个 PMID，实测最短发起间隔约 1.37 秒。主题为书目计量和引文分析，日期字段使用 Create Date `[crdt]`。只保存计数、少量公开标识、状态、警告有无和响应摘要，没有取得全文、摘要或序列。官方 ESearch 文档给出 PubMed 单查询只可检索开头 10,000 条的限制。 [NCBI ESearch 参数和限制](https://www.ncbi.nlm.nih.gov/sites/books/NBK25499/#chapter4.ESearch) · [使用指南](https://www.ncbi.nlm.nih.gov/books/NBK25497/?report=printable) · [实际回执](evidence/pubmed-live.json)

| 探针 | 实际观察 |
| --- | --- |
| 宽窗 `1990/01/01–2025/12/31` | 报告计数 **19,275**。起始页返回 2 个 PMID。 |
| 同宽窗 `retstart=9998, retmax=2` | 报告计数仍为 19,275，只返回 **1 个** PMID，并带警告。回执保存警告标志，未保留警告正文。 |
| 窄窗 A `2025/10/01–2025/10/02` | 报告 **21**，抽查偏移 0 和 2 的两页各返回 2 个，样本无交集，两页报告计数一致。 |
| 窄窗 B `2025/10/03–2025/10/04` 与合并窄窗 | B 报告 **23**，合并报告 **44**，与 A、B 的报告计数之和一致。 |

边界短页是实测限制信号。宽窗完整标识集合、窄窗完整覆盖及跨页索引稳定性仍缺证，报告计数和抽样无法提供这些保证。本次低频探针未使用 API 密钥。复跑时可在本地提供经授权的开发者联系邮箱 `RR_EUTILS_CONTACT_EMAIL`，它不会写入回执。

```bash
python3 research/m2/resilience-gate/real-evidence/pubmed_probe.py /tmp/rr-m2-pubmed-probe.json
```

## 仍待验收

- 已补齐专用环境真实墙钟的调度进程停启证据。生产恢复时限及相关外部依赖联合故障仍未验。
- 已补齐真实 PubMed 宽窗及窄窗样本。真实饱和窗的完整枚举仍需可信快照或可独立对账的获准数据。
- 提供方确认语义和以后可执行的最小沙盒条件见[通知文档核查](NOTIFICATION.md)。真实通知及提供方沙盒仍未执行。

完整 M2 门禁仍开放，M3 保持待启动。
