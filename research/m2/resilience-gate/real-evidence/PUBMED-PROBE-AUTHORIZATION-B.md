# PubMed 同点探针开始授权（路径 B）

- **授权人**：Han
- **授权时间**：2026-12-10，本会话内明确回复「授权」
- **授权范围**：[同点探针冻结草案](PUBMED-SAME-POINT-PROBE-PLAN.md) 定义的单一父窗、单一查询批次
- **请求预算**：64 次 ESearch，串行，发起间隔 ≥1.25 秒，单响应 ≤64 KiB，整批 ≤15 分钟
- **执行方**：本会话代理（lead）
- **执行主机**：dr-who-server，Linux x86-64，Python 3.14.4
- **发起时刻**：本文件与执行器提交后立即执行；首次与末次请求的 UTC 时刻写入 `summary.started_utc` / `finished_utc`
- **边界**：只读 ESearch，不使用 API 密钥，不写任何水位，不发布结果，不发通知，不改常驻服务；任一停止规则触发即停并保留原始回执
- **执行器具**：[`pubmed_same_point_probe.py`](pubmed_same_point_probe.py)，本文件 SHA-256 写入回执的 `authorization_sha256`

## 这份授权不包含什么

- 不包含独立真值：B 与生产同读实时索引，回执只能记 `self-consistent`，不能记 `passed`。
- 不包含对增量窗（`[crdt] OR [mdat]`）的覆盖：正式差集只做 backfill 窗，已单独定案。
- 不包含 A 路径：年度基线快照导出未启动。
