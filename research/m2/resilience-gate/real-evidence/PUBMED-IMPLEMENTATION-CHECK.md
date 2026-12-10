# 常驻 PubMed 实现与 M2 原型的能力核对

**结论：三条主张里，只有「截断时不发布且不推进水位」在两个实现上都有可复核证据（两侧都是合成传输或夹具，不是真实提供方样本）。「分页漂移」只有研究原型能证明，常驻实现根本没有 ESearch 分页；「最小窗饱和」两边都不能证明——常驻实现没有日期拆窗，原型的 `saturated_day` 只对合成夹具成立。独立冻结参考集仍缺，M2 PubMed 门禁保持开放。**

被检对象是常驻交付 `8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8`（分支 `m1/literature-inbox`）与 PR #10 所在分支的 M2 原型。两棵树的 `research/m0/collection/verify.py` 不是同一内容（`630cd24f…` 对 `4797019c…`），常驻客户端依赖的 `validate_page` 在 PR #10 的基线上并不存在，所以本轮探针在 `8f78cd2` 的导出树上运行，原型回执另用离线真值复算，两者不混用。

## 逐项判定

| 主张 | 常驻实现 `8f78cd2` | M2 原型 | 判定 |
| --- | --- | --- | --- |
| 最小窗饱和 | 无日期拆窗。整窗命中超过 500 就在 [search 返回前拒绝](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/pubmed.py#L81)，不存在「最小窗」这一层。探针 `saturated_window`：`reported=501`、`idlist=500`，1 次 ESearch（`retstart=0`、`retmax=500`）、0 次 ESummary、`run=failed`、work/checkpoint 均为 0。 | 父窗按报告计数二分到 1 日叶，1 日仍达上限记 [`saturated_day`](../pubmed.py#L70-L76)。夹具 `unsplittable`、`exact_cap` 均判失败且 `before == after`，[离线复算通过](evidence/pubmed-oracle-check.json)。 | 常驻：不成立（无此能力）；原型：仅夹具成立 |
| 分页漂移 | 没有 ESearch 分页。六次探针 ESearch 的 `retstart` 全为 0，客户端一次取满 `retmax=500`，因此「翻页期间计数漂移」既不检测也不会发生。唯一的批次级守卫是 ESummary 的集合相等检查（[`书目批次缺失或重复`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/pubmed.py#L91)），探针 `summary_batch_missing`：首批发 50 条入 staging、0 条发布、水位不动。 | 偏移分页并按页复核报告计数（[`count_drift`](../pubmed.py#L82-L92)）。夹具 `drift` 在第二页报告计数 +1 时判失败，`before == after`，[复算通过](evidence/pubmed-oracle-check.json)。 | 常驻：不适用；原型：仅夹具成立 |
| 截断时不发布且不推进水位 | 两处独立生效：短页（返回数 ≠ 报告计数）在 search 内抛 [`PubMed 未返回全部 PMID`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/pubmed.py#L83)，此时 0 条 staging；提交阶段先校验 `next_offset`、暂存集合与批次偏移，全对才在同一个写事务里写 checkpoint（[`complete`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/store.py#L724-L777)）。探针 `short_page`：0 staging、0 work、0 checkpoint。 | `truncated` 夹具判 `truncated_page` 且 `before == after`；`transaction` 夹具证明提交前失败会回滚、重跑后可续且集合与真值一致。 | 两边成立，但都只对「提供方自报计数可信」成立 |

两侧都覆盖不到的是同一个根因：完整与否由被检方自己报告的 `count` 决定。提供方若少报且少给，短页检查不会触发，两侧都无法发现。这正是独立冻结参考集要解决的问题，不能用现有任一实现替代。

## 生产实现与研究原型的差异

按对验收的影响排序，全部有代码位置：

| 维度 | 常驻 `8f78cd2` | M2 原型 | 影响 |
| --- | --- | --- | --- |
| 单窗上限 | 500（[`MAX_HITS`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/pubmed.py#L18)） | 10,000（`contract_cap`） | 500 是策略值，不是提供方限制（官方单查询可取前 10,000 条）。实测 19,275 条的宽窗在常驻实现上必然整窗失败。 |
| 超限处理 | 拒绝整窗，不拆窗 | 二分日期拆窗，1 日仍饱和才失败 | 常驻没有任何覆盖 >500 真实父窗的路径；原型在真实父窗上还会撞到 deep-offset 限制（见下）。 |
| 可枚举叶上限 | 500（策略值） | 名义 10,000 | 实测 `retstart=7000` 即受限（`start and count adjusted to 7000, 2999`），10,000 的叶取不全；同点探针因此把叶上限降到 6,000。原型需同步下调或改用 History。 |
| 增量查询语义 | 增量窗用 `(crdt OR mdat)`（[`search`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/pubmed.py#L67-L72)） | 与参考集草案一致，只用 `[crdt]` | 按 CRDT 建的参考集与增量窗不可比：`mdat` 会把「被修改」当「新命中」。正式差集必须限定在 backfill 窗，或先定义 mdat 的映射规则。 |
| 水位 | `checkpoint(version,end)` 单值、单调取大（`max`） | `search_cursor(covered_until,generation)`，代次递增 | 常驻无法从水位本身判断「是否重放过」，只能靠回执。 |
| 失败后的调度 | backfill 需人工 `retry`；增量每天因 `end` 变化生成新任务、同一段 `start` 再次失败（[`enqueue`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/store.py#L517-L527)） | 失败停在 `saturated_day`，需人工缩窗 | 一个持续 >500 的窗口会让常驻水位永久冻结且每天重复失败。探针 `retry_after_saturation` 记录两次同样的拒绝、水位仍为 0。 |
| 独立真值 | 只有测试替身给的 `count`/`idlist` | `identity_origin` 全序生成 + 集合摘要 | 常驻的「真值」是构造出来的，证明不了覆盖；原型至少能离线重算集合摘要。 |

## 离线回执复算

- 常驻实现：在 `8f78cd2` 导出树上运行 [`probe_resident_pubmed.py`](probe_resident_pubmed.py)，用合成传输替换 `request`，进程内禁用 socket，5 个场景共 6 次 ESearch、全部 `retstart=0`、`retmax=500`，断言全过，`network_requests=0`。[回执](evidence/resident-pubmed-probe.json)
- 常驻离线测试：`python3 -m unittest discover -s inbox -t . -p 'test_*.py'` 结果为 `Ran 99 tests`、`OK (skipped=3)`，0 项失败；3 项跳过是因为需要外部导出树（`RR_TEST_ISSUE21_*`）。与本判定直接相关的两项是 [`test_saturation_and_incomplete_search_never_publish`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/test_inbox.py#L153) 和 [`test_publication_failure_does_not_move_watermark_or_publish_partial_results`](https://github.com/bioinfo-truth/research-radar/blob/8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8/inbox/test_inbox.py#L133)。
- 原型：用 [`verify_pubmed_oracle.py`](verify_pubmed_oracle.py) 只读 `protocol.json` 与两份历史回执，按 `identity_origin` 重算 7 个案例的集合摘要（如 `split` 10,001 条 `51c6607a…`、`transaction` 3 条 `bc41a54c…`），并核对失败原因、`before == after`、拆窗叶、审计事件。62 项检查全过，两份回执逐字节相同。[回执](evidence/pubmed-oracle-check.json)

## 仍缺的正式证据与最小决策

缺口按验收顺序：

1. **独立冻结参考集**：一个真实父窗在冻结时点上完整、可复算的 PMID 清单。现有获准材料里仍没有，[参考集核查](PUBMED-REFERENCE-REVIEW.md)的候选都不满足「独立枚举 + 查询等价 + 时点可比」。
2. **口径映射**：`[crdt]` 到 `History/PubMedPubDate[@PubStatus="entrez"]` 的映射已写草案；增量窗的 `[mdat]` 没有对应规则，按已定范围不进入正式差集，保留为已知限制。`[tiab]`/ATM 的等价性仍无样本证明。
3. **双向差集**：规则已写，但没有一组真实数据跑过；现有 62 项检查都是夹具。

## 已定路径：B（同点新探针批次）

2026-12-10 由 Han 选定 **B**，作为当前推进的参考集路径，A（年度基线快照导出）暂不启动。执行方案见 [同点探针冻结草案](PUBMED-SAME-POINT-PROBE-PLAN.md)。

- **B 能证明**：同一冻结时刻的父窗计数与拆窗计数是否自洽、叶边界是否连续不重叠、1,000 偏移处是否稳定、分页集合是否可重放，以及该时刻的 query translation 与警告原文。
- **B 不能证明**：独立于提供方索引的完整性。两路都读同一实时索引，`U − R` 只能暴露不一致，不能判定谁缺。
- **验收影响**：若只用 B 关闭 PubMed 门禁，等于把「独立冻结真值」降为「同点可复现 + 交叉一致」。这是验收口径变更，需评审方在 #7 明确同意；否则 B 执行后仍需 A 或等价的独立快照补最后一环。
- **执行结果（2026-12-10）**：55 次请求，19,275 个唯一 PMID，六个叶计数自洽、边界重读稳定、最小叶重放一致，判定 `self-consistent`。[结果与分区](PUBMED-SAME-POINT-RESULT.md)

## 已定范围：正式差集只覆盖 backfill 窗

2026-12-10 由 Han 按建议选定：正式双向差集只取 backfill 窗（`[crdt]`）。常驻客户端 backfill 与增量共用同一 `search`，只有增量追加 `[mdat]`，因此 backfill 窗与参考集口径可比，不需要额外的查询翻译规则。

代价要写明：日常增量（`[crdt] OR [mdat]`）是生产主路径，它的完整性**不在**本次正式验收范围内，`[mdat]` 的映射与样本仍缺。若以后要覆盖，需另加预算并先补映射，届时应作为新的范围变更登记，而不是并回本轮结论。

## 本轮边界、偏差与未运行项

- **偏差（必须记录）**：第一次运行探针时方法解析顺序写错（`class Client(PubMed, Transport)`，`request` 解析到 `PubMed.request`），实际走了常驻客户端的真实网络路径，向 `eutils.ncbi.nlm.nih.gov` 发出 **1 次 ESearch 和 1 次 ESummary**（演示主题、14 条命中、无 API 密钥）。该路径不记录尝试次数，成功即返回，最坏情况为每端点 3 次。返回的 14 个公开 PMID 随临时数据库删除，未进入任何判定，也未写入仓库。发现后改为在子类里直接覆盖 `request` 并在进程内禁用 socket，之后所有回执均在零网络条件下生成。这是本轮唯一一次越出「新增检索请求为 0」的边界，特此列出。
- 未运行：真实参考集差集、Resend 沙盒、调度复测（沿用 `99db043` 的四轮原生结果）。未改常驻服务、未改 `m1/literature-inbox`、未启动 M3。
- 门禁状态（2026-12-10 更新）：经 Han 确认接受同点交叉证据口径后，参考侧已满足；U 批采集与 `R` 对账为漏收 0、多收 0、重复 0，其后**产品入口**（`inbox`，提交 `1c32b5c`）在同一父窗实跑 27 次查询，结论相同，两侧为不同代码。PubMed 的编号完整性证据齐备；书目摘要阶段未跑，M2 三项未全部通过，Issue #7 不关闭、PR #10 保持草稿。

## 复现

```bash
git archive 8f78cd2 | tar -x -C /tmp/rr-8f78cd2
python3 research/m2/resilience-gate/real-evidence/probe_resident_pubmed.py \
  --root /tmp/rr-8f78cd2 --commit 8f78cd279ffbd6cabf738e2ebe9c299866838858cec178d8ce67201c8bb10dc8 \
  --out /tmp/resident-pubmed.json
python3 research/m2/resilience-gate/real-evidence/verify_pubmed_oracle.py \
  --out /tmp/pubmed-oracle.json
```
