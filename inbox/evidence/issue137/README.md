# 课题周报离线复核

[M11 · GitHub #137](https://github.com/bioinfo-truth/research-radar/issues/137) · MTEST-25 · 2026-12-13 UTC

| Chromium 视口 | 明亮 | 深色 |
| --- | --- | --- |
| 1360 × 900 | [桌面](1360-light.png) | [桌面](1360-dark.png) |
| 375 × 900 | [窄屏](375-light.png) | [窄屏](375-dark.png) |

## 从明细核算

- 周界是 UTC 周一 00:00 至下周一 00:00，含起点、排除终点。未结束周按生成时刻截断。生成时读取已有回执和决定，历史周也允许补录。截止时间记录这版实际取数时间。
- 首次入题复用「今日发现」在当前权限下的课题历版最早观测。每周按归并后 work ID 取七日并集。发表日期仅说明题录。首次入题时间不可核实时单列待核，不计入某周新增。按现有初筛层次排序，展示当时的自动理由、课题人工修订、冲突及决定，冷缓存只在内存按已有规则计算。
- 路径保留截至生成时的检索、引文、推荐选入及获准期刊命中，包括重复轮次和周外佐证。引文沿用 CitationHistory 的同一种子、方向和文献关系。新增只取确认的正向 later 首见，基线、重复观察、不可比较或缺时间均不增加计数。合并篇数只对首次入题和新增引用取并集。待核可与其他栏重叠。
- 主题检索和期刊沿用 M9 的日期窗口、课题版本及画像校验，当前周覆盖查至 UTC 当日。检索零命中、期刊零命中和引文单轮可比零新增分别解释。未运行、缺窗、失败和部分完成保留回执，不从列表为空推断完整覆盖。
- 标准为既有公共目录，按首次差异检查完成时间计，重复检查保留回执。展开可比对前后元数据及原始摘要。最近尝试沿用 M10 状态。截图中的变更来自合成回放，不代表真实标准发生变化。

## 版本与权限

在一个 SQLite 写事务内分别冻结负责人和课题只读范围。输入包括格式、权限范围、课题版本、周界及覆盖日期、周是否结束、题录与判断、路径、运行及标准证据。沿用分析模块的规范 JSON 和 SHA-256，不请求模型。与最新输入一致即复用版号和原截止时间。新增证据、日期更正、改判或覆盖窗口推进才追加，前版保留。当前版与上一可见版比较。

每次访问页面、历史和条目时在只读事务核验范围、输入摘要、当前成员和路径。任何一项撤权就隐藏整版及其计数和差异，直链返回 404。时间修正不撤销原路径。只读版不包含全库期刊、其他课题决定或负责人版本信息。周报仅展示站内回执，不自动打开全文。无脚本时使用原生表单、链接和展开控件。

## 合成复跑

Linux，CPython 3.13.15，SQLite 3.53.1，Playwright 1.66.0，greenlet 3.5.6，Chromium 151.0.7922.34，pdfinfo 26.01.0。审查收件箱、监测、迁移和测试入口及已有依赖后使用空 HOME、无凭据环境和回环服务。生产代码仅使用标准库及仓库模块。预先指定隔离 Python 环境 VIRTUAL_ENV 和本机浏览器 CHROMIUM。以下从仓库根目录执行。

```sh
fixtures=$(mktemp -d)
mkdir "$fixtures/home"
for rev in 183bb285 aa1bbbad 0a822c5c; do
  mkdir "$fixtures/$rev"
  git archive "$rev" inbox research/m0/collection | tar -xf - -C "$fixtures/$rev"
done
offline_test() {
  env -i HOME="$fixtures/home" PATH="$VIRTUAL_ENV/bin:/usr/bin:/bin" LANG=C.UTF-8 \
    CHROMIUM="$CHROMIUM" RR_TEST_ISSUE21_OLD_ROOT="$fixtures/183bb285" \
    RR_TEST_ISSUE21_CITATIONS_ROOT="$fixtures/aa1bbbad" \
    RR_TEST_ISSUE21_TRIAGE_ROOT="$fixtures/0a822c5c" python -B "$@"
}
offline_test -m unittest -v inbox.test_weekly
offline_test -m unittest -v inbox.test_today tests.test_source_yield inbox.test_run_status \
  inbox.test_read_scope inbox.test_zotero inbox.test_triage tests.test_monitor \
  inbox.test_weekly inbox.test_citation_history
offline_test -m unittest discover -v
offline_test -m unittest discover -s research/m0/collection -v
cp inbox/evidence/issue135_browser.py "$fixtures/"
offline_test -c "import runpy; runpy.run_path('$fixtures/issue135_browser.py', run_name='__main__')"
offline_test -m inbox.evidence.issue137_browser
git diff --check
git diff --cached --check
```

UI-3 夹具给 A、B 各一篇私有文献和同一篇共享文献。共享项三路各两次，各课题新增两篇，A 收录、B 略过。逐项比对每日 ID、路径时间与决定。周报截图在第二版加入人工修订、已有文献的新增引用和两次不同的模拟标准变化，合并仍为两篇。测试另覆盖周界、老文献、未知日期、失败补录、撤权、两范围写入间故障、v33 升级失败回滚再成功及 SQL 转储不变。

浏览器用键盘从今日发现进入只读周报，关闭脚本重看 v1 和共享条目，验证跨课题、全文和直接写入拒绝。脚本开启时切换课题、检查无横向溢出，在四种视口与主题组合保存整页截图。最后撤销共享项可见性并重载历史与直链。

## 实测记录

- 周报 8 项在 Python 3.13.15 和 3.11.16 均通过。定向 168 项（含周报）和 M0 采集 9 项通过，无失败或跳过。全量计数另见同一提交的 PR 交付记录。
- UI-3 和周报两套浏览器脚本均输出 PASS。首次启动时 Playwright 默认寻找的浏览器版本未安装，指定已有 Chromium 后通过。首次长回归因运行中断未得出结论，重新执行后独立计数。
- 外部采集、真实文库、在线标准页面、模型、推送及部署均未运行。测试仅验证离线回放和站内行为。

## 独立复核返工 · MTEST-25

在原提交 `61b4032ac3f8021281c909b0d0b4d8e4451296828bfc0e0a302851f16f5c021f` 和修复后，用上文隔离环境运行评审附件 `offline_test - < review137.py`。原提交四个用例共六个断言失败，修复后四个用例均通过。仓库内另补五项回归，运行 `offline_test -m unittest -v inbox.test_weekly` 即可复核，无需附件。

| 场景 | 核对结果 |
| --- | --- |
| 旧文仅新增后向关系，随后撤权 | 输入格式 2 同时保存运行摘要依赖的路径。每次查看复核课题成员及路径，失权后隐藏整版及其差异。重新生成时，不把不可见的命中推断为已核实零新增。 |
| 输入格式 1 的只读旧版 | 缺少运行摘要授权依据，隐藏引文运行摘要，保留能重新核验的条目。原快照不改写。 |
| DOI 文献补齐 PMID 并归并 | 按现有别名核验目标成员和每条路径，两种权限都能重看原版 3 篇和新版 2 篇。页面单独标注原编号和当前编号。撤销路径后旧版直链失效。 |
| 本周排队 | 以开始或创建时间归入尝试周。空完成时间不再匹配所有周，两周前重跑版号和摘要不变。 |
| 截止与周界 | 按 UTC 秒截断，12:00:00 生成时 11:59:59 的回执可见，12:00:01 的检索、期刊、引文回执不参与路径和覆盖。周外但截止前的补证保留。 |

本次未变更数据库结构。UI-3 和周报脚本均用副本运行，避免覆盖首轮截图。两个脚本在 Chromium 151 均 PASS。全量、定向及独立采集套件计数见 PR 最新交付记录。

## 第二轮时间边界复核

沿用上述隔离环境和命令。评审附件 `python3 -B - < review137_dates.py` 在 f4e04d9 上两例共四个子测试失败。修复后两例通过，前轮 `review137.py` 四例也通过。仓库内 `inbox.test_weekly` 增加以下两项合成回归，覆盖负责人及只读视图。

- 中断标准检查后，开始时间仅用于判断尝试所属周和是否到达快照截止。两周前重跑复用原版，本周可见运行中，截止后一秒开始的检查不可见。无可核实完成时间的检查不计入标准变化。
- 检索完成时间为 NULL 或 `unknown` 时，按创建时间判断尝试是否已发生。两条回执均显示时间未知、未核实，不能补齐缺窗或证明零新增。可核实且超过截止的完成记录仍排除。

## PL 复核后的期刊窗口与命中对账

2026-12-14 UTC，按[原 PR 的返工决定](https://github.com/bioinfo-truth/research-radar/pull/138#issuecomment-7689328158)复核。沿用上述无凭据环境、版本及测试命令。未新增依赖。单独复跑用 `offline_test -m unittest -v inbox.test_weekly -k journal`，两项均通过。

合成画像 v1 的 Extra Journal 连续七个 UTC 单日窗口，最后一日分别为零命中、一条共享文献命中。周报窗口和逐篇路径共用完成时间校验。检查结果如下。

| 最后一次回执 | 负责人周报 |
| --- | --- |
| 完成时间为 NULL、unknown 或仅日期 | 开始时间可证实尝试，保留「完成时间未核实」及末日漏窗，不认定零命中、完整覆盖或已核实路径 |
| 完成时间等于排他截止 12:00:01 | 排除该次回执及路径，保留缺窗 |
| 补齐末日 01:00:00 | 新版分别显示已核实零命中、覆盖完整，后一组恢复一条对应路径 |

更正前后分别重跑均复用版号和输入摘要。历史 v1 内容不变。只读页不披露该期刊，读者版本不因更正而变化。不传快照截止的 M9 查询仍按原窗口和条目读取。浏览器复跑使用 UI-3 与周报脚本副本，保留原截图。完整测试计数见本次交接。
