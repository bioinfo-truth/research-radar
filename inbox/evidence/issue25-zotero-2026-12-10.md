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
