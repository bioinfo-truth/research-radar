# 单主题文献收件箱

适用于一位研究者在本机试用。Linux 或 macOS 上需要 Python 3.11+、SQLite 3.30+ 和访问 NCBI 的网络。

```bash
python3 -m inbox --demo
```

打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。在「主题设置」调整主题范围、纳排偏好、PubMed 检索式和回溯起止日，再保存。点击「按已保存窗口回溯」并刷新采集记录。点击标题查看 PubMed，使用「收录」「略过」或「恢复待筛」管理文献。主题和筛选状态保存在 `.rr-inbox/inbox.sqlite3`，可用 `--db` 另建试用库。现有主题始终保留，空库可用 `--demo` 或页面按钮载入公开示例。

## 采集与恢复

- 配置变更生成新版本。采集固定使用入队时的版本和窗口。主题设置的纳排偏好供人工校准，实际发送给 PubMed 的是检索式和日期过滤。
- 回溯按 PubMed 创建日期（CRDT）搜索，界面包含起止两日。列表显示 PubMed 提供的发表日期。每窗最多 500 条，超出后任务失败并保留已提交水位，可缩小范围后发起新任务。
- ESearch 取回完整 PMID 集合后将它锁定。ESummary 按每批 50 条取书目，与来源响应摘要和下一批偏移一同提交。服务重启继续上一次已提交批次之后的工作。失败记录可在页面继续。整窗完成时同一事务更新收件箱、发现路径和水位。
- 以 PMID 去重。重跑刷新书目并保留筛选决定，重复窗口的同一发现路径在页面合并展示。查询版本和窗口变化后仍可通过原有路径追溯。活跃任务完成后可发起新的同窗回溯。
- 定时更新用 `python3 -m inbox --demo --interval-seconds 86400` 启用。服务按设定频率检查活跃版本，首次回溯完成后，从该版本的已提交末端向前重叠 7 天（限于主题起日），覆盖至最近一个结束的 UTC 日。增量使用 CRDT 或修改日期（MDAT），捕获迟到创建记录并刷新部分已有书目。修改主题后，新版本须先完成一次回溯。服务保持运行时才会触发定时检查。
- 试用使用 Python 标准库和回环地址。复用 [M0 PMID 解析](../research/m0/collection/verify.py)及从 [M1 页级提交实现](../research/m1/single-topic-pilot/store.py)提取的批次校验。沿用 M1 的不可变配置、提交后续跑和完成时推进水位，持久化由本机 SQLite 提供。

接口用的是官方 `esearch.fcgi` 和 V2 `esummary.fcgi` JSON。持久化字段限于书目、筛选状态、发现路径和摘要校验值。接口及数据使用规则于 2026-12-09 核验。 [NCBI E-utilities 参数](https://www.ncbi.nlm.nih.gov/sites/books/NBK25499/) · [NCBI 数据使用政策](https://www.ncbi.nlm.nih.gov/home/about/policies/)

## 公开演示

2026-12-09 在隔离试用库运行 `python3 -m inbox --db <试用库路径> --interval-seconds 15`。环境为本地 Linux、Python 3.14.4、SQLite 3.46.1 和 Antumi 浏览器。通过页面载入「淡水入侵贻贝的环境 DNA 监测」并保存使用 [v1 检索式](demo.py)。

以 PMID [25686279](https://pubmed.ncbi.nlm.nih.gov/25686279/) 和 [27966602](https://pubmed.ncbi.nlm.nih.gov/27966602/) 用于调词。从 `"environmental DNA"[tiab] AND Dreissena[tiab]` 扩展 eDNA、dreissenid 和两个英文俗名。同窗对照从 12 条增至 14 条，新增候选为 PMID [35450130](https://pubmed.ncbi.nlm.nih.gov/35450130/) 和 [37247541](https://pubmed.ncbi.nlm.nih.gov/37247541/)。三篇留出论文在运行主题查询前单独列定，其内容未用于调词或引文种子。扩词前后均找回 **3/3**。

| 留出 PMID | PubMed 收录 | v1 命中 | 采回 | 演示筛选决定 |
| --- | --- | --- | --- | --- |
| [29036210](https://pubmed.ncbi.nlm.nih.gov/29036210/) | 是 | 是 | 是 | 待筛 |
| [30988898](https://pubmed.ncbi.nlm.nih.gov/30988898/) | 是 | 是 | 是 | 待筛 |
| [33304534](https://pubmed.ncbi.nlm.nih.gov/33304534/) | 是 | 是 | 是 | 收录 |

留出漏检清单为空，结论仅适用于上表 3 篇。PubMed 匹配仍需人工筛选。例如，新增候选 PMID 37247541 在演示中略过，演示判断与待筛状态均保持到重跑完成。引文独有收录数尚未测量。

| 任务 | 窗口（含起止日） | 完成时间 UTC | 命中 / 采回 | 新增 | 书目更新 |
| --- | --- | --- | --- | --- | --- |
| #1 首次回溯 | 2015-01-01 至 2025-12-31 | 2026-12-09 02:35:25 | 14 / 14 | 14 | 0 |
| #2 真实定时更新 | 2025-12-25 至 2026-12-08 | 2026-12-09 02:35:36 | 1 / 1 | 1 | 0 |
| #3 同窗回溯重跑 | 2015-01-01 至 2025-12-31 | 2026-12-09 02:35:48 | 14 / 14 | 0 | 0 |

每次采集均完成 1 次搜索和 1 批书目读取。定时更新新增候选为 [PMID 42681984](https://pubmed.ncbi.nlm.nih.gov/42681984/)，仍待筛。最新状态为 15 篇（待筛 13，收录 1，略过 1），增量水位保留在 2026-12-09 UTC（右端点不含）。真实观察覆盖 1 次定时运行，迟到收录与已有书目更新尚无真实例，合成试验覆盖水位重叠、已有书目更新和筛选保留。

## 校验

```bash
python3 -m unittest inbox.test_inbox -v
python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --check
```

首次试用通过 5 项收件箱测试和 9 项既有采集测试。收件箱测试覆盖进程在已提交批次后退出、重启使用原查询版本和批次偏移、发布事务回滚、窗口命中数不完整或越界、重跑保留筛选及定时更新。出错与退出测试使用临时 SQLite 库和合成书目。编译与差异检查通过。M1 的隔离 Compose 全套未复跑，本环境没有 Docker。
