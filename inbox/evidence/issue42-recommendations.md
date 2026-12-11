# #42 双课题推荐排序与隔离验收

12 月 11 日在 dr-who-server 的 Research Radar 任务工作树验证，基线为含 #41 的 `1282523ea25f1eeb60e1b271cb7d933cdc51c51cec86bdf8e8d9922140667601`。运行环境为 Python 3.14.4、SQLite 和回环 HTTP。正式库只用于生成只读 SQLite 快照，页面验证使用隔离副本和公开 Crossref 题录。 [#42](https://github.com/bioinfo-truth/research-radar/issues/42) · [#41](https://github.com/bioinfo-truth/research-radar/pull/41)

## 原入口和审查结论

从首页进入「相关推荐」后，页面顶部依次显示「课题优先」和「其他候选」。同一篇可显示两个课题，每个理由附来源和对应字段的原词。仅有题名时标明缺摘要。收件箱的已移出折叠区、人工操作及课题入口仍可使用。 [公开题录页面演示](issue42-recommendations-demo.webp)

使用 `python3 -m inbox --offline --tracking-interval-seconds 0 --port 0 --db <隔离副本>` 分别运行基线和候选版本。核对首页入口、分组、两次刷新、四条课题链接及移出区，再对照 SQLite。页面演示取自同一路由的公开样本响应及样式，以 Chrome 155 渲染。演示画像仅用群落相关公开词，以便同时展示缺摘要的分层研究。正式宽画像回放结果见下面的表。

代码自审核对了当前画像及排除门槛、候选集、两组内的原推荐 ID 降序、证据来源归属和 HTML 转义。规则仅从一条当前命中且未排除的期刊观察取证，可同时引用该观察的题名及摘要。排序按组稳定进行，两个课题同时命中也只展示一张书目卡。渲染文案只报告题录提及的词语。实现未增加持久字段、迁移或写入操作。

## 12 月 9 日原窗口

原始三刊回执为 258/1、218/7、131/6，合计检查 607 条、命中 14 条。沿用 #41 的推荐、课题选入及人工决定，隔离副本没有重做这些决定。 [路线图原始记录](../../ROADMAP.md)

| 样本 | 新版原入口核对 |
| --- | --- |
| 结肠炎模型的宿主免疫与移植 | 炎症性肠病优先。摘要含 `faecal microbiota transplantation` 和 `inflammatory bowel diseases`，方法部分描述在 WT 和 TLR4 缺失小鼠中做移植。保留，课题待筛。 [题录](https://doi.org/10.1186/s40168-022-01296-x) |
| 肥胖青少年多供者定植 | 供受体配型优先。题名含 `multi-donor fecal microbiota transplantation` 和 `Strain engraftment`。保留，课题待筛。 [题录](https://doi.org/10.1186/s40168-021-01060-7) |
| 发病前菌群特征 | 其他候选，可继续打开书目和已选炎症性肠病课题。保留，课题待筛。 [题录](https://doi.org/10.1053/j.gastro.2025.01.004) |
| 菌群稳定性与恢复力综述 | 其他候选，可继续打开书目和已选配型课题。保留，课题待筛。 [题录](https://doi.org/10.1136/gutjnl-2020-321747) |

逐条核对以下 DOI 在两版本都各有一条移出事件，保持原序显示在移出区，未产生课题选入。

| 期刊 | 核对为已移出的 DOI（按原组内顺序） |
| --- | --- |
| Microbiome | `10.1186/s40168-024-02021-6`、`10.1186/s40168-024-01995-7`、`10.1186/s40168-023-01659-y`、`10.1186/s40168-020-00988-6` |
| Gut | `10.1136/gutjnl-2024-333378`、`10.1136/gutjnl-2023-329963`、`10.1136/gutjnl-2022-327365`、`10.1136/gutjnl-2020-321031`、`10.1136/gutjnl-2020-322599`、`10.1136/gutjnl-2015-309728` |

两次刷新前后的完整 SQL 转储相同。两个版本的推荐、选入、阅读决定、共享书目、标识和 Zotero 绑定逐行一致。课题页本身会生成自动初筛缓存，跨版本对账仅允许该缓存出现其既有变化。真实库的正文绑定通过副本逐行对账，合成 Zotero 回归另经两课题链接打开共享 PDF 并核对返回字节。

## 四篇配型参考文献

用 12 月 11 日的 [Crossref 单 DOI 题录](https://api.crossref.org/) 冻结 `title`、`abstract`，沿用原采集适配器清理为页面题名和摘要。四篇均验得原宽画像命中。简单规则用同一题录中的 `donor(s) + engraftment` 或 IBD 相关词与 `FMT/transplantation` 共现。下表记录对应原词和字段。

| PMID | 简单规则 | 页面优先理由与人工判断 |
| --- | --- | --- |
| 35931074 | 两组均未命中 | **配型，题名。** Crossref 摘要缺失。题名的 `strain engraftment` 与 `fecal microbiota transplantation` 给出定植相关性，页面标明「仅题名（缺摘要）」。 [Crossref 题录](https://api.crossref.org/works/10.1016/j.xcrm.2022.100711) |
| 36109637 | 供者＋定植 | **配型，题名。** 题名含 `strain engraftment` 与 FMT，摘要另有 `Donor strain engraftment`，该处复现简单规则。题名的预测对象是移植后菌群组成，页面理由只引用定植与移植。 [Crossref 题录](https://api.crossref.org/works/10.1038/s41591-022-01964-3) |
| 36109636 | 两组均未命中 | **配型，摘要。** 题名只说明 FMT 后菌株动态。摘要含 `Donor strain colonization`，且将 `donor–recipient complementarity` 与菌株种群动态联系起来。页面引用摘要中的 FMT 和供受体互补性，供配型课题复核。 [Crossref 题录](https://api.crossref.org/works/10.1038/s41591-022-01913-0) |
| 40168084 | 炎症性肠病＋移植 | **两个课题，题名。** 题名同时给出 `Patient–donor similarity`、FMT、`ulcerative colitis`。理由分别指出患者与供者相似性、溃疡性结肠炎。 [Crossref 题录](https://api.crossref.org/works/10.1093/ecco-jcc/jjaf054) |

## 独立固定样本与误差

12 月 10 日存档回执为 712/19。复查时 Gastroenterology 为 333/1，Gut 为 236/8，Microbiome 请求收到 HTTP 429。因此本轮按固定独立样本验收，取回执公开的三个 DOI，另加一个窗口外误排探针。四篇与 12 月 9 日样本不重合。这组样本用于逐例检查。 [12 月 10 日原回执](https://github.com/bioinfo-truth/research-radar/issues/32#issuecomment-7613024527)

| 独立样本 | 原宽画像回放与误差 |
| --- | --- |
| 绿茶多酚处理小鼠的菌群移植 | **炎症性肠病优先。** 摘要含 FMT 和 `inflammatory bowel disease`，方法是将材料移植至 DSS 处理小鼠。理由限定于题录相关性，可作为机制线索。 [Crossref 题录](https://api.crossref.org/works/10.1186/s40168-021-01115-9) |
| 粪便库国际共识 | **其他候选。** 题名和摘要谈 FMT，摘要谈供者筛查。网页可打开共识书目。 [Crossref 题录](https://api.crossref.org/works/10.1136/gutjnl-2019-319548) |
| 按琥珀酸代谢型对肠道菌群分层 | **当前题录未获原宽画像命中。** 回执将它列在普通组。本次单 DOI 的 Crossref 摘要缺失，题名也缺移植词。在公开演示画像中它可进入其他候选并标明缺摘要。此次无法确认回执与当前字段之间的具体差异。 [Crossref 题录](https://api.crossref.org/works/10.1186/s40168-024-01897-8) |
| 免疫检查点抑制剂相关结肠炎 | **其他候选。** 原轮因 FMT 和结肠炎共现而误入炎症性肠病优先。复验的 Crossref 题名明确指向免疫治疗相关不良反应，且缺摘要，页面现保留书目和「仅题名（缺摘要）」提示。 [Crossref 题录](https://api.crossref.org/works/10.1038/s41591-018-0238-9) · [期刊原文](https://www.nature.com/articles/s41591-018-0238-9) |

## PR #43 评审复验

对同一条题录明确写有免疫检查点抑制剂相关结肠炎的情况，炎症性肠病组需要另有明确的 IBD、溃疡性结肠炎或克罗恩病词语。未触及其他结肠炎病因和配型分支。复用冻结的 Crossref 字段从原路由复验，`10.1038/s41591-018-0238-9` 进入其他候选，PMID `40168084` 仍进入两个课题优先，显示原有相似性和溃疡性结肠炎理由。12 月 9 日原窗口再次通过读写对账，四个 PMID 的宽画像及简单规则复现结果一致。 [评审意见](https://github.com/bioinfo-truth/research-radar/pull/43#issuecomment-7613459610)

## 检查与状态

```bash
test -f inbox/__main__.py && python3 -m unittest discover -v && \
  python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

隔离验收通过。评审修订增加一项路由回归，项目门禁覆盖 165 项收件箱测试（其中 3 项按默认环境跳过）和 9 项采集测试。原轮另用 #21 的三个固定历史归档复跑 16 项维护测试，覆盖默认跳过项。合并状态在关联 PR 记录，生产画像、采集规模、调度和常驻入口切换超出本事项范围。 [历史归档说明](issue21-upgrade-2026-12-10.md#审查修复复跑)
