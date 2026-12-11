# #36 标准板块隔离试用回执

2026-12-11（香港时间），任务工作树 `efeee127`。固定基线 `6755654a1871072a78bcced4e314ea8ebafaac86f3031bcc174f5bca0886cd6e`，实点代码 `5160042b156d69afdf9a8e5df97b3776db50747690dae3b40dfddfdc55748146`。环境为 Linux x86_64、Python 3.14.4、SQLite 3.46.1、Chrome 155.0.8059.84 和 Poppler 26.01.0。 [原 Issue #36](https://github.com/bioinfo-truth/research-radar/issues/36)

试用从 Antumi 托管浏览器打开本机回环入口。服务使用独立端口、临时 SQLite、两个合成课题与回环 Zotero API 替身，暂停网络采集和跟踪。两课题分别保存同一篇合成文献的收录和略过决定，并预置不同的人工筛选理由。发布状态为隔离试用，生产未部署。 [隔离试用入口](http://127.0.0.1:37243/)

## 浏览器实点

| 动作 | 实际结果 |
| --- | --- |
| 首页侧栏点击「标准」，再点击「粪菌移植相关」和 GB/T 41910-2022 | Antumi 托管浏览器和 Chrome 均通过。侧栏与「我的研究课题」并列。确认正式名称、编号、现行、两个发布单位、发布及实施日期 2022-10-12、核对日期 2026-12-11 和计划号 20213264-T-469。375 像素视口的详情无横向溢出。 |
| 点击正式版依据与关联计划 | 两个链接均到达对应官方地址并返回 HTTP 200。正式登记显示编号与现行状态。计划记录显示计划号与正式标准编号。 |
| 返回收件箱，点击「我的研究课题」并分别打开 A、B | A 显示收录，B 显示略过。各自显示本课题的人工理由。两课题的文献分类均为标准 1、共识 1，分别点入后各显示对应的一条合成文献。 |
| 在 A、B 各自点击「打开 PDF」 | 两次均进入 `/fulltext/1`，HTTP 200、`application/pdf`。Chrome 内置阅读器显示同一页合成正文，截图一致。Zotero 条目 `ARTICL22`、附件 `ATTACH22`，PDF 的 SHA-256 均为 `073fa5d75e6e8a2a9ece47128ce79307d0f2fd55d04fb1b41a572a7c5b80a044`。替身收到的请求均为 GET。实点前后 SQLite 书目、课题决定、人工修订及全文绑定逐行一致，完整性检查为 `ok`。 |

首次浏览器回放中，计划页主文档 HTTP 200，但正文等待超时。复验仅在检查计划页时由 Chrome DevTools 阻止该站点的 JavaScript 请求，读到服务端正文，并另以 `curl` 与网页提取交叉核对。Chrome 155 的 PDF 顶层文档没有测试脚本最初期待的 `embed` 元素，阅读器通过扩展文档加载。复验使用实际导航、MIME、字节散列和阅读器截图判定。

## 来源与核对范围

- 正式版 `GB/T 41910-2022`，2026-12-11 核对官方 HTML 第 431–555 行，使用登记元数据及链接。 [全国标准信息公共服务平台正式登记](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94)
- 计划 `20213264-T-469`，2026-12-11 核对官方 HTML 第 1126–1170 行，登记为已发布并关联 GB/T 41910-2022。试用内容使用计划号及关联事实。草案正文、历史版本对照和正式标准全文未纳入本次核对。 [全国标准信息公共服务平台计划记录](https://std.samr.gov.cn/gb/search/gbDetailed?mode=plan&id=YQeTonu%2FIAA%3D)

## 命令与原始记录

项目的 Antumi 检查按原命令运行。无归档的首轮通过并按现有设置跳过三个旧版恢复用例。随后按 [#21 的固定归档与变量](issue21-upgrade-2026-12-10.md#审查修复复跑) 导出历史版本，对实点代码复跑，162 项主套件和 9 项采集测试全部通过，差异检查通过。

```bash
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

原始材料在任务工作树 `.rr-inbox/issue36/`。`serve_trial.py` 用项目既有合成测试数据接口及 Zotero 替身启动本机试用，`browser.mjs` 以 Chrome DevTools 发送真实鼠标事件。托管浏览器快照在 `antumi-browser.log`，完整 Chrome 实点在 `browser.log`，另外保留三次前序诊断、桌面及移动详情截图、两张 PDF 截图、HTTP 日志、SQLite 前后对账及 `antumi-check-with-archives.log`。真实 Zotero 文库与生产环境未运行。
