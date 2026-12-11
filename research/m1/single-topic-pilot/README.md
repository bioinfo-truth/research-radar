# M1 单主题书目采集试点

[M1 验收](https://github.com/bioinfo-truth/research-radar/issues/6)基于待审 [M0 PR #5](https://github.com/bioinfo-truth/research-radar/pull/5) 的 `d45b9dfc8ab8101ae49dd52e767474f5f44c544c2cba1eafaa43387e5da14925`。复核了 M0 证据索引、源码版本清单、B 固定镜像与主矩阵及强杀复验、C 两轮聚合回执和本地 9 项测试、D 复现命令及公开内容边界。正式主矩阵和强杀专项的观察窗分别记录，Europe PMC 默认排序的失败回执保留。复核时 M0 PR 仍开放，`main` 为 `8d27ad11771ca46a545c3a4dce7276152e688d6bf7f9b36565e763effd11b03e`。Temporal 仅作为试点候选。

## 隔离复现

在项目专用 Docker 环境运行。脚本新建隔离 Compose 项目，使用内部网络且无宿主端口发布，退出时按项目标签核对容器、网络、数据卷和构建镜像标签。使用 M0 的镜像摘要、Python 依赖锁与 PostgreSQL schema。测试阶段只处理仓内固定合成书目标识及 PubMed、Europe PMC 形状的响应，无真实 API 访问或通知。合成标识不可用于外部查找。

```bash
bash research/m1/single-topic-pilot/run.sh /tmp/rr-m1-receipts
```

[固定输入](fixture.json)与[独立逐窗期望](expected.json)分开保存。每次复验使用空输出目录和新建 PostgreSQL 库。结果由 `result.json`、`isolation.json` 和 `cleanup.json` 组成。失败时保留本地诊断。首轮导出的联接列名歧义已修正，冷启动偶发的命名空间未就绪改用同队列就绪 Workflow 验证。两次失败和清理分别留有记录。 [导出预检回执](evidence/initial-preflight.json) · [冷启动预检回执](evidence/startup-preflight.json)

## 验收设计

1. 发布不可变配置版本 1，记录其摘要及固定输入摘要。Workflow 按版本采集，导出以 PostgreSQL 的只读可重复读事务执行。
2. 首次插入回溯窗口。复用 M0 C 的响应解析、规范 PMID 映射和防重复规则，以及 M0 D 的源游标、收据、证据和 `record_page` 事务。相同页载荷重复投递以及同一 Temporal ID 重复提交均须记录既有结果。
3. 无变化回溯和增量重跑均保持完整导出不变。受控测试时钟以配置中的一秒 Temporal 持久定时器表示一天进度，活动读固定逻辑截止日。首个增量窗口验证新的可见条目和回看范围内的迟到条目。用 Temporal 事件顺序证明先触发定时器再提交活动。
4. 在后一个增量窗口的 Europe PMC 最终页写完页收据、标识、证据和水位后，于提交前注入失败。该源保留上一页及旧水位，已完成的 PubMed 窗口保留自己的水位，直到两源完整前的公开结果保持不变。复跑从该源的持久标记恢复，完成后逐窗核对来源标识、合并结果、页摘要和证据关联。

## 剩余门禁

受控时钟只覆盖固定逻辑日，恢复由试验驱动。真实停机下自主发现缺窗、PubMed 查询饱和时不漏项或误推进、以及通知接收后响应不确定时的去重和待核实语义，均由 [M2 门禁 #7](https://github.com/bioinfo-truth/research-radar/issues/7)独立验证。M1 的只读导出是数据库事务验收，服务级权限隔离另行验证。M2 通过后才进入 M3。

Temporal 定时器参考 [Python SDK Timers](https://docs.temporal.io/develop/python/workflows/timers)。

## 实测回执

| 测试逻辑窗口 | PubMed 标识 | Europe PMC 标识 | 跨源归并后 | 此窗新增 |
| --- | ---: | ---: | ---: | ---: |
| `[2025-01-01, 2025-01-04)` 回溯 | 3 | 3 | 4 | 4 |
| `[2025-01-03, 2025-01-05)` 定时增量 | 3 | 3 | 4 | 3 |
| `[2025-01-04, 2025-01-06)` 定时增量及恢复 | 3 | 4 | 5 | 3 |

最终导出包含 **10 个唯一标识、12 页、19 条来源观察**，与逐窗期望一致。首个增量新增含一条回看期迟到记录。回溯与增量原样重跑均零新增页，重复 Workflow 提交被拒，同一页重交的收据保持唯一。两个定时 Workflow 均回读到 `TimerFired` 先于活动提交。

Europe PMC 的最后一页在提交前中断，故障时保留第 0 页、`p:2` 和 `2025-01-05` 水位，PubMed 已完成各自的窗口。此时两源尚未完整的窗口未出现在只读结果中。恢复只提交 Europe PMC 的第 1 页，两个源的水位均到 `2025-01-06`。数据库拒绝改写已冻结配置，也拒绝只读事务中的写入。

独立的两次空库成功运行输出一致。最新运行零发布端口，完成后容器、卷、网络和本轮镜像标签均清理。 [运行回执](evidence/run-receipt.json) · [只读导出](evidence/read-only-export.json) · [复现比对](evidence/reproducibility.json) · [隔离](evidence/isolation.json) · [清理](evidence/cleanup.json)
