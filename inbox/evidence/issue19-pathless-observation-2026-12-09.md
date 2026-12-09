# #19 无原始发现路径的首次观察复验 · 2026-12-09

独立复审 `338bcbe3-e9c0-4cb8-bb94-ce9d1a8f6c34` 检查的暂存差异 SHA-256 为 `c59d3cf6029068bd412e028d64673a08629b55ee7560319402ca68e94d0d5792`。本轮对该复审遗留的 P2 做离线复验。两轮既有说明和真实及合成回执均逐字节保留。 [#19 原卡](https://github.com/bioinfo-truth/research-radar/issues/19) · [#13 种子与候选归档](https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7544251458) · [首轮记录](issue19-tracking-2026-12-09.md) · [真源复跑记录](issue19-review-fix-2026-12-09.md)

SQLite v5 在首次迁移时标记无法用原始路径核对首次观察的作品。以后添加路径、离线导入或归并身份仍保留未知，可信原始路径和新作品继续显示各自的完成时间。能辨认的早期 v4 PMID 迁移空值也保留。更早的副本若已经重见，且缺失原路径的事实在旧模式中已无记录，现存路径无法重建那段历史。

## 固定合成回归

Linux x86_64，Python 3.14.4，SQLite 3.46.1，时间为 2026-12-09 UTC。两个新增用例在原暂存代码上有四处断言失败，分别把旧 PMID 库的主题重见、离线回放后的主题重见、v3 图书的引文重见或合并后另一身份的日期显示为首次观察。

| 检查 | 修复后 |
| --- | --- |
| PMID 旧库无路径及离线回放 | 重新打开及主题重见后，当前与历史入口仍为「未知」，保留收录决定，新增一条主题路径。首次入箱的新主题作品显示实际轮次完成时间。 |
| v3 的 PMID／DOI 图书 | 引文重见仍为「未知」。晚到的 DOI／PMID 归并为一条记录，保留主题和引文路径、阅读决定与修订。归并后首次观察仍为「未知」。有原路径的对照及新引文作品分别显示原轮次与新查询组的完成时间。 |
| 既有 v4 迁移空值 | 已经添加过主题重见路径的旧 PMID 条目升到 v5，重复打开仍为「未知」，保留路径与决定。 |

收件箱 49/49、其中 #19 合成 14/14，M0 9/9，`compileall` 和暂存检查通过。原失败日志 `pathless-before.log`、后验日志 `pathless-after.log`、合成回执 `pathless-synthetic.json` 与其余运行日志均在本任务的 `.rr-inbox/issue-19/`。

## 隔离实库与历史入口

用 SQLite 备份 API 只读复制三份既有库，再用正式 `--offline --port 0` CLI 打开副本。下表四个入口依序为当前、主题新增、引文新增和历史。均返回 HTTP 200。作品的可核对原始时间、阅读决定、主题轮次、引文任务、冻结名单及路径数据保留。访问前后采集和时钟状态一致。三库完整性均为 `ok`，无外键错误。

| 来源 | 迁移 | 四个入口的候选数 | 主题／引文路径 |
| --- | --- | --- | --- |
| #13 PMID 快照 | v0 → v5 | 62／0／0／62 | 124／0 |
| #17 冻结回放库 | v3 → v5 | 62／0／0／167 | 124／366 |
| #19 第二轮真实回执库 | v4 → v5 | 2／0／0／167 | 124／368 |

前两份输入 SHA-256 与[真源复跑说明](issue19-review-fix-2026-12-09.md)相同。第三份副本通过 SQLite 只读连接包含原有 WAL 记录。实库未出现缺失首次观察的条目，该条件由固定合成样例验证。只读复制脚本 `pathless-snapshot-smoke.py`、副本、逐项回执 `pathless-snapshot-smoke.log` 和 v4 合成抽查日志留在 `.rr-inbox/issue-19/`。

## 版本与命令

按下方顺序连接运行文件。最新真源复跑用 `0d5c17533d1cc0a550d673b6b46e8e6c0000c0a50b72a766265624a655a19951`，本轮复验用 `5e2887f79ef4f965aca08bf619de5ca6906df74a71dd4b880e73c9ad6e67d825`。生产代码差异限于迁移、首次观察查询、身份归并时携带该状态，以及离线回放传递。核对定时、队列、来源请求与覆盖计算代码，确认此轮修复未改动其行为。真实复跑仍以旧版本的 2 秒触发、六组完整、两篇既有、净新增零为证。本轮未请求真源，86,400 秒周期由合成时钟校验。M1 Compose 因环境无 Docker 未运行。 [最新真源回执](issue19-review-fix-live-receipt.json) · [首次真源回执](issue19-live-receipt.json) · [首次合成回执](issue19-synthetic-receipt.json) · [前轮合成回执](issue19-review-fix-synthetic-receipt.json)

```bash
cat inbox/store.py inbox/trial.py inbox/worker.py inbox/web.py inbox/__main__.py inbox/citations.py | sha256sum
python3 -m inbox.test_tracking --receipt .rr-inbox/issue-19/pathless-synthetic.json
python3 -m unittest discover -v
python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
PYTHONPATH=. timeout 40s python3 .rr-inbox/issue-19/pathless-snapshot-smoke.py \
  "$RR19_PMID_SNAPSHOT" "$RR19_FROZEN" "$RR19_LIVE_COPY_SOURCE"
git diff --cached --check
git diff --cached --binary | sha256sum
```
