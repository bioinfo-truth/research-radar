# #96 期刊窗口回执隔离验收

开发基线为包含 #95 的 `99a3077842acc5b9ee148c82e3b460ad1f22cb35fd23eab3ac7cfc41469504a6`。2026-12-12 在隔离工作树内使用 Python 3.14.4、SQLite 3.46.1、临时合成数据库和本机回环 HTTP 复验。浏览器点验走 Antumi 的浏览器工具。输入由固定测试定义，采集返回源只供应合成记录，阅读决定仅写入临时库。[原事项](https://github.com/bioinfo-truth/research-radar/issues/96) · [固定输入与断言](../../tests/test_monitor.py)

入口为「相关推荐 → 期刊窗口回执 → 2026-05-02 UTC」，或直接访问 `/monitoring/journal-window?day=2026-05-02`。首次与重复的计数分别跳至同页 `#first` 和 `#repeat`。浏览器已逐个点开两组计数，并从重复条目点入两个课题的历史文献页。

| 验收项 | 隔离实测结果 |
| --- | --- |
| 跨刊去重与分组 | 5 条正向来源命中归并为 3 篇，另有 1 条当轮排除。首次 2 篇，此前已命中 1 篇，历史不足 0 篇。两组互斥且合计 3 篇。 |
| 计数、题录和日期 | `#first` 对应 DOI `10.5555/radar32-cross`、`10.5555/radar32-reeval`，`#repeat` 对应 DOI `10.5555/radar32`、PMID `900000032`。跨刊题录保留各刊当轮题名及 2019-03 在线发表、2019-04 卷期出版记录。画像重评产生的推荐直到第一次采集命中才进入首次组。 |
| 同窗重放和晚到窗口 | 两个来源重复检查已提交窗口均返回 `up_to_date`，未触发读取，网页内容一致。后窗更名、更题后回看，本窗页面仍一致。另一用例中，较早窗口晚于较晚窗口入库，同一文献按较早窗口归为此前已命中。 |
| 零命中和读取失败 | 两刊完整空窗显示成功、零命中，三个分组均为 0。注入单刊读取失败时水位不变，无成功回执时无分组计数；另一刊成功后显示部分结果。原窗重试收到完整空输入后，失败刊显示成功、零命中。 |
| 历史不足和身份冲突 | 隔离副本删除首日的归档明细后，页面标出 `[2026-05-01, 2026-05-02)` 缺口。有独立更早证据的 1 篇仍为此前已命中，另 1 篇为历史不足，首次降为 0。冲突 PMID `900000099` 留在身份待核区，兼容命中保留原阅读记录。 |
| 既有决定 | 重复文献仍显示推荐已保留及操作历史。浏览器依次打开课题 A「收录」和课题 B「略过」，两次均定位同一书目。 |

## 复验命令

命令在仓库根目录执行。第一组自动启动临时回环服务，按页面链接回读书目与课题决定。

```bash
python3 -m unittest -v \
  tests.test_monitor.MonitorTest.test_journal_window_counts_links_replay_and_reading_decisions \
  tests.test_monitor.MonitorTest.test_journal_window_coverage_failure_zero_and_missing_history \
  tests.test_monitor.MonitorTest.test_journal_window_all_sources_zero_and_late_earlier_match \
  tests.test_monitor.MonitorTest.test_journal_window_conflicting_receipt_keeps_its_own_identity

test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

首次全量门禁有 1 项失败。在未修改的 #95 基线归档上单跑 `inbox.test_read_scope.ReadScopeTest.test_pubmed_receipt_and_reader_first_intake_use_same_verified_history`，凌晨复现同一失败。该样例把首轮设为当天 04:05:06 UTC，后续引文轮次沿用执行时钟，凌晨运行导致后续轮次时间反而更早。本轮将后续合成回执固定在首轮后一秒，原断言保留。

在浏览器点验同一固定样例时，运行下列命令并打开打印的本机入口。退出进程会清理临时库。

```bash
python3 -u - <<'PY'
from inbox.__main__ import InboxServer
from tests.test_monitor import MonitorTest

fixture = MonitorTest()
fixture.setUp()
try:
    fixture.populate_journal_window_fixture()
    with InboxServer(0, fixture.store, None) as server:
        print(f'http://127.0.0.1:{server.server_port}/recommendations', flush=True)
        server.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    fixture.doCleanups()
PY
```

2026-12-11 UTC 的既有三刊回执记录 29 篇唯一文献、23 篇首次、6 篇此前已命中，作为历史对照。本轮使用固定合成样例复验，真实生产库回放、生产切换与调度启用未执行。[12 月 11 日原回执](https://github.com/bioinfo-truth/research-radar/issues/32#issuecomment-7642373459)
