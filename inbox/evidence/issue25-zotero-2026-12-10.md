# Issue #25 Zotero 接入试用回执

2026-12-10 UTC 在开发任务 worktree 执行。基线为 `m1/literature-inbox` 的 `ddb92a8d92b896a1a31c77856a8991bbda071ce9bbc9ff91f74b12034ab7bef7`。使用 Linux、Python 3.14.4、SQLite 3.46.1、Git 2.53.0 和 Poppler `pdfinfo` 26.01.0。GitHub 正文的范围及验收用于本回执。 [Issue #25](https://github.com/bioinfo-truth/research-radar/issues/25)

## 隔离结果

用临时 SQLite、真实收件箱 HTTP 和回环 Zotero API 协议替身。收件箱使用正式同步和 PDF 核验代码，接收合成 PubMed 与 Europe PMC 响应。Zotero 条目、文件存储和免费获取由测试替身提供。合成输入为 PMID `900000000`、DOI `10.5555/radar25`、冲突 DOI `10.5555/radar25-other` 和一页 PDF。已有条目与附件的测试键为 `ARTICL22` 和 `ATTACH22`。

下表各计数依次为书目、PDF 附件记录、已有可读文件的附件、求助请求。求助计数基于协议替身的请求记录。安装包另外用源码检查确认免费命令的退出条件。

| 场景 | 前 → 后 | 结果 |
| --- | --- | --- |
| PubMed 与 Europe PMC 两条发现路径，已有 PDF | `1/1/1/0 → 1/1/1/0` | 通过。只读模式只有 GET。页面显示同一 Zotero 键和两条路径。打开返回 HTTP 200、application/pdf 和原 PDF 字节。模拟移除原文件后打开返回 404，刷新显示当前无法核验。 |
| 已有书目缺 PDF，点击免费获取，再补同步 | `1/0/0/0 → 1/1/1/0` | 通过。合成免费获取一次，创建一个附件并能读回。同一操作重做仍是一个附件和一个文件。CLI 适配器用合成可执行文件核对参数、独立配置、DOI 核验和散列。 |
| DOI/PMID 不一致或重复命中 | `1/0/0/0 → 1/0/0/0` | 通过。首次冲突保留原记录。另模拟重复命中和本地候选身份冲突，均待核。已有不可读 PDF 保留为一条附件，补同步无创建。 |
| 链接文件 | `1/1/0/0 → 1/1/0/0` | 通过。模拟元数据指向授权根中的真实合成文件时可读取。替换为越出根目录的链接后打开失败。此行文件计数仅计替身 Storage。 |
| 进程退出并依次重开 | `0/0/0/0 → 0/0/0/0 → 1/0/0/0 → 1/1/0/0 → 1/1/1/0` | 通过。退出点为首次外写前、书目写成功后、附件记录写成功后、文件登记成功后。各次退出码 73，保存的收录决定和两条路径可查。补同步完成后为 `1/1/1/0`，无再次免费获取。 |
| 两实例并发创建书目 | `0/0/0/0 → 1/0/0/0` | 通过。模拟同时据同一文库版本发起写入，一方收到 412；补同步后共用同一键。 |
| 两实例并发创建附件 | `1/0/0/0 → 1/1/1/0` | 通过。两实例可能各做一次免费查询，只有一个附件注册且只有一个文件，求助 0。双方补同步后均可打开。 |
| 权限拒绝 | `0/0/0/0 → 0/0/0/0` | 通过。替身拒绝访问后当前进程暂停 Zotero 访问。恢复权限后新实例可处理队列。 |

书目、附件和故障注入用例同时核对人工收录决定、决定事件及发现路径。功能测试见 [test_zotero.py](../test_zotero.py)。

## 实际命令和回归

- `python3 -m unittest -v inbox.test_zotero` 验证合成隔离流程。无归档变量的完整套件中三个旧版恢复测试按原设计跳过。第一次更改 schema 时，原 #15 迁移测试仍断言版本号 5，实际为 6。更新版本断言后复跑，业务内容断言完整保留。
- 按 [#21 回执的归档命令](issue21-upgrade-2026-12-10.md) 用 `git archive` 导出精确的 `183bb285`、`aa1bbbad` 和 `0a822c5c` 源码，在清空环境后设置对应 `RR_TEST_ISSUE21_*` 路径运行 `python3 -m unittest discover`。77 项通过，无跳过。另运行 `python3 -m unittest discover -s research/m0/collection`，9 项通过。`python3 -m compileall -q inbox`、工作区及暂存差异检查通过。
- 另用 `git archive ddb92a8d92b896a1a31c77856a8991bbda071ce9bbc9ff91f74b12034ab7bef7` 导出精确 v5 基线，用该版本的 `Store`、`Provider`、`FakeCitations` 和 `collect*` 创建上述合成候选，保存收录决定。依次执行 `python3 -m inbox.maintenance backup`、`upgrade`、`reconcile --upgrade`、`restore` 和普通 `reconcile`。升级 5 → 6、恢复 5 → 5，均为 `matches=true` 且完整性通过。各保留 1 个书目、1 条决定事件、1 条 PubMed 路径和 1 条引文路径。升级新增 0 条 Zotero 同步记录及 1 条规则结果。用归档中的旧版页面再次显示已收录候选及两条路径。
- `env -i PATH="$PATH" python3 -m inbox --db <新临时库> --zotero read` 验证缺少文库标识及 API key 时启动拒绝，在报错前未创建 SQLite 文件。
- 在合成文库标识和密钥、回环端口及出站连接拦截下，运行 `python3 -m inbox --demo --port 0 --interval-seconds 0 --tracking-interval-seconds 0 --zotero read`，再用独立临时数据库启动 `--zotero write --zotero-free-dir <私有临时目录>`。两次首页均返回 HTTP 200，写入模式完成已安装 CLI 版本检查。
- Google Chrome 155.0.8059.84 的独立无头核验未完成。DevTools 控制和 `google-chrome --headless --dump-dom` 对该回环页面超时。应用的打开全文 HTTP 路由与 Poppler 解析通过，浏览器内置 PDF 阅读器的显示仍待现场核验。

## 目标环境核对与待验收项

目标主机已安装 `zot` 0.8.0 和 `ablesci` 0.5.0。执行了两者的 `--version` 与 `--help`，另查 `zot check/add/attach/attachment/api --help`、`ablesci fetch/resume --help`。已核对获准的 NAS 全文工具说明。目录具备可读及权限检查所示的可写条件，目录内实际写入和附件访问未运行。当前启动环境未提供 `ZOTERO_LIBRARY_ID` 或 `ZOTERO_API_KEY`，也未有明确获准的 65 篇样例或可读库副本。

下列验收未运行。真实 Zotero 隔离文库、真实免费获取及真实库的浏览器交互尚无实测证据。既有免费 PDF 下载由历史回执覆盖。正式库需由所有者提供获准的文库类型与标识、适用的只读书目及附件权限和 65 篇中的指定样例或合规副本。如样例使用链接文件，还需提供该文件的获准目录及访问条件。具备后按 [只读试用](../ZOTERO.md#启动与授权) 记录真实已授权样例的两条发现路径、同一条目键、已有附件可打开，以及条目和附件前后计数；真实隔离写入另需专用文库授权。

## 集成资料与许可

- Zotero 官方 Web API v3，文档版本固定于 `edde657b6595d477949599cf5cf743186a47629d`，于 2026-12-10 核对。核对分页及缓存版本、条件创建、读取附件及空文件条件上传。文档为 CC BY-SA 4.0。 [basics.md 第 303 行](https://github.com/zotero/zotero-docs/blob/edde657b6595d477949599cf5cf743186a47629d/content/dev/web_api/v3/basics.md#L303) · [write_requests.md 第 82 行](https://github.com/zotero/zotero-docs/blob/edde657b6595d477949599cf5cf743186a47629d/content/dev/web_api/v3/write_requests.md#L82) · [file_upload.md 第 85 行](https://github.com/zotero/zotero-docs/blob/edde657b6595d477949599cf5cf743186a47629d/content/dev/web_api/v3/file_upload.md#L85) · [许可](https://github.com/zotero/zotero-docs/blob/edde657b6595d477949599cf5cf743186a47629d/LICENSE-CONTENT)
- `zotero-cli` 0.8.0，`zotero_cli/config.py:12–32` 和 `zotero_cli/client.py:40–87,113–136`，Apache-2.0（随安装包发布的许可证），2026-12-10 核对。CLI 检查标识和 PDF 附件元数据，attach 创建 `linked_file`。收件箱采用 Zotero Web API 的内容核验及版本条件。
- `ablesci` 0.5.0，`ablesci/cli/acquisition.py:13–52`、`ablesci/_acquisition.py:70–87,97–169`、`ablesci/_literature.py:117–130`，MIT（安装包 METADATA），2026-12-10 核对。参考宿主的获准《全文工具.md》第 6–14 行，按免费获取语义调用已审查 CLI。代码、说明及回执使用本项目的实现、合成数据及转述。

## 独立审查返工复验

2026-12-10 UTC，Linux x86_64、Python 3.14.4、SQLite 3.46.1、Git 2.53.0、Poppler 26.01.0。接续开发提交 `08ee7d4875c10f74be620556c94f7915a302cec99ed786f6fb7b2fae9bcbd135` 和独立审查 `14c5d196-a2bc-485e-90c5-8f92d2467edc`。原试验和 Chrome 超时记录见上文。此次沿用临时 SQLite、收件箱 HTTP、回环 Zotero 与文件存储替身和合成 DOI/PMID。测试中的目录故障使用本地临时目录模拟 NAS。

| 场景 | 业务计数或状态 | 实际结果 |
| --- | --- | --- |
| 暂存创建、权限检查及清理失败 | `2/1/1/0 → 2/1/1/0 → 2/2/2/0` | 模拟暂存根消失、权限检查抛出错误和清理调用抛出错误。第一篇各次进入可补同步的失败状态，错误提示省略路径。根目录消失时，第二篇在同一 worker 变为可打开。恢复后经 HTTP 补同步并重试，第一篇只新增一个附件。 |
| 补充 PDF 排在正文前、用途不明或出现两份正文 | `1/2/2/0 → 1/2/2/0` | 打开唯一正文的原字节，跳过排在前面的补充材料。正文改为用途不明后，旧链接拒绝打开，补同步保持待核。两份正文也待核。两种测试均只有 GET。 |
| 只有外部 PDF URL | `1/1/0/0 → 1/2/1/0` | 正文状态为缺失，页面免费获取后共保留一个外部 URL 记录及一个已登记文件。补同步复用文件，合成获取只调用一次。 |
| 本地归并后的绑定冲突 | `2/1/1/0 → 2/1/1/0`（含回收站） | 两个有效条目、无有效条目、唯一条目缺本地标识，均待核。模拟在 Zotero 移除重复的有效绑定并补全保留条目的标识后，经 HTTP 补同步只读重绑并打开原文件，复跑同样通过。两条发现路径、两个收录事件和旧候选 ID 可查。 |
| 跨页重复命中 | `101/1/1/0 → 101/1/1/0 → 100/1/1/0` | 查询偏移 0 和 100，两个 DOI/PMID 命中分居两页，连续补同步均待核。模拟人工移除第二页重复记录后，复用第一页书目和已有 PDF。收件箱全程只有 GET。 |
| 文件存储收到上传、登记前退出 | `1/1/0/0 → 1/1/1/0` | 子进程退出 73，暂存在替身存储的文件可查，SQLite 意图保留为 queued。重开继续使用原附件键，存储收到同键的第二次上传，最终仅登记并读回一份。清空暂存和重复执行后业务计数不变。 |
| 存储内容与条目 MD5 不一致 | `1/1/1/0 → 1/1/1/0` | 替身返回可解析的异字节 PDF 时，打开拒绝且标记无法核验，补同步未发起获取或外写。恢复原字节后补同步可打开原键。 |

上述计数依次为替身书目、附件记录、已登记文件记录和替身收到的 `/request` 请求。已登记文件数与散列通过数各自核对。求助计数只覆盖 Zotero 协议替身收到的流量。免费 CLI 替身覆盖实参、环境隔离、清单、DOI 和散列核验。另以版本和源码复核已安装 `ablesci` 0.5.0 的 `oa_only=True`（`_acquisition.py:121–123,140–142`）及无 OA 时退出（`_literature.py:115–130`），MIT。未运行真实获取、求助或付费调用。

### Chrome 回环验收

Google Chrome 155.0.8059.84、Node.js 22.22.3，禁用代理和后台联网，使用独立临时 profile 及 XDG 目录。在回环 DevTools 选择收录页，定位「打开 PDF」，使用 `Input.dispatchMouseEvent` 点击。浏览器实际导航到 `/fulltext/1`，响应为 HTTP 200 和 `application/pdf`，浏览器的 PDF 阅读器加载，画面显示 `1 / 1` 及合成正文 `Radar synthetic PDF`。前后业务计数均为 `1/1/1/0`，替身只收到 GET。 [Chrome 合成全文截图](issue25-zotero-chrome-synthetic.png)

本轮第一次运行在回环链接处超时。用带诊断的 DevTools 命令重跑时，仅保留 `EXCLUDE localhost` 可复现 `net::ERR_NAME_NOT_RESOLVED`。在地址列表中加 `EXCLUDE 127.0.0.1` 后通过。另有一次复跑过早取点击坐标，未观察到 PDF 请求。等待样式和字体加载完毕并确认鼠标命中链接后，三个独立 profile 连续通过，截图字节一致。前次历史 Chrome 超时的具体原因仍未经确认。浏览器使用下列参数，CDP 使用上表测试的合成附件。

```bash
env -i PATH="$PATH" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 \
  python3 .rr-inbox/issue-25-rework/browser.py
google-chrome --headless --no-first-run --no-default-browser-check \
  --disable-background-networking --disable-gpu --disable-sync --no-proxy-server \
  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1' \
  --window-size=1100,900 --user-data-dir="$browser_profile" \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=0 about:blank
```

### 完整回归及授权边界

用上文固定的 `183bb285`、`aa1bbbad`、`0a822c5c` 归档及对应 `RR_TEST_ISSUE21_*` 环境运行 `python3 -m unittest discover -v`，收件箱 84 项通过，无跳过。另运行 `python3 -m unittest -v inbox.test_zotero`（18 项）、`python3 -m unittest discover -s research/m0/collection -v`（9 项），以及 `python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot`，全部通过。

精确 v5 基线归档 `ddb92a8` 生成临时合成库，通过 `python3 -m inbox.maintenance` 依次执行 `backup`、`upgrade`、`reconcile --upgrade`、`restore` 和普通 `reconcile`。升级为 v6，恢复为 v5，两个对账均 `matches=true`，完整性为 `ok`，各有 1 篇收录、1 条决定事件、1 条 PubMed 路径、1 条引文路径。升级库初始 Zotero 同步记录数为 0。归档 v5 用恢复库再次渲染已收录候选及两条路径。

任务 worktree 的 `.rr-inbox/issue-25-rework/` 保留命令脚本、回归日志和收件箱/Chrome HTTP 记录。浏览器原始记录包括 `browser-first.log`（回环超时）、`browser-no-ip-exclusion.log`（解析失败复现）、`browser-click-first-retry.log`（点击无 PDF 请求）和 `browser-pass-1.log` 至 `browser-pass-3.log`。首次针对性测试修正了不合 Zotero 键格式的填充条目和指向旧测试 SQLite 的同步实例，原失败和复跑保存在 `zotero-first.log` 与 `zotero-second.log`。回归目录见 `regression.log` 首行，精确 v5 CLI 回执见 `v5.log`。

正式库 65 篇中的样例未运行，待文库所有者授权的库类型、标识、样例或合规副本及书目和附件读取权限。真实 Zotero 隔离写入未运行，待专用文库及书目/文件写权限。实际免费获取未运行，待确认获准 DOI、免费获取授权和暂存目录。三项真实验收均未计入上述通过结果。

## 正文判定复验返工

2026-12-10 UTC，接续审查 `128d38d1-1355-4fc2-b65b-1a4b9f0be115`，基线为 `460077ff05abe5b9c8927faea79b6567d01562d3a51e1acbe4b4e4ec50318124`。环境为 Linux x86_64、Python 3.14.4、SQLite 3.46.1、Git 2.53.0、Poppler 26.01.0、Chrome 155.0.8059.84 和 Node.js 22.22.3。沿用合成 DOI、PMID 及 PDF，使用独立临时 SQLite、收件箱 HTTP、回环 Zotero 与免费获取替身。请求来源限于测试替身，附件来源使用合成的 `publisher.invalid`。

| 场景 | 业务计数 | 实际结果 |
| --- | --- | --- |
| 导入 PDF 的正文题名与补充 URL 路径冲突 | `1/1/1/0 → 1/1/1/0` | `Full Text PDF` 加 `supplementary-material.pdf` 在首次同步待核。修正后复用原键并返回原字节。就绪后换为百分号编码的补充路径，点击旧链接返回 404 并进入待核。冲突期间替身只有元数据 GET，无文件读取、来源请求、外写或免费调用。普通 PDF 路径经百分号解码后可识别，查询及片段中的补充词不参与角色判定。再次修正并补同步，返回原 PDF。 |
| 有效正文旁有回收站附件 | 活动件 `1/1`，回收站 `1/1 → 3/3 → 4/4` | 开始时一份活动正文与一份已回收正文共存。增加已回收的补充件和用途不明件，补同步仍打开原件。模拟人工把原活动正文移入回收站并放入另一份活动正文后，旧链接返回 404，补同步后打开新键的不同字节。收件箱全程只有 GET，未读取回收附件文件。书目始终 1，求助 0。 |
| 仅有回收站附件 | 活动件 `0/0 → 1/1`，回收站始终 `2/1` | 旧链接返回 404，页面显示缺全文。普通补同步只有 GET，免费获取 0 次。显式请求免费获取后只创建一个新活动附件及一个文件，重复请求复用新键。原已回收正文和已回收的本功能空附件各保留原键及元数据，均无文件读取或上传。书目始终 1，求助 0。 |

四项计数为书目、合计附件记录、已登记文件和替身收到的求助请求。活动件及回收站的两项计数分别为附件记录和已登记文件。各场景核对同一收录决定、一个决定事件、两条发现路径。回收站状态变化由合成数据模拟人工操作。

- 把新增三个 `test_imported_url_role_conflict_blocks_sync_and_open_until_corrected`、`test_trash_does_not_block_live_pdf_but_stale_link_requires_sync` 和 `test_only_trashed_pdf_requires_explicit_acquisition_and_preserves_trash` 用例放入基线源码归档，以 `env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v` 指定三个用例运行。旧实现依次返回 `ready`、`review`、`review`，三个断言均失败。修复后这三个用例随 Zotero 专项通过。
- 按上文固定归档及 `RR_TEST_ISSUE21_*` 变量运行 `python3 -m unittest discover -v`，87 项通过，无跳过。另运行 `python3 -m unittest -v inbox.test_zotero`（21 项）、`python3 -m unittest discover -s research/m0/collection -v`（9 项）、`python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot`，均通过。
- 沿用上文 Chrome 参数，以 `env -i PATH="$PATH" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python3 .rr-inbox/issue-25-pdf-review/browser.py` 启动两组回环用例。DevTools 实际点击「打开 PDF」。有一条回收站记录时，普通导入正文返回 HTTP 200 和 `application/pdf`，PDF 阅读器显示合成正文。就绪后将同一附件更改为 URL 路径冲突，Chrome 点击旧链接收到 HTTP 404 和 `text/plain`，显示「全文当前不可用」，收件箱记录变为待核。两组各为 `1/2/2/0 → 1/2/2/0`，活动与回收记录均为 `1/1`，替身仅收到 GET。截图与上文已公开合成截图字节一致。

原始失败、复跑与浏览器证据留在工作树的 `.rr-inbox/issue-25-pdf-review/`。基线失败见 `targeted-baseline.log`，最终回归见 `regression-final.log`，浏览器请求和私有截图见 `browser.log` 与 `chrome-pdf.png`。提交仅包含实现、回归用例与说明。

真实 65 篇样例、真实 Zotero 隔离文库写入、实际免费获取均未运行。仍分别需要正式库的获准样例及书目与附件读取权、专用隔离文库及写入权、获准 DOI 与免费获取授权及暂存目录。

## 无 PDF 后缀的导入地址返工复验

2026-12-10 UTC，接续返工 `b898f3a1-4e6d-4d25-b4dc-3af798b72270` 和独立复验 `e1fbd9a7-6e07-4633-bf27-e3385b1f3b9f`。基线为 `eef4fedb3500cd7d0148955a082e2240cd4b36a627b6c20ac2626aa160667695`。使用 Linux x86_64、Python 3.14.4、SQLite 3.46.1、Git 2.53.0、Poppler 26.01.0、Chrome 155.0.8059.84 和 Node.js 22.22.3。环境为临时 SQLite、收件箱 HTTP、回环 Zotero API 与 Storage、合成免费获取和 `publisher.invalid` 元数据。沿用合成 DOI `10.5555/radar25`、PMID `900000000` 及一页 PDF。

| 场景 | 业务计数 | 实测结果 |
| --- | --- | --- |
| `download?file=article.pdf`、无查询参数的 `delivery` 及通用 MIME 的 `export/123` | `1/1/1/0 → 1/1/1/0` | 原 `ATTACH22` 在首次同步、显式获取请求及打开时复用。每组重试同步和打开各向 Zotero 发起一次原键的文件 GET。HTTP 200 返回原 PDF 字节，免费获取 0 次。 |
| `supplementary/download?file=article.pdf` 与 `Full Text PDF` 冲突 | `1/1/1/0 → 1/1/1/0` | 首次同步及显式获取均待核。修正来源路径后补同步恢复原键，恢复冲突后旧链接 HTTP 404 并重新待核。冲突阶段只有 Zotero 元数据 GET，未读取文件。 |
| 有可能是正文的导入附件、空的 Radar 恢复记录及非 PDF 同时存在 | `1/4/3/0 → 1/4/3/0 → 1/4/4/0` | 明确正文题名但文件不可读时标为无法核验，题名不明时待核。两阶段只有 GET，免费获取 0 次。模拟在 Zotero 明确标明补充件后，显式获取只调用一次，上传到原待恢复键 `PENDIN22`。重试复用同键，无创建请求。明确 HTML 快照和 CSV 全程无文件读取。 |

计数依次为替身书目、附件记录、已登记文件和 `/request` 求助请求。三组测试均核对收录决定、一个决定事件及两条发现路径。前两组只有 GET，未访问来源 URL、调用免费获取或创建附件。链接文件、外部链接、回收站、散列不一致及并发重试由全套既有用例覆盖。

- 用 `git archive HEAD inbox` 和 `git archive HEAD research/m0/collection` 导出上述基线，把本轮 `inbox/test_zotero.py` 放入归档。以 `env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v` 指定 `inbox.test_zotero.ZoteroTest` 下的三个新增用例 `test_imported_download_reuses_original_without_pdf_location_metadata`、`test_imported_supplement_download_blocks_sync_and_stale_open` 和 `test_ambiguous_import_blocks_pending_pdf_recovery_until_identified`。首次只导出 `inbox` 缺少 `research` 依赖，导入失败。补齐后旧版三项都因返回 `missing` 而失败，修复后 3/3 通过。
- 在基线归档内以 `env -i PATH="$PATH" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python3 ../baseline-effects.py` 对照真实收件箱入口。旧版普通下载地址在显式获取后从 `1/1/1/0` 增至 `1/2/2/0`，免费调用一次并绑定新键 `RRITEM24`。原就绪链接换成补充下载路径后，旧版 GET 返回 404 并将状态改为缺全文。
- 执行 `bash .rr-inbox/issue-25-url-review/regression.sh`，按上文固定提交归档，设置 `RR_TEST_ISSUE21_*` 后运行 `python3 -m unittest discover -v`，90 项通过，无跳过。`python3 -m unittest -v inbox.test_zotero` 24 项、`python3 -m unittest discover -s research/m0/collection -v` 9 项均通过。`python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot` 和差异检查通过。
- 沿用上文 Chrome 参数，执行 `env -i PATH="$PATH" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python3 .rr-inbox/issue-25-url-review/browser.py`。两次均由 DevTools 点击收录页「打开 PDF」。普通下载地址返回 HTTP 200 和 `application/pdf`，内置阅读器加载。将同一附件改为冲突路径后点击旧链接，返回 HTTP 404 和 `text/plain`，显示「全文当前不可用」并进入待核。两组均为 `1/2/2/0 → 1/2/2/0`，活动件及回收件均各 `1/1`，Zotero 仅收到 GET，免费调用 0 次。新截图与上文公开的合成截图字节一致。

原始命令、版本、失败和复跑记录留在 `.rr-inbox/issue-25-url-review/`，见 `targeted-baseline-missing-research.log`、`targeted-baseline.log`、`baseline-effects.log`、`targeted-fixed.log`、`regression.log`、`browser.log` 和 `versions.log`。本轮无新增公开附件。

真实 65 篇样例、真实 Zotero 隔离写入和实际免费获取均未运行。正式库样例待文库所有者提供获准样例、文库标识及书目与附件读取权限。真实隔离写入待专用文库与写权限。实际免费获取待获准 DOI、获取授权及暂存目录。上述合成结果不计入真实验收。

## 下载 MIME 与非 PDF 数据附件返工复验

2026-12-10 UTC，接续开发工作 `f3aa0e3f-5997-4fbc-ad1c-a1b12c261870` 及独立复验 `91abb241-e902-4163-9660-47969b444fd1`。基线为 `92b70e9229d835c660a5f0daecc287729b31076630030354224bbb5c846bb315`，原事项 `7980761f-2fdb-4dc8-be2e-f4b497c4c1dd`，来源会话 `d0a4a345-dcee-4893-9ae4-45e1125b12d3`。Linux x86_64、Python 3.14.4、SQLite 3.46.1、Git 2.53.0、Poppler 26.01.0、Chrome 155.0.8059.84、Node.js 22.22.3。使用临时 SQLite、收件箱 HTTP、回环 Zotero API 与 Storage、免费获取替身、合成 DOI `10.5555/radar25`、PMID `900000000`、CSV 和一页 PDF。来源地址用回环替身的 `/publisher/article.pdf` 计数，外部地址只作合成元数据。

正文判定先排除外链、回收站及不属于该条目的附件，再比较格式证据。有具体非 PDF MIME 或库内文件名及链接文件名的已知非 PDF 后缀时可排除，例如 `text/csv` 或 `data.csv`。出现 PDF MIME、文件后缀或导入来源路径的 `.pdf` 正向线索时，矛盾保留待核。未知后缀或 MIME、URL 的非 PDF 后缀、查询及片段均不足以认定非 PDF。格式允许后比较正文题名和补充标记。缺省、通用及下载 MIME 可由正文题名引导存储核验。仅标记为补充材料时可排除，证据矛盾或用途不明时待核。就绪仍要求唯一正文及 Zotero 存储或获准链接文件的 PDF 字节通过校验。同步和打开调用同一判定。

| 用例 | 业务计数 | 实测结果 |
| --- | --- | --- |
| `imported_url`、标题 `Full Text PDF`、来源 `/publisher/article.pdf`、无 `filename`、MIME `application/force-download` | `1/1/1/0 → 1/1/1/0` | 首次同步、显式请求及补同步均绑定原 `ATTACH22`。三个阶段打开均返回 HTTP 200 及原 PDF，读文件的请求使用原键。所有 Zotero 请求为 GET。免费调用和来源请求均为 0。 |
| 通用 MIME `data.csv` 与可读正文共存 | `1/2/2/0 → 1/2/2/0` | 补同步后打开原正文。模拟将 CSV 的 MIME 改为 `application/pdf` 后，旧链接返回 HTTP 404，显式请求保持待核，无文件读取。恢复 CSV 的 MIME 后补同步重新绑定原 PDF。全程只发 GET，CSV 无文件读取，免费调用 0。 |
| 仅有 `data.csv` 且无 MIME | `1/1/1/0 → 1/1/1/0 → 1/2/2/0 → 1/2/2/0` | 页面显示缺全文，普通补同步只发 GET。显式请求调用替身一次，唯一新增 `RRITEM25` 及其文件，写请求为创建、申请上传、上传、登记各一次。再补同步只发 GET，打开返回 PDF。原书目、CSV 记录及字节保留，CSV 无文件读取。 |

计数顺序为书目、附件记录、已登记文件、求助请求。HTTP 入口三组均验证一个收录决定、一个决定事件和两条发现路径。格式表另验证 24 种组合，涉及导入 URL、库内文件名和链接路径、具体与通用 MIME、正文或补充题名、回收站及外链。

- 将上述基线用 `git archive` 导出到 `.rr-inbox/issue-25-format-review/baseline/`，仅复制本轮 `inbox/test_zotero.py` 进入归档。以 `env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v` 运行 `inbox.test_zotero.PDFRoleTest` 和 `inbox.test_zotero.ZoteroTest` 下的 `test_imported_pdf_with_download_mime_reuses_original`、`test_generic_csv_does_not_block_readable_pdf`、`test_csv_without_mime_allows_one_explicit_acquisition`。基线三组 HTTP 初查状态依次为 `missing`、`review`、`review`，共 14 项断言失败，其中 11 项来自格式表。修复后用同一命令运行，三组入口及 24 项格式表全部通过。
- 在归档目录执行 `env -i PATH="$PATH" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python3 ../baseline-effects.py`。基线显式获取后免费调用一次，绑定从原附件 `ATTACH22` 换到新键 `RRITEM25`，业务计数由 `1/1/1/0` 增至 `1/2/2/0`，来源请求 0。
- 在工作树运行 `bash .rr-inbox/issue-25-format-review/regression.sh`，按上文固定归档和 `RR_TEST_ISSUE21_*` 配置执行 `python3 -m unittest discover -v`，94 项通过，无跳过。`python3 -m unittest -v inbox.test_zotero` 28 项、`python3 -m unittest discover -s research/m0/collection -v` 9 项通过。`python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot` 及 `git diff --check` 通过。既有覆盖包含 opaque URL、补充路径冲突、空附件恢复、并发、回收站、外链和唯一正文。
- 运行 `env -i PATH="$PATH" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python3 .rr-inbox/issue-25-format-review/browser.py`，沿用前述 Chrome 回环与独立 profile 参数。DevTools 实际点击下载 MIME 和 CSV 共存两组的「打开 PDF」，均复用 `ATTACH22`，只发 GET。仅有 CSV 时实际点击「补同步」「免费获取全文」「打开 PDF」，仅一次免费替身调用并打开 `RRITEM25`。三组均返回 HTTP 200 `application/pdf`，截图与既有合成截图字节一致。另复验 opaque 导入 URL 的补充路径冲突，在一条回收站记录共存时点击旧链接返回 HTTP 404 `text/plain`，页面显示「全文当前不可用」，仅有 GET，附件计数保持 `1/2/2/0`。Chrome 报告桌面 D-Bus 不可用，四组均完成浏览器验收。 [既有合成截图](issue25-zotero-chrome-synthetic.png)

原始命令和结果留在 `.rr-inbox/issue-25-format-review/`。最终基线与复跑分别见 `targeted-baseline-final.log`、`targeted-fixed-final.log` 和 `regression-final.log`。业务对照及浏览器见 `baseline-effects.log`、`browser.log`、`screenshots.log` 与 `versions.log`。提交内容为实现、测试、说明和本节回执。原公开图及原试验记录保留。

真实 65 篇样例、真实 Zotero 隔离写入、实际免费获取均未运行。文库所有者需提供获准样例、正式文库标识及书目和附件读权限才能进行真实样例试用。真实隔离写入需专用文库及书目和附件写权限。实际免费获取需获准 DOI、获取授权及暂存目录。以上结果均来自合成隔离环境。

## 媒体与正文的格式判定复验

2026-12-10 UTC，接续开发 `0f617313-50ba-4f77-83cc-e86ad1d31668`，对应独立复验 `d7f52a2d-0dcf-459e-bb29-c7bcc6767893`、委派 `7f4349ee-e2fb-4af8-9c97-caffcd72911f`、事项 `7980761f-2fdb-4dc8-be2e-f4b497c4c1dd`、来源会话 `d0a4a345-dcee-4893-9ae4-45e1125b12d3`。基线为 `485a9fae0c659b029e9c0bab3d604f20fbe67a5b20bcca52db64c375823a1124`。仍用临时 SQLite、真实收件箱 HTTP 入口、回环 Zotero API 与 Storage、免费获取替身、合成 DOI、PMID 和一页 PDF。视频记录使用合成键 `VIDATT22` 与占位字节，检查其文件访问次数为零。环境为 Linux x86_64、Git 2.53.0、Python 3.14.4、SQLite 3.46.1、Poppler 26.01.0、Chrome 155.0.8059.84 和 Node.js 22.22.3。另用 Python 3.11.16 验证最低支持版本的 MIME 映射。

附件的 MIME 与库内后缀都归为 PDF、明确非 PDF 或无结论。媒体 MIME 家族覆盖音频、视频、图像、文本和模型。其余具体格式采用独立 `MimeTypes()` 实例的 Python 内置表，并补齐支持版本间的常用格式差异。压缩容器按外层后缀判断。缺省、通用传输 MIME 和未知值可保持无结论，已支持的下载 MIME 仍可按题名进入字节核验。同一附件出现两类明确证据时进入待核。PDF 就绪仍需 Zotero 储存文件或获准链接文件的字节校验，导入地址仅提供元数据。于 2026-12-10 核对 CPython 标准库构造及压缩表，仅调用标准库接口，项目无第三方源码副本。 [CPython 3.11.0 构造函数](https://github.com/python/cpython/blob/v3.11.0/Lib/mimetypes.py#L67) · [CPython 3.14.4 构造函数](https://github.com/python/cpython/blob/v3.14.4/Lib/mimetypes.py#L62) · [CPython 3.14.4 内置表](https://github.com/python/cpython/blob/v3.14.4/Lib/mimetypes.py#L449) · [PSF License](https://github.com/python/cpython/blob/v3.14.4/LICENSE)

| 合成用例 | 旧版入口结果 | 修复后结果 |
| --- | --- | --- |
| `ATTACH22` 与 `Video 1`（`video.mp4`、`video/mp4`）共存 | 既有链接 HTTP 404，补同步进入 `review` | HTTP 200 返回原 PDF，打开及补同步均沿用 `ATTACH22`。全程 GET，视频文件读取、来源请求及免费调用各 0 次，`1/2/2/0 → 1/2/2/0`。 |
| `article.pdf` 的 MIME 改为 `video/mp4` | 旧链接 HTTP 200，补同步及显式获取均为 `ready`，冲突后仍读了文件 | 旧链接 HTTP 404 `text/plain`，清除附件绑定。补同步及显式获取均保持 `review`。冲突后只查条目和附件元数据，文件读取、来源请求、免费调用及外写各 0 次，`1/1/1/0 → 1/1/1/0`。 |
| 仅有使用通用 MIME 的 `video.mp4` | 同步进入 `review` | 首查和补同步均缺全文且只有 GET。显式获取调用替身一次，唯一新增 `RRITEM24` 和一个 PDF 文件。重复请求复用原获取结果，打开返回 HTTP 200。原视频记录与字节保留，视频读取、来源请求、求助各 0 次，`1/1/1/0 → 1/2/2/0 → 1/2/2/0`。 |

计数依次为书目、附件记录、已登记文件和求助。三个 HTTP 用例均核对一个收录决定、一个决定事件和两条发现路径。另核对 35 个边界组合及 10 组格式各 6 种 MIME/文件名组合，包含具体格式、双方冲突、下载、缺省、未知、压缩、回收、外链和未知媒体占位符。单独模拟 Python 全局 MIME 映射覆盖，确认项目仍按内置映射判定。

- 用 `git archive` 导出 `485a9fa`，仅复制本轮 `inbox/test_zotero.py`。在归档目录用 `env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v` 运行 `inbox.test_zotero.PDFRoleTest` 及 `ZoteroTest` 的 `test_video_does_not_block_read_only_open_or_sync`、`test_video_mime_with_pdf_filename_blocks_sync_and_stale_open`、`test_media_without_specific_mime_allows_one_explicit_acquisition`。旧版复现见上表。首次夹具含 Zotero 键不允许的字母 `O`，导致共存及仅视频场景在元数据校验时失败。换为合法的 `VIDATT22` 后重新跑基线和修复版，后者 6/6 通过。
- `bash .rr-inbox/issue-25-media-review/regression.sh` 使用上文固定源码归档与 `RR_TEST_ISSUE21_*` 路径，`python3 -m unittest discover -v` 通过 99/99，无跳过。`python3 -m unittest -v inbox.test_zotero` 33/33、M0 `python3 -m unittest discover -s research/m0/collection -v` 9/9、字节码编译及差异检查通过。清空环境后以 `python3.11 -m unittest -v inbox.test_zotero` 复跑通过 33/33。其中保留下载 MIME、CSV、外链、回收站、字节校验及挂起恢复原测试。
- 使用 `env -i PATH="$PATH" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python3 .rr-inbox/issue-25-media-review/browser.py` 运行 7 组 Chrome 回环场景。DevTools 实际点击按钮和链接，下载 MIME、CSV 共存、仅 CSV、视频共存和仅视频五组打开 HTTP 200，PDF 阅读器加载。原 opaque URL 补充冲突及本轮 MIME 冲突点击旧链接均返回 404。MIME 冲突复验另实际点击「补同步」，仍待核。Chrome 报告桌面 D-Bus 不可用，七组均完成验收。五张私有截图与 [已公开合成截图](issue25-zotero-chrome-synthetic.png) 字节一致。

原始记录位于 `.rr-inbox/issue-25-media-review/`。首次失败保存为 `targeted-baseline.log` 和 `regression.log`，有效对照及最终结果见 `targeted-baseline-final.log`、`targeted-fixed.log`、`regression-final.log`、`zotero-python311.log`、`browser.log`、`screenshots.log` 和 `versions.log`。本轮提交范围为实现、测试、说明与回执，截图及原始日志保留在证据目录。

真实 65 篇样例验收未运行，恢复条件为文库所有者提供获准样例、正式文库标识及书目和附件读权限。真实隔离写入未运行，需专用文库及书目和附件写权限。实际免费获取未运行，需获准 DOI、获取授权及私有暂存目录。
