# 今日发现与雷达离线复核

[GitHub #135](https://github.com/bioinfo-truth/research-radar/issues/135) · MTEST-21 · 2026-12-13 UTC

| Chromium 视口 | 明亮 | 深色 |
| --- | --- | --- |
| 1360 × 900 | [桌面](1360-light.png) | [桌面](1360-dark.png) |
| 375 × 900 | [窄屏](375-light.png) | [窄屏](375-dark.png) |

截图展示负责人在 A 的主题检索组选择共享文献。图片保留整页，包含运行依据。

## 如何核数

- 每次打开从同一 SQLite 只读事务生成统计、工作集合和明细。使用 UTC 自然日，包含当日零点，排除次日零点。当天只反映截止快照的观测。刷新及返回重新读取，期间新增证据或决定可能改变集合。
- 发表日期沿用题录。范围内首次发现取可见课题首次入题和可见期刊命中完成时间的最小值。缺失历史时间则显示未知。期刊窗口起日不充当完成时间。首次入题沿用各课题全部版本中检索完成、引文任务完成或推荐选入的最早证据。未知入题单独列出，重复检查不会产生新入题。
- 漏斗分母为当日入题的 work ID 并集。已处理含收录与略过，决定冲突不计已处理。合计时仅需一个当日入题的课题满足条件。七日趋势每天分别取并集，按七日峰值缩放。不同日进入不同课题的同篇可以在两天各出现一次。热度没有预测或质量含义。
- 来源分母同漏斗。分子为截至快照有该路径的当日新增文献，包含其他日期的回放，保留每次的时间、轮次和来源。推荐选入单列。全库期刊仅关联到当前范围内已有的文献。M9 独有取当前研究画像、所选日窗口的来源收益报告独有集合与同课题当日新增的交集，再跨课题去重。缺失覆盖、身份待核、历史不明遵循 M9 的保守归因。无可靠依据显示横线。
- M10 逐课题显示最新尝试和最近成功，期刊按全库来源别名。条目按任务和来源分列，需核对数按状态行计。只有已启用追踪且有持久化到期依据才能报逾期。成功零新增取单次回执，期刊列命中数。只读入口不展示全库期刊和原始任务数量。无成功记录不推断零新增。
- 收件箱读取历史累计并按 work ID 定位。通过原有权限、版本校验和撤销接口处理，浏览时不填充初筛缓存。脚本仅增强雷达切换动画，系统减少动态效果时关闭。无脚本可用链接逐条阅读。

## 离线复跑

Linux、CPython 3.13.15、SQLite 3.53.1、Playwright 1.66.0、Chromium 151.0.7922.34、pdfinfo 26.01.0。审查本仓库收件箱、监测和测试入口及依赖后，使用独立虚拟环境、空 HOME 和回环服务。生产代码仅用标准库和仓库模块。浏览器验证使用本机已有 Playwright、greenlet 3.5.6 和 Chromium。无需联网安装。以下在仓库根目录运行，预先设置 VIRTUAL_ENV 和 CHROMIUM 为隔离环境和浏览器可执行文件路径。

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
    RR_TEST_ISSUE21_TRIAGE_ROOT="$fixtures/0a822c5c" python "$@"
}
for n in 125 133; do
  cp "inbox/evidence/issue${n}_browser.py" "$fixtures/"
  offline_test -c "import runpy; runpy.run_path('$fixtures/issue${n}_browser.py', run_name='__main__')"
done
offline_test -m inbox.evidence.issue135_browser
offline_test -m unittest -v inbox.test_today tests.test_source_yield inbox.test_run_status \
  inbox.test_read_scope inbox.test_zotero inbox.test_triage tests.test_monitor
offline_test -m unittest discover -v
offline_test -m unittest discover -s research/m0/collection -v
git diff --check
git diff --cached --check
```

## 输入与结果

[合成数据与集合断言](../../test_today.py)沿用 UI-2 的三个 PMID。A、B 各有一篇私有项和共享项 900000003。A 收录共享项，B 略过。两次检索、两次引文、两次期刊命中，模拟期刊时钟已到次日，未连接采集服务。[浏览器脚本](../issue135_browser.py)重新生成本目录四张图，时间随执行变化。

- A、B 当日各 2 篇，合计 3 篇。已处理各 1 篇，收录分别为 1、0。共享项每课题可查三类路径六条证据。自动逐组核对漏斗、来源和七日趋势的 ID 与链接，覆盖跨日、未知时间、旧文新入题及跨窗重放。M9 另测独有正例、身份待核和覆盖不足。M10 核对未运行、成功零新增、部分成功、失败、逾期、未知及最近成功。
- UI-1、UI-2、UI-3 均输出 PASS。无脚本 A 读者无法读取 B 的私有文献、决定及越权全文，越权链接返回 404，写入返回 403。浏览、预览前后 SQL 转储相同。负责人略过、收录和撤销仅更改当前课题的决定。旧标签页提交返回 400，转储不变。UI-2 另以回环模拟附件验证授权全文。
- 初次运行未指定已安装的 Chromium，Playwright 默认版本缺失。指定 CHROMIUM 后成功。初版旧页用例对已收录项重复按 A，按钮不可用导致超时。改用可用的略过操作并增加待筛项相反决定的过期提交。首次全量 308 项，缺少三个历史导出目录而跳过 3 项。补齐上列源码导出后全量复跑。
- 未使用真实文库、配置、凭据、科研或临床资料。外部检索、真实 Zotero、部署以及其他浏览器均未运行，验证范围限离线合成数据。
- 追加检查从已收录组略过后返回的情况。首次在收件箱加载完成前发送快捷键，等待导航超时。等待加载后复跑，通过并加入 UI-3 脚本。原组变空时保留筛选并说明所选项已离开。
- 最终定向 151 项、全量 311 项、M0 采集 9 项均通过，无失败或跳过。定向测试包含在全量中。工作区和暂存差异检查通过。

## 独立评审返工复核 · 2026-12-13 UTC

在原提交 `ee8f8e509e7c7a6cf82ca9b80405d654402f45b3bbf49a22e871baad25c1048a` 和修复后各运行一次评审附件 `offline_test -B < reproduce135.txt`。同一隔离环境和合成输入，三项均先复现。下列仓库内回归可独立复跑，无需附件。

| 检查 | 原提交 | 修复后实测 |
| --- | --- | --- |
| 从引文组打开共享项，再分别点收录、本期新增、临床类型 | 三次都丢失返回入口，初筛缓存各从 0 行变 2 行 | 三次均可返回，SQL 转储不变，缓存仍为 0 行 |
| PRIMARY 与 BACKGROUND 首次打开和刷新 | 优先阅读、背景、待核分别为 0、0、2 | 均为 1、1、0，与普通收件箱一致，沿用题名规则在内存补算 |
| M9 完整覆盖、唯一新增文献身份待核 | 独有显示 0 / 1 | 显示横线和无法归因提示。另测已确认独有 1 / 1、确认重合 0 / 1 |

```sh
offline_test -m unittest -v \
  inbox.test_today.TodayTest.test_same_topic_filters_preserve_origin \
  inbox.test_triage.TriageTest.test_today_cold_inbox_matches_normal_tiers_without_caching \
  tests.test_source_yield.YieldTest.test_today_unattributed_is_not_a_measured_zero
offline_test -m inbox.evidence.issue135_browser
```

上列三项回归均通过。UI-3 增加开启和关闭脚本两种路径，依次切换决定、入题时间、一级类型、标签表单和版本范围，刷新后返回，核对原日期、引文组、选中文献及整库 SQL 转储。UI-1、UI-2、UI-3 均输出 PASS。此次将三个脚本复制到隔离目录执行，保留原截图。上文定向命令复跑 154 项通过。全量和 M0 以原 PR 最新提交的交付记录为准。
