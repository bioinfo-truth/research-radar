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
- 已补齐真实 PubMed 宽窗及窄窗样本。真实饱和窗的完整枚举仍需可信快照或可独立对账的获准数据。常驻实现对三条完整性主张只能证明「截断不发布」一项，差异与缺口见[常驻实现核对](PUBMED-IMPLEMENTATION-CHECK.md)。
- 邮件通知已由项目负责人于 2026-12-10 决定移出本轮验收范围；[通知文档核查](NOTIFICATION.md)保留为历史记录，不再要求配置或调用提供方。

完整 M2 门禁仍开放，M3 保持待启动。

## C06 第一轮补证

2026-12-09 从固定基线 `e538b13b8e8db260df7a61b340fba41e053ca53f404972996f919d7eb825e66c` 独立回读实现和原始回执，按 [Issue #7 验收路线](https://github.com/bioinfo-truth/research-radar/issues/7#issuecomment-7517820572)交付评审材料。

| 工作项 | 本轮结果 | 待决策或授权 |
| --- | --- | --- |
| [调度恢复协议草案](SCHEDULER-ACCEPTANCE-DRAFT.md) | 实测与事前门限分列。建议首派发 5 秒，两窗清空 20 秒，代表性七窗清空 60 秒。以独立日历、工作流历史和源水位验收。 | 确认门限、负载、重复数、实际运行周期及适用范围，冻结执行器和输入后复测。 |
| [PubMed 参考集核查与对账](PUBMED-REFERENCE-REVIEW.md) | 现有获准证据没有找到合格参考集。记录候选、CRDT 映射、索引限制和双向差集规则，完整性未知时维持水位与公开结果。 | 确定可比的冻结参考资产及范围。参考资格满足后，另行确认是否批准扩大访问或发起新请求。 |
| [Resend 文档方案](NOTIFICATION.md#第一轮-resend-待批准执行草案)（2026-12-10 移出范围） | 四场景、最多五次发送 API 调用的待批准方案。分别对账请求、提供方消息和模拟投递。 | Han 单独批准账户、发件、接收、凭据、配额和清理范围。 |

### 第一轮验证回执

环境为独立本地工作树、Python 3.14.4、标准库及 Bash。输入为固定提交的公开设计、合成夹具和仓内回执。

| 命令或核查 | 状态和输出 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s research/m0/collection -v` | 已运行，通过 9 项本地测试。请求替身覆盖漂移、截断、限流、事务回滚和水位。 |
| `PYTHONDONTWRITEBYTECODE=1 python3 -`，一次性只读断言 | 已运行，通过。用 ISO UTC 逐事件重算墙钟区间，核对积压日期、尝试、页数、重启摘要和清理。读取六条探针请求回执并核对计数、短页、警告和候选文件摘要，核对两轮合成完整与失败回执。用草案合成批次和 M1 逐窗期望独立复算 14/54 页。 |
| `bash -n research/m2/resilience-gate/run.sh` 与 `bash -n research/m2/resilience-gate/real-evidence/wall-runner.sh` | 已运行，通过语法检查。 |
| `git diff --check`、`git diff --cached --check`、本地 Markdown 链接与固定回执差异检查 | 已运行，通过。新增和修改文件为此目录中文 Markdown。历史证据仍在固定基线。 |
| 正式调度复测、真实 PubMed 枚举及参考差集 | 已运行，见下文各节。 |
| Resend 沙盒 | 已移出本轮范围（2026-12-10），未执行。 |

本轮产物仅为设计与证据核查。M2 正式门禁仍开放，M3 待启动。

## C06 隔离复测与正式门禁准备

调度协议及固定入口已先提交冻结版本。当前环境预检缺少 Docker CLI 和本地 socket，两个档位各两轮均未执行。正确性与耗时均缺证。已获准范围内仍缺可独立对账的 PubMed 冻结参考集，Resend 已形成精确授权单。 [冻结协议](retest/PROTOCOL.md) · [预检回执与三项判定](evidence/retest-preflight/README.md) · [正式门禁授权单](GATE-PREPARATION.md)

## Linux x86-64 原生隔离复测

采用只含回环接口的独立 Linux 网络命名空间，以原生进程运行 PostgreSQL、Temporal 和调度器。两窗和七窗各两轮的正确性、耗时与清理全部通过，首派发观测上界最大 1.031 秒，两窗清空最大 3.037 秒，七窗清空最大 8.808 秒。结果限定于原生隔离环境、正常停启与合成工作量。PubMed 和 Resend 仍缺正式证据。 [原生冻结协议](retest/NATIVE-PROTOCOL.md) · [逐轮原始证据和判定](evidence/retest-native/README.md)

## 常驻实现与 M2 原型的 PubMed 能力核对

对常驻交付 `8f78cd2` 与 M2 原型逐项复核。结论：只有「截断时不发布且不推进水位」在两个实现上都有证据；「分页漂移」只有原型能证明，常驻实现没有 ESearch 分页；「最小窗饱和」两边都不能证明，常驻没有日期拆窗。常驻离线测试 99 项、3 项跳过、0 失败；原型 7 个案例按 `identity_origin` 离线复算 62 项全过，两份历史回执逐字节相同。独立冻结参考集仍缺。2026-12-10 Han 选定 **路径 B**（同点探针批次）并授权执行，正式差集只覆盖 backfill 窗（`[crdt]`）。批次已完成：55 次请求、19,275 个唯一 PMID、六个叶自洽，判定 `self-consistent`；并实测到 `retstart=7000` 触发 deep-offset 限制，叶上限因此降到 6,000。Han 已于 2026-12-10 确认以同点交叉证据代替独立真值。同日完成 U 批采集（33 次查询）并与参考清单逐条对账：漏收 0、多收 0、重复 0，两侧集合摘要相同；其后再用产品入口（`inbox`，`1c32b5c`）在同一父窗实跑 27 次查询，结论相同，两侧为不同代码。 [核对与判定](PUBMED-IMPLEMENTATION-CHECK.md) · [同点探针冻结草案](PUBMED-SAME-POINT-PROBE-PLAN.md) · [U 批对账](PUBMED-U-DIFF-RESULT.md) · [产品采集与对账](PUBMED-PRODUCT-COLLECT-RESULT.md) · [常驻探针回执](evidence/resident-pubmed-probe.json) · [原型真值复算](evidence/pubmed-oracle-check.json)

## 2026-12-10 收尾复核

项目负责人决定 Research Radar 不使用 Resend，邮件通知移出本轮交付与验收范围；历史核查保留，本轮新增的发送脚本与凭据要求已从草稿移除。

在最终提交上复核剩余两项：

- **调度墙钟恢复**：四轮原生隔离复测的判定、冻结提交 `8dd01ea` 与压缩 trace 摘要逐项复核通过。首派发最大 1.031 秒、两窗清空最大 3.037 秒、七窗清空最大 8.808 秒，均低于 5／20／60 秒门限。
- **PubMed 分批采集与对账**：产品入口 `inbox` 在同一父窗实跑 27 次查询，与固定参考清单比较为漏收 0、多收 0、两侧重复 0，集合摘要一致。

复核器具 [recheck_m2.py](recheck_m2.py) 只读仓内回执，不调用提供方；回执见 [final-recheck.json](evidence/final-recheck.json)。
