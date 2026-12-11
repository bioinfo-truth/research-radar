# #81 标准发布状态和关联版本验收

[事项 #81](https://github.com/bioinfo-truth/research-radar/issues/81)，功能基线 `fc0395d`，任务起点 `b696351`（仅合入 #82 路线图登记）；被测功能提交 `de9ea19f8696bb2680ee24794d4ee5fd7315da555de6176050c4046526074113`。2026-12-11（香港时间），Linux、Python 3.14.4、SQLite 3.46.1、Chrome 155.0.8059.84、Node 22.22.3。

默认目录由固定只读记录构成。历史对照记录与显式关联边仅定义在 `inbox/test_standards.py`，由测试构造器注入独立回环服务；正常 CLI 启动不载入样例，也没有切换样例的 HTTP/CLI 参数。沿用 #72 的精确书目匹配；未增加匹配规则、数据库字段或后台任务。验收使用两套隔离服务（分别默认目录、历史样例），每套独立临时 SQLite、两个合成课题、负责人及两个单课题读者入口和回环 Zotero 替身，关闭采集、跟踪和生产连接。

## 正式默认目录：隔离实点

三个详情地址保持不变。下表为负责人、课题 1 读者及课题 2 读者分别从首页侧栏真实鼠标点击的目录路径，三种角色均通过。HTTP 专项另使用正常 `python3 -m inbox --offline` 启动方式检查相同默认目录。

| 方向 | 目录及详情路径 | 已发布 / 征求意见 / 清除 |
| --- | --- | --- |
| 粪菌移植相关 | `/standards/fecal-transplant` → `/standards/fecal-transplant/gb-t-41910-2022` | 1 / 0 / 1 |
| 益生菌相关 | `/standards/probiotics` → `/standards/probiotics/bs-iso-19344-2015` | 1 / 0 / 1 |
| 肠菌检测 | `/standards/gut-testing` → `/standards/gut-testing/pd-cen-ts-17626-2021` | 1 / 0 / 1 |

各方向「已发布」附 `?status=published`，结果为原文件；点击详情继承筛选，顶部方向链接返回同一筛选（仍为 1 项）。「征求意见」附 `?status=consultation`，显示 0 项及「没有符合当前发布状态的文件」，清除筛选返回无状态参数的目录。另实点已发布后清除恢复默认、返回收件箱。共九组角色×方向实点通过。三个文件均展示发布状态、现行效力、文件类别和适用范围，均提示暂无有发布方依据的关联版本；计划 `20213264-T-469` 仍链接到计划记录，注明非草案。无新增草案或历史记录。HTTP 专项确认两个 FDA 样例详情在默认服务均为 404，重复、空白及未知筛选参数为 400。

来源：沿用 [#76 三份元数据及核对范围](issue76-standard-directions.md) 和 [#36 计划记录](issue36-standards.md)，本轮再次打开 [GB/T 41910-2022 官方登记](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94)，网页提取第 5–38 行确认编号、现行、日期和发布单位；GB/T 按推荐性国家标准编号展示其类别。两份 BSI 记录保留各自版本的 Current 和范围说明，不外推 ISO 国际版效力；本轮未重复核对其外站内容。无标准正文复制，公开目录版权归原发布方。

## 历史对照样例：隔离实点及来源

依据 [#36 回执](https://github.com/bioinfo-truth/research-radar/issues/36#issuecomment-7626048611) 和 [#81 补充来源](https://github.com/bioinfo-truth/research-radar/issues/81#issuecomment-7626132044)，再次查阅政府公报全文及 FDA 后续说明（2026-12-11）。同案号只是辅助识别，关系的实质依据是正式规则对提案的明示引用。

| 隔离详情路径 | 发布状态、类别及日期 | 发布方依据 |
| --- | --- | --- |
| `/standards/probiotics/fda-yogurt-2009-proposal` | 征求意见 / Proposed rule / 2009-01-15；原意见截止 2009-03-31，历史提案不是生效规则 | [E9-736，74 FR 2443–2460](https://www.govinfo.gov/content/pkg/FR-2009-01-15/html/E9-736.htm)，第 0–35 行 |
| `/standards/probiotics/fda-yogurt-2021-final` | 已发布 / Final rule / 2021-06-11；原公报实施日期 2021-07-12，2021 历史文本不等于今天完整有效条文 | [2021-12220，86 FR 31117–31138](https://www.govinfo.gov/content/pkg/FR-2021-06-11/html/2021-12220.htm)，第 0–44 行 |

两端案号均为 FDA-2000-P-0126（原案号 2000P-0685）。2021 正式规则第三节 C（网页提取第 397–433 行）明确引用 2009-01-15 的 74 FR 2443；第四节（第 435 行起，第 749–782、1683–1694 行等）记录意见回应并说明正式文本涉及活菌标识。双向页面的修订范围为撤销低脂、脱脂酸奶独立身份标准，修订酸奶身份标准及相关活菌标识；仅说明可核对范围，不声称逐条差异或所有益生菌产品适用。

[FDA 后续说明](https://www.fda.gov/food/hfp-constituent-updates/fda-releases-small-entity-compliance-guide-final-rule-revoke-sois-lowfat-yogurt-and-nonfat-yogurt) 第 58 行明确说明 2022-12-15、2023-04-14 有后续修改。因此详情区别原公报实施日期与现行效力，并将今日完整有效条文标为未知（未核对现行汇编）。政府公报为公开美国联邦机关发布资料，使用元数据与中文事实概述，未转载全文；FDA 网页仅链接及概述事实。

分别在三个角色入口实点：

- `/standards/probiotics`（3 项）→「已发布」（2 项）→ `/standards/probiotics/fda-yogurt-2021-final?status=published` →「关联提案」`/standards/probiotics/fda-yogurt-2009-proposal?status=published` →「关联正式版」原地址 →「益生菌相关」回到已发布的 2 项。
- 同一目录「征求意见」（1 项）→ `/standards/probiotics/fda-yogurt-2009-proposal?status=consultation` →「益生菌相关」回到 1 项 →「清除筛选」回到 3 项。
- 两端类别、日期、案号、历史效力说明、关联依据及修订范围均匹配。实点检查正式规则关联依据 href 指向官方全文；外站正文由前述网页提取另行核对，未在隔离 Chrome 中打开外站。375 像素视口两样例详情与三个已发布目录无横向溢出。

## 读者边界、既有返回与数据不变

负责人及课题 2 读者从 `/?topic=2` 点击「标准 4」→ `/?filter=all&topic=2&type=standard` → `/standards/fecal-transplant/gb-t-41910-2022?topic=2&scope=current&filter=all&arrival=all&type=standard` → 点击「返回原课题」，准确还原原 URL。独立审查发现课题 1 的原收件箱 URL 默认省略 topic，初版进入方向后丢失返回上下文；修复为标准导航显式保留 topic=1，原收件箱 URL 不变。复验负责人及课题 1 读者从带 `?topic=1&type=standard` 的详情打开所属方向、选择已发布、重新进入详情、返回原课题，均回到 `/?filter=all&type=standard`。专项也验证历史累计、收录筛选、人工改判、原全文绑定；独立复审额外核对带课题 1 上下文的 FDA 正式规则与提案往返。

两课题读者在无课题上下文时看到完全相同的公开目录及详情；历史样例服务中直接请求对方课题、带对方课题上下文的方向/样例详情均为 404；私有全文按原授权返回，读者写请求 403。复用原单课题权限专项，确认无私有题名、课题、理由及采集记录泄露。对浏览器请求和 HTTP 专项分别做对账：预热两个负责人课题首页的既有自动初筛后，浏览前后两套 SQLite 全量 dump 相同，完整性 `ok`、外键检查为空；Zotero 替身只收到 GET。

## 独立审查与测试

独立只读智能体首轮专项 7 项通过，发现上述课题 1 返回上下文缺陷（中等优先级；既有专项只覆盖课题 2）。修复后独立复审再次执行专项 7 项全部通过（2.191 秒），差异检查通过，并实际 HTTP 验证课题 1 的两条往返链；结论无剩余阻塞项。主任务复跑专项 7 项通过（2.637 秒），Chrome 实点首轮与修复后复跑均通过，后者增加课题 1 上下文回归。

```bash
python3 -m unittest inbox.test_standards inbox.test_read_scope.ReadScopeTest.test_readers_view_one_topic_and_cannot_write -v
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

Antumi 原配置整链命令两轮均退出码 0。首轮主套件 224 项（208.300 秒，3 项按既有设置跳过），修复后主套件 224 项（210.248 秒，221 通过、3 项跳过），采集套件各 9 项全部通过，差异检查通过。

按 [#21 固定归档与变量](issue21-upgrade-2026-12-10.md#审查修复复跑) 从本仓库导出三个已审查历史版本（183bb285、aa1bbbad、0a822c5c），单独复跑 `inbox.test_maintenance` 16 项全部通过（15.879 秒），覆盖无归档时跳过的三个旧版恢复用例；合计主套件全部 224 项均有通过记录。

原始隔离记录留在当前任务工作树忽略目录 `.rr-inbox/issue81/`：`targeted.log`、`targeted-fixed.log`、`acceptance.log`、`acceptance-fixed.log`、`archived-tests.log`、`serve_trial.py`、`run_browser.py`、`browser.mjs`、`browser-first.log`、`server-first.log`、`browser.log`、`browser-run.log`、`server.log` 及五张隔离详情截图。浏览器复现命令：`python3 .rr-inbox/issue81/run_browser.py`。不公开临时数据库、浏览器配置、运行日志或截图。

本轮为隔离工程交付，无付费获取、持续采集、正式库写入或生产切换；不声称今日完整法律效力。
