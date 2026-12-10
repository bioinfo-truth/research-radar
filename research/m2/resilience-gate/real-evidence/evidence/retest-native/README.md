# C06-M2-RETEST-01 原生隔离复测

2026-12-09 先发布 [原生冻结提交](https://github.com/bioinfo-truth/research-radar/commit/8dd01eab028577fe7fb6baa738995a2e6ee71b73d3df5335a421ed7a404f5e83)，随后执行独立预检和四个隔离项目。每轮只停启本轮调度进程，PostgreSQL、Temporal、worker 和观察进程保持运行。使用 Linux x86-64 独立网络与进程命名空间。全部数据均为合成。 [冻结协议与复现命令](../../retest/NATIVE-PROTOCOL.md) · [预检回执](preflight/run.json)

## 四轮结果

时间为独立观察上界，显示值向上取整至毫秒。判定按原始单调时钟值计算。

| 试验 | 首派发（≤ 5 秒） | 积压清空（两窗 ≤ 20 秒，七窗 ≤ 60 秒） | 新窗派发／完成（≤ 5／15 秒） | 正确性 | 耗时 | 清理 |
| --- | ---: | ---: | ---: | --- | --- | --- |
| [两窗 1](two-1/verdict.json) | 1.031 秒 | 3.037 秒 | 0.326 秒／1.346 秒 | 通过 | 通过 | 通过 |
| [两窗 2](two-2/verdict.json) | 1.027 秒 | 3.031 秒 | 0.072 秒／1.325 秒 | 通过 | 通过 | 通过 |
| [七窗 1](seven-1/verdict.json) | 1.026 秒 | 8.542 秒 | 0.346 秒／1.352 秒 | 通过 | 通过 | 通过 |
| [七窗 2](seven-2/verdict.json) | 1.031 秒 | 8.808 秒 | 0.357 秒／1.595 秒 | 通过 | 通过 | 通过 |

通过的轮次均对账了自主补窗、零漏窗、零重复、Temporal Workflow ID 与 Run ID 及实际启动／完成、两个来源的游标与代次、重启重放以及项目清理。原始样本是实时观察，逐条判定以离线 `audit.py` 及固定先验清单为准。

## 保留证据和复验

每轮目录包含 `run.json`、`calendar.json`、三份 Temporal 历史、`cleanup.json`、`verdict.json` 和压缩的原始 `trace.jsonl.gz`。解压文件可按 `trace.sha256` 逐字节校验，再用冻结提交的 `audit.py` 重跑。本地进程诊断日志保留于受控运行目录。初次依赖引导缺少 PostgreSQL 的 `btree_gin`，配置依赖后引导通过，两次均回读无进程及试验状态目录残留。引导与冻结前检查均没有计时试验。 [依赖未齐的引导回执](bootstrap/missing-extension/run.json) · [引导通过回执](bootstrap/passed/run.json)

## M2 正式门禁

| 项目 | 判定 | 剩余范围 |
| --- | --- | --- |
| 调度墙钟恢复 | x86-64 原生隔离范围通过 | 本轮是空闲调度进程正常停启与合成双源积压。生产目标仍需实际调度周期、停机覆盖、峰值负载及依赖恢复条件。 |
| PubMed | 通过（产品对账 0/0/0） | 参考侧采用同点交叉证据，产品侧 `inbox` 实跑同集合，见 [产品采集对账](../pubmed-product-2026-12-10/comparison.json)。 |
| 邮件通知 | 移出范围 | 负责人 2026-12-10 决定不使用 Resend，本轮不验收。 |

M2 待两项正式证据齐备，M3 待启动。 [正式门禁准备](../../GATE-PREPARATION.md)
