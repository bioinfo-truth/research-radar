# #49 Zotero 后台构造验收

2026-12-11。在 Linux x86_64 任务 worktree 中，从基线
`19f419fd3cd02f45633f9bd252ca418293dd9a339a3f0f3dab14a4165e29b4a1`
运行 Python 3.14.4、SQLite 3.46.1、Poppler 26.01.0。收件箱与 Zotero API 替身均监听回环地址，输入为临时 SQLite 库、合成书目和合成 PDF。期刊名称及 ISSN 取自仓库的公开订阅记录。 [三刊记录](issue32-subscriptions.md)

| 场景 | 隔离验证结果 |
| --- | --- |
| 导航与期刊 | 首页 `/` 经 `/monitoring` 显示 Gastroenterology、Gut、Microbiome，并可到达 `/monitoring/zotero`。 |
| 共享书目与历史范围 | 双课题收录同一篇，课题修订后仍显示历史收录。两个课题各自可辨认，共享书目和 PDF 各有一个链接。书目链接路径在回环 Zotero API 替身中解析到原条目。课题 B 的另一篇仅显示条目及全文缺失。 |
| 显式打开 | `/fulltext/<work_id>` 返回 HTTP 200，响应 PDF 与合成原件字节一致。合成原件 1 页，SHA-256 为 `073fa5d75e6e8a2a9ece47128ce79307d0f2fd55d04fb1b41a572a7c5b80a044`。模拟源端移除文件后，列表仍显示已存记录，点击实际返回 404，刷新列表后入口消失。原收录页仍显示同步和免费获取表单。 |
| 决定与身份保护 | 构造未配置、未绑定、其他库、PMID 过期、文献身份冲突、Zotero 绑定冲突、仅有冲突收录决定、待筛、略过、无课题关联、带参数的受限链接。受限样例未生成对应打开链接，直接 PDF 请求返回 404，未发出 Zotero 请求。另一课题有无冲突收录时，仍可打开共享 PDF。 |
| 只读与公开字段 | 连续读取页面结果一致，SQLite 全库 SQL 快照、Zotero 调用记录保持一致，未运行初筛、免费获取或唤醒同步。后台未显示 POST 表单、令牌、附件键、敏感详情或带参数的受限链接。 |

`inbox/test_zotero.py` 中的两项 `test_monitoring_zotero_*` 专项回归均通过。
本阶段验收合成样例。两个授权真实副本由独立验证员在交付提交上实点。 [#46 验收来源](https://github.com/bioinfo-truth/research-radar/issues/46#issuecomment-7614574966)

## 完整回归

从仓库归档 `183bb285`、`aa1bbbad` 和 `0a822c5c`，按 #21 记录设置三个旧版测试目录后执行以下命令。 [固定归档与环境变量](issue21-upgrade-2026-12-10.md)

```sh
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

命令退出 0。默认发现套件通过 172 项，含本次新增的两项。M0 采集套件通过 9 项，两套合计失败 0 项、跳过 0 项。三个旧版升级用例随完整回归运行并通过。

## 原提交的独立隔离验收

2026-12-11 UTC，独立测试验证工单 `777425be-ecb9-46c1-8e49-e4c0bf04f2c6` 在原授权 Linux x86_64 主机验证
`4b870a52597f12f6e5a65f40cb14829225250d883f338406e715c1b1b4554c56`。公开源回执 SHA-256 为
`86a05a3a25c87db143afd774ecfaf010e9b16c7161c92cfcb71383c6caa325dd`。
工作树开始与结束均干净，受测提交未移动。

| 场景 | 独立验证员实际观察 |
| --- | --- |
| 导航 | 在合成库和获准留存库均从首页点击「监测与配置」，核对 Gastroenterology、Gut、Microbiome，再点击 Zotero 后台。三个页面均为 HTTP 200。 |
| 真实样例 A | 点击书目链接，目标与原绑定一致。通过隔离实例的 `/fulltext/<work_id>` 点击得到 HTTP 200、`application/pdf`、10 页，SHA-256 与 #46 对应原摘要一致。 |
| 真实样例 B | 点击书目链接，目标与原绑定一致。同一全文路由得到 HTTP 200、`application/pdf`、15 页，SHA-256 与 #46 对应原摘要一致。 |
| 合成与只读 | 跨课题共享、仅条目、未绑定、其他库、决定及身份冲突和可见范围通过。共享 PDF HTTP 200、1 页，字节与合成原件一致。11 次受限全文请求均为 404。重复后台 GET 前后数据库快照一致，Zotero、免费获取与同步均未触发。 |
| 完整回归 | 指定命令使用 #21 三份固定历史归档，退出 0。默认套件 172 项通过，M0 9 项通过，失败 0、跳过 0，工作区及暂存差异检查通过。 |

Chrome 直连回环超时。独立验证员通过 Chrome DevTools 渲染页面并鼠标实点，由本机 Node.js HTTP 桥接按点击发出回环请求，另用 Python HTTP 客户端沿链接复核两份 PDF。Chrome 原生联网导航与 PDF 查看器渲染未验证。留存材料未发现可隔离回放的真实条目服务响应，本轮未向两条书目链接的目的服务发出 GET，故目的服务 HTTP 响应未验证。生产端点未参与。 [#46 原验收](https://github.com/bioinfo-truth/research-radar/issues/46#issuecomment-7614574966)

## 独立审查修复验证

2026-12-11 UTC，Linux x86_64、Python 3.14.4、SQLite 3.46.1、Poppler 26.01.0、Git 2.53.0。
以原独立验收提交为父提交。本轮受测代码和测试树为
`a8cc7ca0fa87abb63cc675eec65c1c4af681e387d0210a51017885f5695d8ed4`，该树生成时尚未纳入这份验证记录。
输入为临时合成 SQLite 数据库、回环 Zotero API 替身和合成 PDF。

| 审查项 | 本轮验证 |
| --- | --- |
| 当前个人库 | 用库 ID、条目键、DOI 和 PMID 均匹配的两份绑定，分别保存正确与错误用户名。后台 GET 无 Zotero 调用。显式点击各发一个当前库条目读取请求，对照响应的个人库类型和 ID，从规范资料库地址构造目标。两次均为 HTTP 303，指向同一正确条目地址，数据库快照一致。替身返回其他用户库 ID 时为 HTTP 404。组库原链接和跨课题单一条目链接在共享回归中通过。 |
| 已存与并发绑定冲突 | 初始为 `ready` 且同时有合法键和候选冲突时，后台隐藏链接，直接打开 HTTP 404，Zotero 请求数为 0。实际读回合成 PDF 后，在响应前分别注入候选冲突、条目键改变、附件键改变，三次均为 HTTP 404，未覆盖变化后的记录。恢复绑定后响应 HTTP 200，PDF 字节与原件一致。 |
| 同名课题 | 同一篇论文保留主题 A、B 标识且只显示一条条目和全文入口。仅 B 的决定冲突时仅 B 标为「决定待核」，A 的有效收录仍允许打开共享 PDF。 |

将同一份回归测试放入原提交的独立归档复跑，四项均复现问题，共 7 个失败断言。错误用户名进入页面链接，初始冲突发出 Zotero 请求，读取期间出现候选冲突或条目键、附件键变化时仍返回 PDF，页面缺少 A/B 标识。首次反例运行另有夹具恢复错误，最终使用 `finally` 恢复各子场景原绑定。修复后 `inbox.test_zotero.ZoteroTest` 下四项聚焦回归通过。

按 #21 设置 `RR_TEST_ISSUE21_OLD_ROOT`、`RR_TEST_ISSUE21_CITATIONS_ROOT`、`RR_TEST_ISSUE21_TRIAGE_ROOT`，分别指向固定版本 `183bb285`、`aa1bbbad`、`0a822c5c` 的本地归档。清洁进程环境运行上文完整回归命令，退出 0。默认套件 174 项通过，含三项历史升级与四项聚焦回归，M0 9 项通过，两套均无失败或跳过。工作区和暂存差异检查通过。 [#21 固定归档](issue21-upgrade-2026-12-10.md#审查修复复跑)

个人库网页地址依据 Zotero Web API v3 的当前条目响应生成，列表渲染只读本机绑定。数字 ID 用于定位和核对 API 文库。网页用户名格式于 2026-12-11 参照 Zotero Data Server 固定提交 `97267cbee6441350b66baff4c34e1f8f9833118a` 的 `model/Utilities.inc.php` 第 94–100 行（AGPL-3.0-or-later），仅阅读资料。 [Zotero Web API v3](https://www.zotero.org/support/dev/web_api/v3/basics#user_and_group_library_urls) · [Zotero Web Library 规范链接说明](https://forums.zotero.org/discussion/101169/zotero-http-links-result-in-page-not-found) · [固定源码](https://github.com/zotero/dataserver/blob/97267cbee6441350b66baff4c34e1f8f9833118a/model/Utilities.inc.php#L94-L100)

本轮未重跑两份真实 PDF 与真实书目点击，也未访问真实条目目的服务。上节独立回执对应原提交。修复提交待独立复核。

## 上一轮交付版本的独立隔离验收

2026-12-11 香港时间，独立测试验证工单 `43a6834b-47d4-42f6-a79c-ef3594de26c4` 验证了
`9cad5e2401474280c1e380586bf258caaeb0a0953018b94a911da60e31e181c3`。
公开源回执 SHA-256 为 `0970fbffa78534a9f44d897b6a9f2d45ee8cab2030470a3a6d07c5a234679493`。

| 场景 | 独立验证员实际观察 |
| --- | --- |
| 授权样例 A | 实点个人库 `/zotero-item/<work_id>` 返回本地 HTTP 303，`Location` 目标与原绑定匹配。实点 `/fulltext/<work_id>` 返回 HTTP 200、`application/pdf`、10 页，响应 SHA-256 与 #46 原摘要匹配。 |
| 授权样例 B | 同一书目路由返回本地 HTTP 303，`Location` 目标与另一条原绑定匹配。同一全文路由返回 HTTP 200、`application/pdf`、15 页，响应 SHA-256 与 #46 原摘要匹配。 |
| 构造、回归及只读 | 核对三刊导航、个人和组库、同名课题共享、可见范围、已有冲突及成功读取期间出现的绑定变化。重复后台 GET 的 SQLite 快照保持一致。指定命令使用 #21 固定归档，默认套件 174 项、M0 9 项通过，无失败或跳过。 |

书目和附件元数据由离线 API 替身提供，PDF 字节来自获准的原地留存副本。Chrome DevTools 渲染应用页面并实点，由本机 HTTP 桥接采集回环响应，Poppler 核对 PDF 页数。书目验证止于本地 303。真实 Zotero 目的服务、当前远端状态、Chrome 原生导航和 PDF 查看器渲染均未验证，生产端点未访问。 [#46 原验收](https://github.com/bioinfo-truth/research-radar/issues/46#issuecomment-7614574966)

## 公开组库链接和失败响应复审

2026-12-11 香港时间，以 `9cad5e2401474280c1e380586bf258caaeb0a0953018b94a911da60e31e181c3`
为父提交。Linux x86_64、Python 3.14.4、SQLite 3.46.1、Poppler 26.01.0。验证使用临时合成 SQLite 数据库、回环 HTTP 服务和合成 PDF。

| 项目 | 结果 |
| --- | --- |
| 两处组库入口 | 通过。回环 Web API 按固定上游源码的 `links.alternate.href` 和 `type: text/html` 返回公开组库 slug，运行正常同步后确认原 URL 入库。`/monitoring/zotero` 和 `/?filter=included` 均呈现当前数字组 ID 及已绑定条目键的链接。裸数字 ID 及历史数字 ID 加 slug 格式均通过。其他数字组 ID、其他条目键、文件路径、查询、片段、其他主机及带用户信息的地址均无条目入口。列表请求期间 Zotero 调用记录和绑定行保持一致。 |
| 个人库书目打开 | 通过。正确及过期保存用户名均以当前 API 文库地址返回 303，目标匹配。429 返回 `Retry-After: 11`，503 的 HTTP 日期换算为 `Retry-After: 13`，无效头和网络断开返回 503 且省略 `Retry-After`。恢复后返回 303。其他库、身份不符、源端 404 和源端 403 均返回本地 404。响应不带错误重定向，前后 SQLite 快照一致。 |
| PDF 失败写入 | 隔离探针已复现。在回环文件读取确实返回 404 后、写失败状态前，分别只改变候选冲突、条目键或附件键而不增加修订。三个请求均返回 404，但均把最新绑定标记为 `unreadable` 并清空附件键。稳定绑定的 404 按现有行为标记为 `unreadable` 并清空附件键。写入位于 `inbox/zotero.py` 的 `ZoteroSync.open_pdf`，当前文件范围之外，仍需在该事务内接入现有绑定核对。 |

于 2026-12-11 核对 Zotero Data Server `97267cbee6441350b66baff4c34e1f8f9833118a`（AGPL-3.0-or-later）的 `model/Item.inc.php` 第 4141–4160 行、`model/URI.inc.php` 第 68–82 行及 `model/Group.inc.php` 第 74–78 行，分别确认响应 JSON、网页条目路径及公开组 slug。数字组 ID 网页路径依据 Zotero 团队的链接说明。所引源码仅供阅读。 [条目 JSON](https://github.com/zotero/dataserver/blob/97267cbee6441350b66baff4c34e1f8f9833118a/model/Item.inc.php#L4141-L4160) · [网页路径](https://github.com/zotero/dataserver/blob/97267cbee6441350b66baff4c34e1f8f9833118a/model/URI.inc.php#L68-L82) · [组库 slug](https://github.com/zotero/dataserver/blob/97267cbee6441350b66baff4c34e1f8f9833118a/model/Group.inc.php#L74-L78) · [数字组 ID 网页链接](https://forums.zotero.org/discussion/123787/group-item-and-note-urls-are-they-stable)

在父提交的独立归档中运行新增组库和扩充后的个人库回归，共复现 6 个失败断言。当前代码及测试的 Git 树为 `0e948466844ffd473eb8d7ba57bece013f5a3efa9548feaca8539ed6b4e72d2c`，记录此结果前生成。使用 `python3 -m unittest -v` 跑八项聚焦回归，覆盖组库链接、个人库重试、共享库、可见范围、PDF 成功读取的并发保护、稳定绑定下的文件缺失、网络失败及上游限流，全部通过。PDF 失败后的并发探针另行运行，三项断言失败如表所示。

按 #21 的三个固定完整版本设置 `RR_TEST_ISSUE21_OLD_ROOT`、`RR_TEST_ISSUE21_CITATIONS_ROOT` 和 `RR_TEST_ISSUE21_TRIAGE_ROOT`。运行 `test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check`，退出 0。默认套件 175 项、M0 9 项通过，含三项开启归档后运行的历史升级验证，两套均无失败、错误或跳过。另检查暂存差异通过。 [#21 固定归档](issue21-upgrade-2026-12-10.md#审查修复复跑)

上节两份真实 PDF 和书目的实点未重跑，真实 Zotero 网页服务及生产端点未参与本轮验证。

## PDF 失败写入的并发复验

2026-12-11 香港时间，基于 `cc6548e03aca88f1b1d38912ff766c185642aa114054f9f7f68da1406f744aef` 接续修复复审第 2 项。环境沿用上节的 Linux、Python、SQLite 和 Poppler，故障注入使用临时 SQLite、回环服务和合成 PDF。

沿用 `ZoteroSync.open_pdf` 的既有读取和状态更新路径。失败写入在 `Store.connection(write=True)` 的 `BEGIN IMMEDIATE` 事务内核对原有修订、状态、可见范围和文献身份，并比较实际用于读取的库、条目键、附件键、候选冲突及 PMID/DOI 绑定。比较与写入使用同一连接。发生变化时，本次请求按全文不可用返回，数据库保留较新的记录。

| 场景 | 复验结果 |
| --- | --- |
| 文件读取确实返回 404，随后改变候选冲突、条目键或附件键，修订不变 | 新回归在父版本上复现三次错误写入。修复后应用均返回 HTTP 404，响应为 `text/plain`，逐场景核对完整 SQLite 行均与并发变更后的值一致。 |
| 绑定稳定，文件读取确实返回 404 | 应用返回 HTTP 404 并报告文件缺失。数据库行进入 `unreadable`，清空原附件键并记录核对结果，其他字段保持原值。 |
| 成功读取及临时错误 | 原回归通过。读取成功后遇绑定变化仍返回 HTTP 404，恢复有效绑定后返回原合成 PDF。临时错误的重试状态及已有绑定检查通过。 |

本轮受测代码和测试的 Git 树为 `a66efc64e1c812a8a92aa225a7ed9d7bca467e0541f8edfb45776ecd370efa10`，生成时尚未纳入本节记录。通过 `python3 -m unittest -v` 运行七项聚焦回归，覆盖上述 PDF 场景以及已交付的公开组库链接和个人库重试，全部通过。真实授权副本与 Zotero 目的服务的验证范围沿用上节记录。

重新从三个 #21 固定版本导出归档，设置上节三个环境变量，执行上节完整命令，退出 0。默认套件 176 项、M0 9 项均通过，无失败、错误或跳过。三个历史升级用例均实际运行并通过。工作区及暂存差异检查通过。 [#21 固定归档](issue21-upgrade-2026-12-10.md#审查修复复跑)
