# C06-M2-RETEST-01 预检与正式门禁判定

冻结提交为 `f518e41e74f8e3ac460764e9d6b050e89f2c130f9945d3f7ab5548cb28d3ee9d`。先推送并从 GitHub 回读该版本，随后用该提交的固定入口在当前 Antumi 工作树预检。协议及门限没有因预检结果调整。 [固定提交](https://github.com/bioinfo-truth/research-radar/commit/f518e41e74f8e3ac460764e9d6b050e89f2c130f9945d3f7ab5548cb28d3ee9d) · [冻结协议](../../retest/PROTOCOL.md) · [原始预检](run.json) · [独立判定](verdict.json) · [清理回执](cleanup.json)

| 正式门禁 | 判定与现有证据 | 进入执行的条件 |
| --- | --- | --- |
| 调度墙钟恢复 | **缺证。** 已运行预检，退出 1。当前 Linux x86-64 工作环境没有 Docker CLI 和本地 socket，亦非冻结要求的 ARM64 环境。两窗第 1／2 轮和七窗第 1／2 轮均未启动。正确性与耗时均缺证，无耗时样本或上界。容器、网络及卷零创建，清理不适用。历史墙钟回执只支持单调度器正常停启后能自动完成两个缺窗。它记录首窗认领，经新协议验证的 Temporal 实际首派发与七窗耗时仍缺证。 [历史回执](../wall/wall-proof.json) | 指定现有获准专用 ARM64 环境及预置镜像，按固定提交重新预检。环境需本地 Docker 29.1.3、Compose 2.40.3、至少 4 CPU 和 Docker 可见 4 GiB，以及协议指定的镜像及锁。若只能用不同环境，先决定是否修改适用范围并另行冻结。 |
| PubMed 饱和窗完整性 | **缺证。** 合成机制与契约抽样已留证。本轮在已获准范围内未核实合格参考资产、项目内实际持有人或索引时点。新增在线查询、下载各 0。 [既有探针](../pubmed-live.json) | Han 指定现有冻结资产和实际持有人，授权先读版本和口径元数据，资格成立再给限量清单。 [精确授权及替代路径](../../GATE-PREPARATION.md#pubmed-参考资产) |
| Resend 提供方语义 | **缺证。** 合成接收器回归已有记录。真实供应商场景本轮仅完成授权方案。凭据读取、账户变更、API 调用及发送各 0。 [合成接收器回执](../../../evidence/first/notification-final.json) | Han 单独明确批准一个现有隔离账户、发件身份、官方测试地址和一次五调用预算，含验签、保留与清理。 [精确授权单](../../GATE-PREPARATION.md#resend-单轮沙盒授权) |

预检在 Docker 接触前退出。保留的 `run.json`、`cleanup.json` 和 `verdict.json` 为原始字节。主机环境为 Linux x86-64，控制器 Python 3.14.4。固定入口及复核命令如下。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 research/m2/resilience-gate/real-evidence/retest/run.py preflight \
  --commit f518e41e74f8e3ac460764e9d6b050e89f2c130f9945d3f7ab5548cb28d3ee9d \
  --output /tmp/rr-c06-m2-retest.uoF31JEL
PYTHONDONTWRITEBYTECODE=1 python3 research/m2/resilience-gate/real-evidence/retest/audit.py \
  /tmp/rr-c06-m2-retest.uoF31JEL
```

离线检查包括 M0 采集 9 项通过，三份 Python 源码通过编译语法检查。固定夹具与独立清单比对通过，两档积压分别为 14 页／12 个新增标识和 54 页／42 个。合成样本核对了只认领时首派发不得通过、已观测的门限通过和失败、采样不足、缺工作流终态或错误代次不得判为清空。Docker、Compose、Temporal 和数据库的端到端执行仍待可用专用环境验证。

5 秒首派发、20 秒两窗清空和 60 秒七窗清空是冻结的隔离参考。本轮没有产生可以与它们比较的新墙钟数据。生产目标仍需实际触发日历、停机覆盖期、峰值单窗与多主题并发、提供方限流、故障域和依赖恢复条件。M2 待正式验收，M3 待启动。
