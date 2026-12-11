# #76 三个标准方向隔离验收

2026-12-11（香港时间）。[原 Issue #76](https://github.com/bioinfo-truth/research-radar/issues/76)，基线 `08f073897ef5d38813bdf6d8ca78d7a4d2b1b64ffc51521c5ac245422d611df2`（#77 仅改路线图）。实点及独立审查的功能提交 `3bd2c309cd021c3d6ed7339b196cb2e5fea26c1a660f6b6df9bacac03306b6b3`。环境：Linux、Python 3.14.4、SQLite 3.46.1、Chrome 155.0.8059.84、Node 22.22.3。采用 #72 的 `version_fixture`：临时 SQLite、两个合成课题、三条独立回环入口（负责人、读者 1、读者 2）、回环 Zotero 替身；关闭网络采集与跟踪。不连接生产服务。

## 导航与官方依据

| 侧栏方向 | 实际路径（目录 → 详情） | 核对内容 |
| --- | --- | --- |
| 粪菌移植相关 | `/standards/fecal-transplant` → `/standards/fecal-transplant/gb-t-41910-2022` | GB/T 41910-2022；中国国家标准现行；国家市场监督管理总局、国家标准化管理委员会；发布与实施 2022-10-12；适用范围按登记题名概述；保持正式版和关联计划链接。 |
| 益生菌相关 | `/standards/probiotics` → `/standards/probiotics/bs-iso-19344-2015` | BS ISO 19344:2015；BSI；2015-12-31；Current 仅指英国版；等同采用 ISO 19344:2015；乳及乳制品中发酵剂、益生菌和发酵产品的乳酸菌流式计数。 |
| 肠菌检测 | `/standards/gut-testing` → `/standards/gut-testing/pd-cen-ts-17626-2021` | PD CEN/TS 17626:2021；技术规范；BSI；2021-05-31；Current 仅指 BSI 目录的该版本；含人体粪便在内的样本用于微生物组 DNA 检测前质量控制。 |

本轮核对日期 2026-12-11，保留常量中的固定版本及公开目录链接，使用元数据事实和中文概述，未复制或存储标准全文。发布方页面的版权仍归各发布方。

- [全国标准信息公共服务平台](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94)：网页提取第 5–38 行确认正式编号、题名、状态、日期及发布方。适用范围仅按官方登记题名概述，不推断全文条款；关联计划沿用 [#36 已核对依据](issue36-standards.md)。
- [BSI 官方目录 BS ISO 19344:2015](https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry)：网页提取第 10–24、35、67–78 行确认版本、日期、Current、等同采用关系及发布者，范围按目录题名概述；对照 [#36 回执 7624769508](https://github.com/bioinfo-truth/research-radar/issues/36#issuecomment-7624769508)。不推断国际版现行状态。
- [BSI 官方目录 PD CEN/TS 17626:2021](https://knowledge.bsigroup.com/products/molecular-in-vitro-diagnostic-examinations-specifications-for-pre-examination-processes-for-human-specimen-isolated-microbiome-dna)：网页提取第 10–35、76–87 行确认完整编号、日期、Current、范围摘要及发布者；对照 [#36 回执 7625016839](https://github.com/bioinfo-truth/research-radar/issues/36#issuecomment-7625016839)。回执中的 DOI `10.3403/30401982` 在本轮网页提取工具中未能打开，直接 BSI 目录页面可读，因此详情使用 BSI 直达地址。保留技术规范类别，不扩展至测序结果分析、临床解释或诊断阈值。

## 隔离实点与读者权限

Chrome DevTools 鼠标事件实际点击：负责人、课题 1 读者、课题 2 读者分别从首页侧栏逐一进入三个方向、详情、所属方向、返回收件箱，共 9 条路径均成功。详情编号及发布方链接目标检查通过，三条官方目录通过上述网页提取独立核对（未在本地浏览器再次打开外站正文）。375 像素视口三份详情无横向溢出。原 `/standards/fecal-transplant/gb-t-41910-2022` 保持有效，`/standards` 总目录也保留。

- 负责人和课题 2 读者均从课题 2 的「标准 4」筛选打开原精确版本直达：`/?filter=all&topic=2&type=standard` → `/standards/fecal-transplant/gb-t-41910-2022?topic=2&scope=current&filter=all&arrival=all&type=standard` →「返回原课题」原筛选地址。HTTP 回归覆盖历史累计、收录筛选、自动/人工分类以及 PDF 绑定。
- 课题 1 读者首页不显示课题 2 及其全文入口。HTTP 测试使用独立的两个带私有记录的合成课题：两个读者均可浏览同一公开目录（总目录、三个方向和三个详情的 HTML 一致），不能访问对方课题或对方上下文的目录/版本链接，返回 404；不显示对方书目、题名、课题、理由及采集记录，写请求仍拒绝。既有权限条件和 `__main__.py` 路由未改，目录页由已有 `STANDARDS_PAGES` 白名单覆盖。
- 浏览器第一次实点导航均通过，但 SQLite 全量 dump 对账失败：仅预热了负责人课题 2 首页，负责人课题 1 首次浏览触发既有自动初筛。保留首轮记录，不作为不变性验收依据。使用新临时库，在对账基准前预热两个课题后复跑全部实点，SQLite 全量 dump 前后完全一致，完整性 `ok`、外键检查为空，Zotero 替身无非 GET 请求。专项 #72 测试也验证原筛选返回及既有数据不变。

## 审查与测试

独立审查通过单独的 Codex CLI review（gpt-6.2-sol，read-only sandbox）对功能差异执行；结论为标准导航、课题隔离及既有版本直达无可操作回归。该审查环境无法创建测试临时目录，初次尝试独立执行专项测试未运行成功；读取了主会话已有四项通过记录并执行差异检查。其审查结论不替代发布方依据核对及本会话独立执行的下列测试。

```bash
python3 -m unittest inbox.test_standards inbox.test_read_scope.ReadScopeTest.test_readers_view_one_topic_and_cannot_write -v
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

四项专项测试通过。Antumi 原配置整链命令退出码 0：主套件 221 项（218 通过、3 项因未指定历史归档根目录而跳过，205.437 秒），采集套件 9 项全部通过，差异检查通过。按 [#21 固定历史归档与变量](issue21-upgrade-2026-12-10.md#审查修复复跑) 从本仓库导出三个历史版本，复跑 `inbox.test_maintenance` 16 项全部通过，覆盖未配置历史归档时跳过的三个用例，合计主套件 221 项均有通过记录。

隔离原始记录保留在当前工作树忽略目录 `.rr-inbox/issue76/`：`targeted.log`、`serve_trial.py`、`browser.mjs`、`browser.log`、`server.log`、9 张详情截图、`browser-first.log`、`server-first.log`、`independent-review.log`、`archived-tests.log`。不将临时数据库、浏览器配置、日志或截图公开提交。

本轮为隔离交付，未生产部署，未切换真实入口，未增加参考物质、标准全文、持续采集、生产数据操作或新的课题版本匹配规则。
