# M9 期刊独有发现与实际收录

[原事项 #127](https://github.com/bioinfo-truth/research-radar/issues/127) · [专项测试](../../tests/test_source_yield.py)

## 固定输入与预期

合成窗口为 UTC [2026-05-02, 2026-05-03)，画像 1。两刊均从 5 月 1 日开始，首日右刊零命中。课题 A 检索轮次 1 命中 Y，B 轮次 2 仅命中 W。各轮次覆盖完整。下表为课题 A 的预期结果。

| 书目 | 全部发现路径 | 归属与人工状态 |
| --- | --- | --- |
| 1 X | 1 日左刊回执 1，2 日左刊 3、右刊 4 | 跨刊重复，未入题，排除在新增收益外 |
| 2 Y | 2 日左刊 3，同日 A 检索 1 | 期刊首次、同期重合，零点首次入 A，待筛 |
| 3 Z | 2 日右刊 4，人工保留，23:59:59 选入 A、B | 期刊首次且独有，A 收录、B 略过 |

左刊集合 [1,2]，右刊 [1,3]，合计 [1,2,3]。隔离测试另加 A 私有书目 5，与 B 私有书目 4 及共享书目 3 分课题对账。合成论文发表年为 1999。

## 离线复跑

在仓库根目录执行。以下命令用临时库打印完整样例，结束时清理。

```bash
python3 -m unittest -v tests.test_source_yield
python3 - <<'PY'
import subprocess, sys
from tests.test_source_yield import YieldTest
case = YieldTest()
try:
    case.setUp()
    subprocess.run([sys.executable, "-m", "inbox.source_yield", "--db", str(case.path),
                    "--topic", "1", "--profile", "1", "--start", "2026-05-02",
                    "--end", "2026-05-03"], check=True)
finally:
    case.doCleanups()
PY
```

输出节选（`total.counts`）

```json
{
  "unique": 3, "first": 2, "repeat": 1, "history_unknown": 0,
  "overlap": 1, "journal_only": 2, "exclusive": 1, "unattributed": 0,
  "historical": 0, "new_to_topic": 2, "reviewed": 1, "retained": 1,
  "selected": 1, "selected_pending": 0, "included": 1, "exclusive_included": 1
}
```

## 读取与核对

- 本地命令要求负责人拥有数据库文件读取权，使用 SQLite `mode=ro`，不升级库。UI-3 可调用 `inbox.source_yield.source_yield(owner_store.for_topic(topic_id), start, end, profile)`。订阅池及推荐复核全局共享，仅供负责人查看。拒绝读者 Store，未开放读者路由。只返回所选课题的检索、选入和阅读决定。
- `sources` 各刊与 `total` 各自按 work_id 去重。由 `counts` 同名 `sets` 查 `papers`，再由 hits 的 run_id、item_id 和 topic_runs 对照期刊与 search.attempts。无可靠书目映射的正向回执单列 unresolved，按条计数，避免虚构唯一篇数。已有映射但身份待核的书目计入 unattributed。
- 画像只筛选归档命中，重评不产生新窗口。first/repeat 以全画像期刊首次命中窗口相对报告起点划分，先前缺档或未解析命中可能遮蔽首次时计 history_unknown。historical/new_to_topic 使用课题检索、引文任务和人工选入的最早实际入题时间。窗口结束后入题不计入这两组。
- 仅以同课题当前检索版本、PMID 快照与归档发现一致的已完成窗口连续覆盖证明无命中。任一版本完全落在报告内的可核实阳性路径均可证明重合。跨界滚动窗内命中日期不明，单列待核。unchecked、failed、partial、zero、complete 分别表示未检查、失败、部分或证据不足、完整零命中、完整有命中。原始尝试保留供复查。
- journal_only 表示同期仅期刊命中。exclusive 进一步限期刊首次、无历史入题且证据充分，衡量相对主题检索的增量，不推断因果。exclusive_included 为其中当前已收录集合。未覆盖整个报告窗口时，只认已证实的重合，无法证明独有的书目留待核查。
- cutoff_utc 为读取时刻。reviewed 计曾复核的书目，retained 按现有推荐规则重算。selected 为已选入，selected_pending 为其中仍待筛者。included 只认所选课题当前无冲突收录。人工状态均为读取时快照，撤销会改变复跑结果。相同库重读仅时间戳变化。

## 复查与历史入题回执

- 同课题相交轮次尚未核实的批次，按暂存的规范化 DOI 和 PMID 分别匹配权威标识。若指向不同书目，两者均保留为候选。暂存命中可阻止独有判定，不能证明重合、完整覆盖或正式入题。
- 合成复查 51 篇，首批 50 篇中 PMID 900010000 的 DOI 匹配 Z，末批失败。轮次 3 返回 `verified=false`、`work_ids=[3]`。右刊与合计保留 `included=[3]`，同时列为 `unattributed=[3]`，独有和独有收录均为空。合计重合仍为 [2]，补齐末批并完成整轮后变为 [2,3]。B 的暂存命中及 A 的无关批次均不影响 A 的独有收录。
- 同窗复查抓取失败或缺失 discovery 行时，按权威 PMID 将检索快照关联到书目。此轮的 `verified=false`，不能补足覆盖。即使另一轮已完整覆盖，受影响书目仍待核，除非已有可核实的同期重合。检索状态 zero 只表示已核实轮次零命中，须结合待核集合读取。
- 合成复查命中 Z（PMID 900000003）后模拟上述两种故障。右刊与合计均为 `unattributed=[3]`、`included=[3]`、`exclusive=[]`、`exclusive_included=[]`。Y 仍属同期重合，X 仍属历史重复。
- `papers[].intake_receipts` 列出本课题最早入题的并列依据。search 用 run_id，citation 用 run_id、seed_id、source、direction，selection 用 topic_id 与 work_id 查选入记录。时间不明时不推断首次依据。
- `topic_runs` 包含相交窗口的检索轮次和首次入题的检索轮次。只有相交轮次进入 `search.attempts`。将 Z 的 A 课题首次检索提前到 5 月 1 日，5 月 2 日再选入，得到 `historical=[3]`、`overlap=[2]`。Z 的入题回执如下。

```json
{"topic_id":1,"work_id":3,"kind":"search","run_id":3,"observed":"2026-05-01 12:00:00","day":"2026-05-01"}
```
