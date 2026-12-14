# UI-4 引文图谱合成回放

MTEST-58 · 2026-12-14 · Linux 隔离环境，空 HOME，断外网，仅启用回环。使用临时 SQLite 与合成题录，不连接真实来源、文库或模型。

| Chromium 视口 | 明亮 | 深色 |
| --- | --- | --- |
| 1280 × 900 | [最新关系](1280-light-latest.png) | [组合过滤空态](1280-dark-empty.png) |
| 360 × 900 | [截断回执](360-light-partial.png) | [基线双源详情](360-dark-detail.png) |

## 口径

- 以课题和种子 PMID、DOI 组合跨版本匹配，按当前书目 ID 归并节点。同篇双向保留两条边。只纳入已有可见关系，排除待核路径、身份未定、归并待审和种子自身。重新请求详情时再核对课题、时点、方向、年份与边。撤权后旧地址返回 404。
- 截止时点含当秒所有已观测任务。同秒顺序沿用引文历史。回放重建关系，书目信息用当前版本。未知时间的记录只出现在最新视图。首次入题取当前获准渠道中最早的可核时间。年份只筛选邻文的发表日期。
- 增长统计按方向去重的首次观测关系，含参考文献和被引论文。沿用双源基线，定期跟踪只查前向。缺基线、覆盖不全或路径待核时，不把缺少新增证据记为零。分组显示对应轮次的已核实新增。题名词按筛选内每篇邻文首见轮次去重，仅列最多八个高频连续字母串，去掉单字符和少量英文停用词。连续汉字保留为整体，未做中文分词、摘要分析或主题推断。

## 输入与实测

合成数据由 `inbox/test_citation_graph.py` 生成。2026-05-01 至 03 每日 12:00 UTC 依次记录基线、重复、加入新引用。课题 B 的第 4 轮包含共享 C 和独有的 violet。

| 操作 | 预期与实测一致 |
| --- | --- |
| A 回到首轮，反复读取 | S → R、C → S，3 点 2 边。C 只占一个节点，两条路径分别来自 Europe PMC 和 OpenAlex |
| 重复采集后加入 D → S | 第 2 轮新增 0，第 3 轮新增 1，累计 4 点 3 边。回退首轮不见 jade 及后续回执 |
| 只看 2025 年 | 前向只有 D，后向空。截断时提示部分覆盖，保留已确认出处 |
| 跨课题与撤权 | 负责人切换后不混入另一课题独有记录。只读 A 不出现 B 的独有题名或回执。越权、撤权及筛选外详情返回 404 |
| 浏览器操作 | 四组均通过。点击种子进入，列表按 Enter 打开两条出处，跳回文献，再点击图中 R 核对单条出处。每组检查 6 个页面状态的图与列表数量、横向溢出、请求范围及页面错误 |

## 复跑

Python 3.14.4，SQLite 3.46.1。应用无新增依赖。可选浏览器检查用本机 Node.js 22.22.3、Playwright Core 1.66.0（包内 LICENSE 为 Apache-2.0）和 Chromium 151.0.7922.34。未将工具或浏览器打包。指定本机 `PLAYWRIGHT_CORE` 模块目录与 `CHROMIUM` 可执行文件，按需设置已有空目录 `GRAPH_OUTPUT` 导出截图。

先在检出阶段准备仓库的历史对象。部分克隆可用以下命令预取所需路径。进入无凭据、断外网环境后从仓库根目录运行后续测试。

```sh
for rev in 183bb285 aa1bbbad 0a822c5c a90362718abd 334c1dbda004 3ef473eb2642; do
  git archive "$rev" inbox research/m0/collection >/dev/null
done
```

```sh
fixtures=$(mktemp -d)
for rev in 183bb285 aa1bbbad 0a822c5c; do
  mkdir "$fixtures/$rev"
  git archive "$rev" inbox research/m0/collection | tar -xf - -C "$fixtures/$rev"
done
export RR_TEST_ISSUE21_OLD_ROOT="$fixtures/183bb285"
export RR_TEST_ISSUE21_CITATIONS_ROOT="$fixtures/aa1bbbad"
export RR_TEST_ISSUE21_TRIAGE_ROOT="$fixtures/0a822c5c"
python3 -B -m unittest inbox.test_citation_graph
python3 -B -m unittest discover -v
python3 -B -m unittest discover -s research/m0/collection
python3 -X pycache_prefix="$fixtures/cache" -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
node inbox/evidence/graph_browser.cjs
git diff --check
```

## 检查记录

首轮发现 338 项，其中 8 项因部分克隆缺少历史对象、隔离环境无法联网而失败，3 项因未指定升级夹具跳过。补齐上述归档后，维护模块 16 项通过，图谱、只读范围、引文历史、来源收益、今日发现、周报和分析合计 86 项通过（含图谱 8 项）。M0 另 9 项通过。编译与差异检查通过。一次全量复跑因运行时限中断，最终全量结果在拉取请求中记录。未测试其他浏览器、真实外部集成、部署或实际试用，范围限于本地合成数据。

## 2026-12-14 引文增长复核

评审附件在首版 `06cec9b` 复现 3 项失败。修复后在上述隔离环境运行 `python3 -B < MTEST-58-review.py.txt`，3 项通过。仓库内可独立复跑 `python3 -B -m unittest inbox.test_citation_graph`，11 项通过，新增以下三项。

- 同轮既有已知文献又有冲突记录，收尾前不报零。收尾后仍有待核路径的方向保持未知，另一完整方向确认零新增。
- 两条标识经后续来源归并后，按同一快照中的当前路径核对可见性。合并为一条边，四条来源路径可查，三轮分别为未知、0、0。
- 首轮覆盖不足已见的文献，在第二轮建立完整空基线后重现。按引文回执逐轮判定，结果为未知、未知、0。

重新执行浏览器四组、M0 九项、编译及差异检查均通过。无新增依赖。范围仍限合成数据。
