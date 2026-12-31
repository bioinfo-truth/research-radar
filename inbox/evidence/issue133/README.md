# 三栏收件箱离线复核

[GitHub #133](https://github.com/bioinfo-truth/research-radar/issues/133) · MTEST-19 · 2026-12-13 UTC

同一份合成库，课题 A 的历史累计、主题检索新增、全部状态，选中共享项。当前建议为人工修订的「优先阅读」，决定为「收录」。下图使用未连接文库的负责人入口，缺摘要和 PDF 均有提示。

| 视口 | 明亮 | 深色 |
| --- | --- | --- |
| 1440 × 1120 | [桌面](1440-light.png) | [桌面](1440-dark.png) |
| 375 × 1800 | [窄屏](375-light.png) | [窄屏](375-dark.png) |

## 复跑条件

Linux、Python 3.13.15、SQLite 3.53.1、Playwright 1.66.0、Chromium 151.0.7922.34、pdfinfo 26.01.0。预先备好独立 Python 环境、中文字体和浏览器。以下命令从仓库根目录运行，`CHROMIUM` 指向已有浏览器。测试只用临时数据库和回环服务，使用空的 HOME，不带账号或凭据。

```sh
fixtures=$(mktemp -d)
mkdir "$fixtures/home"
for rev in 183bb285 aa1bbbad 0a822c5c; do
  mkdir "$fixtures/$rev"
  git archive "$rev" inbox research/m0/collection | tar -xf - -C "$fixtures/$rev"
done
offline_test() {
  env -i PATH="$PATH" HOME="$fixtures/home" LANG=C.UTF-8 CHROMIUM="$CHROMIUM" \
    RR_TEST_ISSUE21_OLD_ROOT="$fixtures/183bb285" \
    RR_TEST_ISSUE21_CITATIONS_ROOT="$fixtures/aa1bbbad" \
    RR_TEST_ISSUE21_TRIAGE_ROOT="$fixtures/0a822c5c" python "$@"
}
offline_test -m inbox.evidence.issue133_browser
offline_test -m unittest -v inbox.test_read_scope inbox.test_zotero inbox.test_triage \
  tests.test_monitor.MonitorTest.test_recommendation_forms_return_to_source_after_save_and_stale_submission \
  tests.test_monitor.MonitorTest.test_inbox_abstract_uses_saved_recommendation_without_exposing_monitor_to_reader
offline_test -m unittest discover -v
offline_test -m unittest discover -s research/m0/collection
git diff --check
```

[浏览器脚本](../issue133_browser.py) 复用 UI-1 的合成夹具，复跑会更新本目录四张截图，文献入题时间随运行变化。通过时最后一行是 `PASS`。UI-1 原脚本也可用 `offline_test -m inbox.evidence.issue125_browser` 复核，会覆盖其自己的截图，本次将其截图输出重定向到临时目录。

## 检查点与预期

1. A、B 各有一篇独有文献，共享第三篇。A 收录、B 略过。切换明暗、检查键盘和窄屏列表往返，长标题可换行，页面无水平溢出。
2. 历史累计、主题检索新增、临床和随机试验两个标签下，切到下一篇并预览。切换课题再返回，刷新后选中项和详情滚动偏移保留，勾选已清空。预热离线题名缓存后，浏览与只读操作前后的 SQL 转储一致。
3. 负责人能搜索到 B 独有文献。仅 A 权限的读者搜索结果为空，没有写命令。P 经原全文路由读取本地模拟 Zotero 附件。单元测试还覆盖越权直链、撤权、跨课题笔记隔离和拒绝写入。
4. 两个标签页打开同一待筛项。首个收录后列表为空，旧页略过返回 400。刷新改判后，首个标签页的过期撤销也返回 400。最新撤销恢复原态。验证批量略过、整批撤销、无脚本单篇表单及撤销。单元测试另核对重复提交、混入异题条目、改回原值后的旧请求、失败初筛及重试。
5. UI-1 浏览器复核包括推荐导航、标准、分析、监测与配置、无脚本及存储不可用。UI-2 脚本允许 Chromium 内置 PDF 查看器的本地资源，检查网页请求没有访问外部站点。

## 阅读位置回归

以上 UI-2 脚本包含两项返工回归。原提交 `19f15ed` 在评审脚本中两项均失败，修复后原脚本两项均通过。

- **375 × 812**　打开 A 的历史累计、主题检索新增，点第二篇私有文献，再点「返回列表」并刷新。原先页面锚点 `#candidates` 导致选中首篇，按 X 误改共享项。现在列表高亮、详情和操作记录都指向同一篇私有文献。刷新前后 SQL 转储相同，X 仅将该篇从待筛改为略过，共享项仍收录，Z 撤销。
- **1100 × 620**　给 A 私有文献添加 24 行合成笔记，展开并滚到底，再切到 B、返回 A 并刷新。原先笔记折叠，评审夹具的详情偏移从 807 降至 115。现在先恢复该文献展开的区块，再恢复滚动位置。断言偏移与离开前相等，不依赖固定字体或像素值。B 和显式定位的另一篇文献均不继承该笔记的展开状态。

标签页只保存区块名称及已有的定位信息，不保存笔记正文或表单草稿。

## 边界

SQLite schema 33 新增课题笔记与阅读操作记录。只读库须先由负责人升级。旧决定保留，只有新表单产生的操作具备完整撤销记录。未使用真实文库、主题配置、临床数据或在线模型，未验证外部采集、真实 Zotero 服务、其他浏览器或部署。
