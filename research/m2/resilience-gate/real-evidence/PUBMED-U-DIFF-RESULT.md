# U 批次采集与 R/U 对账结果

2026-12-10 按 [#7 评论 7591501665](https://github.com/bioinfo-truth/research-radar/issues/7#issuecomment-7591501665) 与 [U 批次授权](PUBMED-U-BATCH-AUTHORIZATION.md)执行一次真实批次，并与已固定的参考清单逐条比对。**结论：两侧完全相同，漏收 0、多收 0、重复 0。**

| 项目 | 参考 `R` | 采集 `U` |
| --- | --- | --- |
| 运行时段（UTC） | 15:30:18–15:30:26 | 15:44:03–15:44:44 |
| 实际查询次数 | 55（其中枚举 31、计数 11、边界 12、重放 1） | **33**（枚举 22、计数 11） |
| 取回条数 / 去重后 | 19,275 / 19,275 | 19,275 / 19,275 |
| 重复数（同侧） | 0 | 0 |
| 集合摘要 | `587b44a5…` | `587b44a5…` |

## 对账

| 指标 | 数量 | 差异列表 |
| --- | ---: | --- |
| 漏收（`R − U`） | **0** | 空 |
| 多收（`U − R`） | **0** | 空 |
| 两侧重复 | **0** | 空 |
| 逐叶计数变动 | 六叶均为 **0** | 空 |

六叶计数（两侧一致）：538 / 1,799 / 3,218 / 5,332 / 3,821 / 4,567，合计 19,275。分类为 `identical`：14 分钟内索引在该父窗上没有可观测变化，两批都完整覆盖且无重叠。

> **2026-12-10 后续：**本轮的 `U` 用的是探针枚举器。产品入口实跑见[产品采集与对账](PUBMED-PRODUCT-COLLECT-RESULT.md)，那一轮与参考侧是不同代码，结论同为 0/0/0。

## 必须说清的局限

**两侧用的是同一套枚举器**（`pubmed_same_point_probe.py`），只是 `U` 跳过了边界与重放阶段。所以这次对账证明的是：

- 同点可复现：同一父窗在两次独立运行中给出逐字节相同的集合；
- 分页稳定：22 页、1,000 偏移、6,000 叶上限的组合不依赖某次运行的偶发状态；
- 拆分一致：独立重算的 11 次计数与 `R` 的窗口划分完全吻合。

它**不**证明实现独立性：同一段分页与拆窗代码在两侧运行，共同的实现缺陷会同时出现在两边而互相抵消。要做到实现独立，`U` 必须来自工作流代码——常驻实现上限 500、原型为夹具实现且 `contract_cap = 10,000` 会撞 deep-offset，两者目前都枚举不了这个父窗。按已确认口径，本项的对账数字成立；若评审方要求「工作流枚举」必须是产品代码，则这一步仍开放。

## 产物

- [U 批次回执](evidence/pubmed-u-2026-12-10/)：`requests.jsonl`、`summary.json`、`pmids.txt`
- [对账报告](evidence/pubmed-u-2026-12-10/comparison.json)：集合、摘要、漏收/多收/重复、逐叶变动、分类
- [参考侧回执](evidence/pubmed-same-point-2026-12-10-done/)
- 器具：[`pubmed_same_point_probe.py`](pubmed_same_point_probe.py)、[`compare_pubmed_sets.py`](compare_pubmed_sets.py)

复现：

```bash
python3 research/m2/resilience-gate/real-evidence/pubmed_same_point_probe.py --live --skip-rechecks \
  --authorization research/m2/resilience-gate/real-evidence/PUBMED-U-BATCH-AUTHORIZATION.md \
  --budget 40 --out /tmp/u
python3 research/m2/resilience-gate/real-evidence/compare_pubmed_sets.py \
  --reference research/m2/resilience-gate/real-evidence/evidence/pubmed-same-point-2026-12-10-done \
  --candidate /tmp/u
```
