# M10 维护回执汇总

[原任务 #128](https://github.com/bioinfo-truth/research-radar/issues/128) · MTEST-18。基线为 `930c1e9b44e80d775a61f72744228963e063a7089c859563f40bdafbe9b49867`。复跑使用交付 PR 的完整 head。

## 只读入口

维护者从仓库根目录执行。第一个命令只需要已有的 SQLite 文件。第二个命令还读取同一库的私有快照目录和之前保存的 [#110 检查输出](../UPGRADE.md#核对最近可恢复快照的-24-小时时效)。原始回执可能含路径，请留在授权环境。

```bash
python3 -m inbox.run_status "$DB" --topic 1
python3 -m inbox.run_status "$DB" --topic 1 --archive "$ARCHIVE" --snapshot-check "$CHECK_JSON"
```

用 `--at 2026-12-13T00:00:00Z` 固定评估时钟，仅用于核对排期和时效，不重建历史库。用 `--tracking-enabled` 表示维护者已独立核实当前引文跟踪启用，参数只影响本次判断。仅有 `citation_schedule` 时展示 `persisted_due`，不能推断服务开关。其他任务无可靠排期时 `next_due` 和 `overdue` 都是 null。

UI-3 可调用 `inbox.run_status.run_status(Path(db), topic=authorized_topic, now=clock)` 获取同一字典。调用方先核实维护权限并从授权范围传入单个课题 ID。期刊、标准、备份属于维护者共享信息。禁止将本入口直接作为读者授权接口。沿用维护命令的 SQLite 只读事务，不启动服务、调度、采集、恢复或告警。退出码 0 表示生成了报告，须检查各项状态。

## 状态和回查

按 `tasks[].task` 和 `source` 选行，分别查 `latest_attempt` 与 `last_success`。主题和引文的整轮汇总优先显示排队或运行中的轮次，其余按 UTC 完成时间倒序，缺失时依次参考开始和创建时间。时间相同按 ID 倒序，此时无法确定同秒内的实际先后。续跑沿用 ID。

引文保留跨轮次汇总 `citation`，并按手动 `manual`、定期 `tracking` 分列。每类都有 `all`、`europepmc` 和 `openalex`。来源行的 `completed/tasks/expected` 分别为完整、实存及预期任务数，来源不重复计入整轮新增。沿用引文历史的种子口径，按该轮明细中出现的种子核对两个来源，手动查双向，定期只查前向。如某一种子的全部明细都已丢失且仍有其他种子，仅凭剩余记录无法识别该种子。

逐源排序只把该来源仍有排队或运行明细的活动轮次置顶。来源行的 `finished_at` 取本来源最后完成的明细时间，同秒按 `citation_task.finished_order` 排序。旧库缺少顺序时以 UTC 时间、轮次 ID 排序，同秒的实际先后无法还原。没有明细完成时间时用原轮创建时间定位，不把整轮补跑完成时间记给未重试的来源。整源明细缺失时，按原轮创建时间和 ID 与最近实际尝试比较，较新的缺失记录显示 unknown。创建、开始和计划时间仍是轮次信息。

日期为 UTC 左闭右开，定期与手动引文的日期是课题范围。期刊来源用登记 ID 的 SHA-256 前 16 位定位，按原始窗口明细复核检查数和命中数。标准沿用 #109 的三个固定来源，`changed` 表示读取成功且有变化待核。回查使用回执 ID，输出不带错误原文、连接信息、查询式或书目。

| 合成输入 | 预期结果 |
| --- | --- |
| 有表无记录，或缺表 | 分别为 never_run、unknown，其他来源独立显示 |
| PubMed 成功且零新增，后一次超时 | failed，前次 last_success.new_count 为 0，续跑完成后 success |
| 轮次 1 续跑晚于成功轮次 2，再次失败 | 最近尝试为 1，最近成功仍为 2 |
| 第 1 轮 OpenAlex 失败，第 2 轮 Europe PMC 失败，只补跑第 1 轮 OpenAlex | 手动、定期及跨轮次汇总中，Europe PMC 最近尝试仍为 2，最近成功仍为 1，两次时间不变 |
| 同秒第 2 轮缺全部 OpenAlex 明细 | OpenAlex 为 unknown，最近成功为 1 |
| 手动轮次缺 OpenAlex 反向回执 | 总轮及 OpenAlex 为 unknown，原因 missing_evidence，Europe PMC 保留成功 |
| Europe PMC 覆盖不足、OpenAlex 截断 | 逐源原因为 incomplete、truncated |
| 定期单源失败后手动成功 | tracking 保留失败来源与轮次，manual 显示成功 |
| 引文一源成功、一源失败 | 总轮 partial，逐源 success、failed |
| 已确认启用且超过截止点，随后补跑 | overdue 从 true 变为 false，旧排期未核实开关时为 null |
| 三目录已有基线，中间一项超时 | success、failed、success，失败项保留原基线，补跑后恢复 |
| 期刊日窗口明细计数不符 | unknown，原因 window_mismatch |
| 备份失败，6 小时前有已验证快照 | backup 为 failed，recovery 为 pass，余量 64800 秒 |
| 最新快照损坏，上一份恰满 24 小时 | 采集回执 complete，损坏项 invalid，回退后 pass，余量 0 |
| 再过 1 微秒，或缺少可信检查 | 分别为 exceeded、unknown |

备份按 #110 经校验的尝试开始时间排序。保存的检查结果须可信，须与同一源库的成功回执、原截止点及当时年龄一致。报告展示上次独立恢复验证的证据，不重新验证快照字节。检查后文件若有变化须另行核实。`remaining_seconds` 为原截止点加 24 小时再减评估时刻。负数表示超窗。较新备份、复制或复查不会延长旧快照时效。独立全文资产、正式告警送达和业务恢复各列待核。[#102](issue102-rehearsal.md) 的隔离演练耗时仅作历史参考。

以下为合成回退输出节选，随机回执 ID 已缩写。

```json
{
  "status": "pass",
  "issues": [{"state": "invalid", "id": "snapshot-11c820…"}],
  "remaining_seconds": 0.0,
  "window_seconds": 86400,
  "latest_recoverable": {"id": "snapshot-83e91c…", "cutoff_at": "2026-12-12T00:00:00+00:00"},
  "checked_at": "2026-12-13T00:00:00+00:00",
  "newer_capture": true
}
```

## 隔离复验

2026-12-13，Linux、Python 3.14.4、SQLite 3.46.1、Git 2.53.0。临时库使用课题 A、B 各一篇独有文献和一篇共享文献，共 3 条唯一书目。共享文献分别收录和略过。使用本地目录回放、合成引文响应、冻结时钟和隔离快照。两次 CLI 输出一致，业务库字节不变。未接入正式服务、外部采集、告警或全文存储。

```bash
python3 -m unittest inbox.test_run_status
python3 -m unittest -v inbox.test_run_status inbox.test_maintenance inbox.test_standard_review inbox.test_snapshot_freshness tests.test_monitor
python3 -m unittest discover -v
python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --check
```

初版 `4d031ef5` 专项 11 项通过。默认发现 259 项，256 项通过，3 项因未设置历史版本目录跳过。按 [#21 复跑说明](issue21-upgrade-2026-12-10.md) 用 `git archive` 导出 `183bb285`、`aa1bbbad`、`0a822c5c`，分别设置 `RR_TEST_ISSUE21_OLD_ROOT`、`RR_TEST_ISSUE21_CITATIONS_ROOT`、`RR_TEST_ISSUE21_TRIAGE_ROOT` 后运行上述五模块回归，74 项全部通过，包含三个跳过项。M0 另 9 项通过。编译、工作区及暂存差异检查通过。各组有重叠，未累加。

## 复审修复验证

同一隔离环境下，评审的三个合成复现（旧轮补跑、缺反向明细、逐源异常原因）在初版均失败，修复后全部通过。新增五项回归，另覆盖引文续跑、缺明细表和定期失败后手动成功。设置上述三个历史目录后复跑相同命令，专项 16 项、全量 264 项、五模块 79 项、M0 9 项全部通过，无跳过。编译及差异检查通过。各组有重叠。未接入真实服务。

## 单源补跑复验

2026-12-13，同一隔离环境及上述三个历史目录。评审新增的手动、定期两项复现在 `3f6e96b0` 均失败，修复后与前一轮三项复现全部通过。合成回执中 Europe PMC 最近失败仍为第 2 轮 23:20 UTC，最近成功为第 1 轮 23:10 UTC，只有 OpenAlex 在第 1 轮补跑到 23:30 UTC。新增四项回归，覆盖同秒顺序、定期单源补跑、无顺序列的旧库及整源明细缺失。按上方命令复跑，专项 20 项、全量 268 项、五模块 83 项、M0 9 项全部通过，无跳过，各组有重叠。编译及差异检查通过。未接入正式服务或外部采集。

## 与 M9 联合复验

按 [PL 返工决定](https://github.com/bioinfo-truth/research-radar/pull/131#issuecomment-7664989642)，在原分支合入 main `70bf733cc3a2bf1ebb41e0d71148407de789557a4ecec7c87305a17dd670827b`。保留 `_coverage(db, day, *, since=None)` 的逐日和区间查询、历史缺窗及回执字段。健康汇总与收益报告共用 `JOURNAL_RECEIPTS` 和 `counts_match`。

2026-12-13，Linux、Python 3.14.4、SQLite 3.46.1、Git 2.53.0。使用临时合成库、离线替身和本机回环测试，清空测试进程环境，仅保留 PATH，全量另设置上述三个 #21 历史目录。未接入实际采集、正式服务、告警或全文存储。

| 两刊合成回执 | 收益与健康核对 |
| --- | --- |
| 右刊首日零命中，次日两条均命中 | 次日只有回执 4，两日包含 2、4。独有且收录集合为 [3]，健康为 success，重复查看前后 SQL 导出相同 |
| 右刊次日命中数不符，或删除其全部明细 | 当日不完整，两日为 partial，独有集合为空。健康为 unknown，原因 window_mismatch，最近成功仍为 2。左刊成功不变 |
| 左刊首日明细缺失 | 保留首日缺窗，次日不能确认首次的书目为 [1, 2, 3]，次日健康仍为 success |

`python3 -m unittest -v tests.test_source_yield inbox.test_run_status tests.test_monitor` 联合 68 项通过。
`python3 -m unittest discover -v` 全量 301 项通过，含上述联合用例。另跑 `python3 -m unittest discover -s research/m0/collection -v` 9 项通过。以上无失败或跳过。`python3 -m compileall -q inbox tests evaluation research/m0/collection research/m1/single-topic-pilot` 和暂存差异检查通过。
