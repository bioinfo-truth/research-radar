# #19 离线回放无路径候选复验 · 2026-12-09

复现了独立审查 `afab66a5-de6d-48a5-8abf-fdd16a6cf6bb` 在暂存差异 `a5d3b8f6ced4723a1a906b83ac48dc27cc458a05fa47593168ee2beabbe84fc2` 上发现的 P2。正式 CLI 初次导入与同库重开均在 `summarize` 抛出 `KeyError: 2`，退出码为 1，标准输出为空。修复将缺失的发现路径按空集合汇总。 [#19 原卡](https://github.com/bioinfo-truth/research-radar/issues/19) · [#13 归档](https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7544251458) · [前轮迁移复验](issue19-pathless-observation-2026-12-09.md)

## 合成输入和结果

在隔离目录生成旧 PMID 模式 v0 快照及已完成的两来源引文快照，启动 `python3 -m inbox.triage_trial --pubmed-snapshot <旧库> --citation-snapshot <引文库> --db <新库>`。首轮新建输出库并迁移导入旧 PMID 数据，次轮使用同一冻结输入和输出库重开。两轮退出码均为 0，标准错误为空，解析后的 JSON 和逐篇状态一致，两个输入文件的 SHA-256 未变。初筛使用离线题名规则 `title-concepts-1`。 [CLI 回执与逐篇读回](issue19-triage-pathless-cli-receipt.json)

| 合成作品 | 阅读决定 | 首次观察（UTC） | 初筛 | 发现路径 |
| --- | --- | --- | --- | --- |
| `900001111` Exercise and asthma outcomes | 收录 | 未知 | 待核 | 0 |
| `900001112` Exercise in patients with asthma: a clinical trial | 待处理 | 2026-01-02 05:37:05 | 优先 | PubMed、Europe PMC、OpenAlex 各 1 条 |

汇总 `merged` 为 2，规则层和可见层均为优先 1、待核 1。PubMed、Europe PMC、OpenAlex 和合计引文候选各为 1，来源计数均由有路径的同一篇作品贡献。数据库保留 1 条主题路径和 2 条引文路径。

## 版本与命令

基点为 `0a822c5c2087a0d844dd4a9930ee13b592f3b8ca2eb807306c41313a06e67c8c`。修复后 `inbox/triage_trial.py` SHA-256 为 `b67bd4856a879552262124d951635b277bd242d59fa103dcead95591b2d56b3d`，`inbox/test_tracking.py` 为 `5dffbf91a898cbd4e1bdf8fbc1e9d911c1455d93e555f3e2da09855694d05143`。2026-12-09 UTC 在 Linux x86_64、Python 3.14.4、SQLite 3.46.1 上执行。原失败 `before.log`、修复后 `after.log`、完整回归日志与 `tracking.json` 位于任务 worktree 的 `.rr-inbox/issue-19/triage-pathless-cli/`。公开回执摘自 `tracking.json` 的 `cases.legacy_pathless_offline_cli` 及运行元数据。

```bash
mkdir -p .rr-inbox/issue-19/triage-pathless-cli/tmp
export TMPDIR="$PWD/.rr-inbox/issue-19/triage-pathless-cli/tmp"
python3 -m unittest -v inbox.test_tracking.TrackingTest.test_offline_replay_cli_counts_legacy_pathless_work
python3 -m inbox.test_tracking --receipt .rr-inbox/issue-19/triage-pathless-cli/tracking.json
python3 -m unittest discover -v
python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --cached --check
git diff --cached --binary | sha256sum
```

修复后专项 1/1、#19 合成 15/15、收件箱 50/50、M0 9/9、编译及暂存检查通过。两轮真实及相应合成回执逐字节保留。本轮只运行离线检查，Compose 沿用前轮未运行记录。 [首轮真源](issue19-live-receipt.json) · [首轮合成](issue19-synthetic-receipt.json) · [第二轮真源](issue19-review-fix-live-receipt.json) · [第二轮合成](issue19-review-fix-synthetic-receipt.json)
