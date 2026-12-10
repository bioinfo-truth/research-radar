# M2 稳健性门禁的隔离验收

先在 `74625f8` 固定 [验收协议](PROTOCOL.md)、[版本和合成期望](protocol.json)，再执行两轮新 Compose 项目。基线来自仍开放的 [M1 草稿 #8](https://github.com/bioinfo-truth/research-radar/pull/8) 与 [M0 待审 #5](https://github.com/bioinfo-truth/research-radar/pull/5)。合成实验使用固定 PostgreSQL 17.5、Temporal Server 1.29.7、Python SDK 1.15.0 与 M0 的依赖锁。

## 复跑

在专用 Docker 环境运行两次。两轮需分别选空目录，各自创建内部网络、空数据库和临时构建标签。脚本退出时核验项目资源已清理。异常时诊断只留本地输出目录。`compare.py` 比较不含临时时间戳的语义回执，单列就绪尝试次数等隔离元数据。

```bash
bash research/m2/resilience-gate/run.sh /tmp/rr-m2-first
bash research/m2/resilience-gate/run.sh /tmp/rr-m2-second
python3 research/m2/resilience-gate/compare.py /tmp/rr-m2-first /tmp/rr-m2-second
```

## 验证边界

- 独立的调度服务从持久 `through_day` 和窗口表补齐缺口。控制器初始化历史回溯，此后的控制操作是改变测试日历、实际停启服务和读取回执。补窗提交、重试和 Workflow ID 来自调度服务本身。分页中的数据库事务验证复用 M1，测试只触及专有 Compose 中的服务。
- PubMed 夹具按官方 ESearch 截取上限及 Create Date 范围返回合成响应。半开日期窗在 `term` 中转换为两端包含的 `[crdt]` 范围。持久化结果和父水位同事务提交。稳定快照只有在模拟器内可知，真实索引的迟到和变动需要额外证据。 [ESearch 参数](https://www.ncbi.nlm.nih.gov/books/NBK25499/#chapter4.ESearch) · [PubMed 日期字段](https://pubmed.ncbi.nlm.nih.gov/help/#searching-by-date)
- 通知试验实际建立内部 HTTP 请求。隔离接收器在提交副作用后关闭连接，或在接受前返回明确拒绝。发送端只使用自己收到的响应确认交付。接收台账单独用来验收逻辑副作用。支持幂等键和明确拒绝的判断限定于这份模拟契约。

正式阶段判定以 [M2 Issue #7](https://github.com/bioinfo-truth/research-radar/issues/7) 为准。实验范围外的生产时钟、真实 PubMed 饱和查询和外部通知提供方证据独立登记。M2 未达到的门禁不用于启动 M3。

## 逐项判定

| 项目 | 判定 | 实测结果或待补证据 |
| --- | --- | --- |
| 调度停启与自主补窗 | PASS · 隔离实测 | 停机期间 `01-07`、`01-08` 未物化。重启后调度服务自行发现两窗，先续跑 `01-06` 的 Europe PMC 持久页标记，随后完成所有到期窗。四窗尝试为 `1 / 2 / 1 / 1`。两源水位都到逻辑 `01-08`。随后两次真实停启没有增加业务尝试或改变导出。 [停机](evidence/first/outage.json) · [恢复](evidence/first/recovery.json) · [二次重启](evidence/first/restart-4.json) |
| PubMed 分窗与页完整性 | PASS · 契约夹具 | 合成父窗达到报告上限，拆为两个连续且不重叠的叶窗，独立标识真值为 10,001。最小窗饱和、恰达上限、计数漂移、页截断、跨窗重复、提交前异常共六个负例，均未推进父水位。成功的重复执行保持标识和水位不变。 [页对账与审计](evidence/first/pubmed.json) |
| 通知接受、拒绝与回执 | PASS · 隔离 HTTP | 四种组合均对账。明确拒绝的两种接收器均安全重试。接受后丢失响应时，支持幂等键的接收器重启后用原键确认，两次尝试只有一次副作用。缺少幂等能力时，发送端在一次尝试后保持 `pending_confirmation`。测试接收日志显示已接受，发送端仍无确认。 [首轮](evidence/first/notification-first.json) · [终态和审计](evidence/first/notification-final.json) |
| 原子提交、审计和清理 | PASS · 隔离实测 | 注入提交前异常后结果和父水位同时回滚，随后重跑仅提交一次。只读导出和冻结配置拒绝写入。两轮空库的 13 份语义回执一致，容器、卷、网络和本轮镜像标签均已清理。 [写入防护](evidence/first/guards.json) · [比较](evidence/comparison.json) · [首次清理](evidence/first/cleanup.json) · [第二次清理](evidence/second/cleanup.json) |
| 真实时钟及生产恢复时限 | 缺证 | 已实测专有调度进程停启。可在获准预生产环境用真实时钟跨越到期窗口，独立记录中断、恢复、积压和逐窗对账，用经确认的门限验收。 |
| 真实 PubMed 饱和窗与索引稳定性 | 缺证 | 本次官方 API 请求为零。需源方快照或可独立核对的批准样本，比较拆窗并集、跨页变动及迟到索引。一次小量普通请求只能核对接口行为。 |
| 实际通知提供方与不确定响应 | 缺证 | 需要在获准测试接收端确认提供方的幂等键生命周期、查询确认的方式以及丢失响应时的可知状态。无法核实实际送达时保留待确认。 |

两轮原始语义回执分别归档于 [first](evidence/first) 和 [second](evidence/second)。未发现不符合本协议的隔离用例。完整 M2 门禁仍缺真实服务证据，M3 保持待启动。

后续在同一草稿 PR 补充了隔离环境实际墙钟补窗、PubMed 官方小样本及提供方文档核查。原矩阵、验收定义和回执沿用。生产 RTO、真实饱和窗完整性及提供方沙盒仍需独立验收。[实证增补与复现](real-evidence/README.md)
