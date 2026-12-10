# U 批次开始授权（同一父窗分批采集与对账）

- **授权来源**：[Issue #7 评论 7591501665](https://github.com/bioinfo-truth/research-radar/issues/7#issuecomment-7591501665)，2026-12-10T15:41:37Z，作者 `hh1985`；同日会话中要求「执行到底」。
- **授权内容**：在同一检索条件与日期范围下，使用已固定的 19,275 篇参考清单，完成分批采集与逐篇对账；先验证实现，再执行一次真实批次，预计约 30 次 PubMed 只读查询。今后同类、同量级的公开 PubMed 只读验证默认同意。
- **范围**：父窗 `[1990-01-01, 2026-01-01)`、查询 `(bibliometric*[Title/Abstract] OR "citation analysis"[Title/Abstract])`、`[crdt]`、backfill 口径。只读 ESearch，无 API 密钥。
- **预算**：40 次请求上限（实际预计 33：计数 11、枚举 22），串行 ≥1.25 秒，单响应 ≤64 KiB，单段连续运行 ≤15 分钟。
- **产物**：U 侧 PMID 清单与请求回执；`R`/`U` 双向差集报告（漏收、多收、两侧重复、逐叶计数变动）。
- **边界**：不写任何水位，不发布结果，不改常驻服务，不发通知；仅评价本项，不据此关闭整个 M2。
- **执行器具**：[`pubmed_same_point_probe.py`](pubmed_same_point_probe.py)（`--skip-rechecks`）与 [`compare_pubmed_sets.py`](compare_pubmed_sets.py)；本文件 SHA-256 写入 U 回执。
