# #19 定期前向引文验收

本次从 `m1/literature-inbox` 的 `0a822c5c2087a0d844dd4a9930ee13b592f3b8ca2eb807306c41313a06e67c8c` 开发。试用环境为本机 Linux x86_64、Python 3.14.4、SQLite 3.46.1。真实试用与合成故障用例分别在独立 SQLite 库运行。 [#19](https://github.com/bioinfo-truth/research-radar/issues/19) · [#13 候选与种子归档](https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7544251458)

## 真实定时试用

起始库是 [#17 冻结回放库](issue17-triage-2026-12-09.md)的 SQLite 副本，输入库 SHA-256 为 `fa72c921e611cd3f1dd14f45b277e8740e07ff15eadb9db4e4fdb71cc1f74096`。库内登记的原始输入哈希与 [#17 冻结记录](issue17-audit-freeze.json)一致。实际导入了 62 篇原主题检索候选、105 篇原一层引文候选。两路按现有归并身份无交集，总计 167 篇，含 124 条主题路径和 366 条引文路径。主题数按 `discovery` 中不同 `work_id` 计，引文数按 `citation_path` 中不同 `work_id` 计，合计按 `work` 行数计。原路径和筛选记录留在副本中。

在该副本新建 v3，使用 [trial.py](../trial.py) 的公开试用主题和 42860401、43034047、43109530 三篇种子及跟踪理由，保持 v1、v2 的原路径。真实运行只访问 Europe PMC 和 OpenAlex，沿用现有客户端的默认请求设置。实际间隔设为 2 秒，日常默认 86,400 秒。覆盖以每组来源报告数与采回的不同来源标识数核对。主题窗口用于标注发表日期。

v3 第 3 轮的计时器启动于 `2026-12-09T15:17:46.235063+00:00`，计划时间为 `2026-12-09T15:17:48.244+00:00`。实际执行从 `2026-12-09T15:17:48.248Z` 到 `2026-12-09T15:20:06.382Z`，耗时 138.134 秒。六组覆盖均完成，采回与去重候选均为 2，净新增 0。 [真源原始回执](issue19-live-receipt.json)

| 种子 PMID | 来源 | 完成时间 UTC | 报告 / 采回 | 覆盖 |
| --- | --- | --- | --- | --- |
| 42860401 | Europe PMC | 2026-12-09 15:18:03 | 0 / 0 | 完整空结果 |
| 42860401 | OpenAlex | 2026-12-09 15:18:04 | 2 / 2 | 完成 |
| 43034047 | Europe PMC | 2026-12-09 15:19:40 | 0 / 0 | 完整空结果 |
| 43034047 | OpenAlex | 2026-12-09 15:19:41 | 0 / 0 | 完整空结果 |
| 43109530 | Europe PMC | 2026-12-09 15:20:05 | 0 / 0 | 完整空结果 |
| 43109530 | OpenAlex | 2026-12-09 15:20:06 | 0 / 0 | 完整空结果 |

每组一页。两条既有文献分别为 [10.61164/cnjn8x96](https://doi.org/10.61164/cnjn8x96) 和 [10.3389/fimmu.2026.1976514](https://doi.org/10.3389/fimmu.2026.1976514)。运行后仍有 167 篇，原主题运行仍为 2 次、124 条主题路径，引文路径增至 368 条。SQLite `integrity_check` 为 `ok`，`foreign_key_check` 空。完成覆盖指这两家来源在当轮声明的结果范围。

## 复现环境

在任务根目录设置 `RR19_FROZEN` 为已有 #17 冻结回放库路径。冻结库留在本地试用环境。以下命令从只读快照初始化独立试用库，需使用尚未创建的数据库路径。可省去快照复制直接用试用入口验证三篇种子和定时执行，此时基线候选数为零。

```bash
export RR19_DB=.rr-inbox/issue-19/repro.sqlite3
mkdir -p .rr-inbox/issue-19
python3 - <<'PY'
from os import environ
from pathlib import Path

from inbox.store import Store
from inbox.trial import TRIAL_TOPIC, load
from inbox.triage_trial import copy_snapshot, snapshot_digest

source = Path(environ["RR19_FROZEN"]).resolve()
target = Path(environ["RR19_DB"]).resolve()
assert not target.exists()
assert snapshot_digest(source) == "fa72c921e611cd3f1dd14f45b277e8740e07ff15eadb9db4e4fdb71cc1f74096"
copy_snapshot(source, target)
store = Store(target)
store.save(TRIAL_TOPIC, expected_version=2)
assert len(load(store)[1]) == 3
PY
timeout 600s python3 -m inbox.trial --db "$RR19_DB" --track-once --tracking-interval-seconds 2 \
  > .rr-inbox/issue-19/repro-live.json
python3 -m inbox --db "$RR19_DB" --offline
```

在 [收件箱](http://127.0.0.1:8765/) 展开定期引文回执。该轮当前版本有 2 篇既有候选，「定期引文新增」计为 0。「历史累计」可查看原有版本与路径。真实环境复跑只保证查询按相同方式执行，来源书目和报告数会随时间变化。

## 固定样例与回归

[合成原始回执](issue19-synthetic-receipt.json)含固定书目、查询覆盖、故障与恢复快照。样例中断用专用进程以退出码 73 停在已提交页之后，重开后只请求第 3 页。保留同一候选的人工阅读建议和收录决定，完整重跑净新增为 0。

| 用例 | 结果 |
| --- | --- |
| 首次引文新增与 PubMed 双命中 | 一轮的 5 条来源记录归并为 2 篇，净新增 1。后续主题检索再次命中，仍只保留一条记录并追加 PubMed 路径。 |
| 历史补录与迟到标识 | 2010 年发表的样例分别显示发表日期和首次观察。迟到的 PMID / DOI 归并让原回执按当前身份从候选 2、净新增 1 调整为候选 1、净新增 0，原计数可查。 |
| 忙时、重开、取消和主题换版 | 手动引文占用时保留原到期时间。主题检索跨过到期时点后，工作进程用原计划时间执行引文检查。取消和改版只改变之后入队的名单，旧轮的理由及版本可查。 |
| 来源失败、覆盖不足和截断 | 模拟两源拒绝后回执为失败，覆盖未知和截断为部分完成。另模拟已取一页后 HTTP 503，重试过程中退出并从续点恢复。 |
| 试用入口与离线 | 本地 HTTP POST 标记和取消可用。全取消后仍可通过试用入口续完旧轮。离线状态没有新增网络采集或调度记录。 |
| 旧库 | 旧 PMID 库测试保留路径、筛选决定和可恢复的首次观察时间。#17 v3 的实库副本迁至 v4，旧书目及路径留存。 |

```bash
python3 -m inbox.test_tracking --receipt .rr-inbox/issue-19/repro-synthetic.json
python3 -m unittest discover -v
python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --cached --check
```

收件箱回归 43 项通过，其中 #19 合成用例 8 项。M0 采集回归 9 项通过，`compileall` 通过。实际启动离线收件箱，当前候选、两个新增入口和历史累计均返回 HTTP 200，数量为 2、0、0 和 167。完整 24 小时时长与 M1 Compose 未实跑，本环境未安装 Docker。

真源运行代码版本可通过按顺序连接 `inbox/store.py`、`inbox/trial.py`、`inbox/worker.py` 并计算 SHA-256 核对，值为 `ff8fd6377264f05e8f8b32febd061e71fdea3f14838d124068837bbea692c384`。运行目录为任务 worktree，原始日志和前两次完整真源试跑留在本地 `.rr-inbox/issue-19/`。首次合成测试把窗内发表日作为历史补录，断言失败保存在同目录。候审样例用 2010 年发表日期覆盖历史补录。
