# #72 课题标准文献版本直达隔离试用回执

2026-12-11（香港时间）。[原 Issue #72](https://github.com/bioinfo-truth/research-radar/issues/72)，基线 `086d307`（#73 路线图），目标 main。此回执包含[原卡自动分类漏链复现](https://github.com/bioinfo-truth/research-radar/issues/72#issuecomment-7624775540)的修正复验。环境：Linux、Python 3.14.4、SQLite 3.46.1、Chrome 155.0.8059.84；临时 SQLite、回环 HTTP、回环 Zotero 替身，采集与跟踪关闭。

## 匹配范围及夹具

仅复用 [#36 已核对的标准元数据及来源](issue36-standards.md)。链接由当前课题可见条目渲染，依据当前生效的一级类型（自动或人工）、已解析的书目身份与明确版本题名。题名须是完整编号（可带正式名称及常见分隔符、国家标准前缀），不做子串、相似度、日期或计划号推断；身份待核或历史归并待核不匹配。没有新增标准、数据库字段或草案状态。

以下书目是**隔离夹具**，不是实际采集记录；不同年份样例也不代表真实存在的历史版本。五条均使用合成 PMID、夹具期刊和同一夹具发表日期。

| 夹具题名 | 当前一级类型 | 负责人 / 课题 2 读者 |
| --- | --- | --- |
| 国家标准 GB/T 41910-2022 洗涤粪菌质量控制和粪菌样本分级 | 标准（自动，无人工修订） | 唯一命中，显示完整编号及直达入口 |
| GB/T 41910-2021 洗涤粪菌质量控制和粪菌样本分级 | 标准（人工） | 不匹配 |
| 20213264-T-469 洗涤粪菌质量控制和粪菌样本分级 | 标准（人工） | 不匹配 |
| 洗涤粪菌质量控制和粪菌样本分级 | 标准（人工） | 不匹配（仅题名） |
| 专家共识：参考 GB/T 41910-2022 洗涤粪菌质量控制和粪菌样本分级 | 共识（人工） | 不匹配 |

## Chrome 实点与回归

- 在负责人和课题 2 单课题读者入口分别打开「夹具课题 2」，点击「标准 4」。四条标准中仅精确正例出现「查看标准版本及官方依据 · GB/T 41910-2022」。点击进入既有详情，显示正式名称、完整编号、现行、发布与实施日期 2022-10-12、既有正式版依据和关联计划。
- 两种角色分别点击正式版依据，实际抵达 [全国标准信息公共服务平台](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94)，主文档 HTTP 200，正文包含 41910。浏览器后退到详情，再点击「返回原课题」，回到课题 2 的标准筛选；点击「共识 1」，仅引用编号的共识无版本入口。
- 课题 1 读者的标准筛选无匹配入口。HTTP 回归中，两角色访问既有无上下文标准详情均为 200；课题 1 读者请求课题 2、带课题 2 上下文的版本 URL 或其全文 URL 均为 404。课题 2 读者请求课题 1 上下文同样为 404。
- **原卡复现复验：** 精确正例初始是自动分类「标准（题名及出版类型规则）」，而非人工修订。负责人在 Chrome 展开该条目的分类编辑器，主类型改为「共识」并实点「保存共享分类」。刷新负责人和课题 2 读者后，入口均消失，计数由标准 4 / 共识 1 变为标准 3 / 共识 2，总数仍为 5，既有全文入口保留。回归进一步核对人工重判为标准后恢复入口。
- HTTP 回归还核对历史累计、收录筛选、原课题返回，原人工筛选理由、收录决定、PDF 绑定与 PDF 字节（合成 PDF）。预热既有自动初筛后，点击前后 SQLite 全量 dump 一致，完整性检查 `ok`、外键检查为空，Zotero 替身请求均为 GET。改判后原人工筛选理由、收录及 PDF 字节仍一致。

实点路径：

```text
/?topic=2
  → /?filter=all&topic=2&type=standard
  → /standards/fecal-transplant/gb-t-41910-2022?topic=2&scope=current&filter=all&arrival=all&type=standard
  → 正式版依据（官方登记，HTTP 200）
  → 浏览器后退
  → 返回原课题 /?filter=all&topic=2&type=standard
```

## 复现命令与原始记录

夹具构造和 HTTP 断言见 `inbox/test_standards.py` 的 `version_fixture` 与 `StandardsTest`。Chrome 通过独立临时浏览器配置和 DevTools 鼠标事件实点，详情及改判前后截图、HTTP 日志、浏览器回执保留于工作树忽略目录 `.rr-inbox/issue72/`（`serve_trial.py`、`browser.mjs`、`browser.log`、`server.log` 等）；初次手动分类前置的诊断记录另存为 `*-pre-correction.log`，不作为最终验收依据。

```bash
python3 -m unittest inbox.test_standards -v
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

专项标准测试 3 项通过。

Antumi 原配置整链命令退出码 0：主套件共 221 项（218 通过，3 项因未指定历史归档根目录而跳过），采集套件 9 项通过，差异检查通过。按 [#21 固定历史归档](issue21-upgrade-2026-12-10.md#审查修复复跑) 自本仓库导出三个已审查的历史版本，单独复跑上述三个跳过用例，均通过；合计主套件 221 项均有通过记录。原始日志分别为 `main-tests.log`、`collection-tests.log`、`archived-tests.log`。

本轮状态为隔离交付，未部署生产；未使用真实课题库或 Zotero 文库，未扩充标准目录。关联计划地址及元数据沿用 #36，本轮浏览器实点正式版依据，未重新访问计划正文。
