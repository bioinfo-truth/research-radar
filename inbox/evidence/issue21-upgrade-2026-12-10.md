# #21 单主题收件箱升级验收

2026-12-10 UTC 在任务 worktree 验证。环境为 Linux、Python 3.14.4、SQLite 3.46.1。集成基线为 `d219408c69c2967c3260009228ae1f644035d8a6703e0ff2f26546bbdb397ddb`，旧版来源为 `183bb28561ffcdbf5dc770b58a7b138a97cd27a232eb5d666e4a7ef6507e0387`。隔离服务使用临时 SQLite、回环 HTTP 和合成书目。定时验证注入 PubMed、Europe PMC 和 OpenAlex 的合成响应。HTTP 启动验证拦截出站连接。未调用真实采集、模型或发送服务。

## 复现命令

从任务仓库根目录执行。精确旧版用本仓库的归档副本执行。主收件箱套件在设置旧版目录时包含精确旧版端到端案例。

```bash
mkdir -p .rr-inbox/issue-21
old_dir=$(mktemp -d .rr-inbox/issue-21/old.XXXXXXXX)
git archive 183bb28561ffcdbf5dc770b58a7b138a97cd27a232eb5d666e4a7ef6507e0387 |
  tar -xf - -C "$old_dir"
env -i PATH="$PATH" RR_TEST_ISSUE21_OLD_ROOT="$PWD/$old_dir" python3 -m unittest discover -v
env -i PATH="$PATH" python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --check
git diff --cached --check
```

## 结果

| 验收 | 输入 | 观察与结果 |
| --- | --- | --- |
| SQLite 一致性备份 | 含已提交及未提交事务的 WAL 库 | 已通过。独立备份包含已提交写入，未提交写入不可见。同计数的字段变化会使对账失败，目标冲突及非法源库均被拒绝。 |
| 旧库升级及恢复 | 旧版原生代码生成两版课题、65 篇、1 收录、1 略过；最近轮次 11 采回、3 新增、1 更新 | 已通过。按 PMID 核对全部书目、书目字段及决定，逐行比对主题、批次、运行、发现和水位。v2 的合成水位为 2020-02-01 UTC。生成 65 条 `title-concepts-1` 规则建议。恢复库由旧版打开。旧版、恢复库、升级库依次使用同一路径与端口。集成版离线打开及重开后的记录和调度一致。 |
| 初筛与历史路径 | 三篇合成新增及一篇故意缺少路径的旧书目 | 已通过。逐篇在 HTTP 页面核对初筛、类别、理由、规则版本和保存的 PubMed 定时运行。缺路径条目保留于「历史累计」，显示「发现路径待核」和「首次观察 未知」。 |
| 到期与进程失败 | 从合成水位出发的 51 条主题结果，合成引文一条 | 已通过。正常主题定时器查询后提交首批 50 条，进程随即退出。水位、人工决定和引文到期计划不变。重启仅取第 51 条，完整发布后推进水位；保留到期引文的原计划时间并新增一条。两个来源均由 worker 自动初筛，通过同一 HTTP 入口按主题或定期引文区分。重开保留状态。 |
| 跟踪名单 | 合成旧库无跟踪字段；升级后单独添加两条验证种子 | 已通过。刚升级时无计划、无标记种子。定期轮次只冻结并查询已标记的合成 PMID `900300000`，未标记的 `900300001` 未入队。 |
| 回归验证 | 收件箱、M0 采集验证及 Python 编译 | 54 项收件箱测试、9 项 M0 测试及编译通过。首次单跑时未提供旧版目录，精确旧版案例显示跳过；归档后重跑已通过。 |

合成旧库三篇新增的逐篇结果如下。

| 合成 PMID | 初筛 | 文献类别 | 题名依据 | 发现路径 |
| --- | --- | --- | --- | --- |
| 900300062 | 优先阅读 | 原始研究 | 两个课题概念与随机试验线索 | 已保存的 PubMed 定时轮次 |
| 900300063 | 背景 | 综述或汇总 | 两个课题概念与综述线索 | 已保存的 PubMed 定时轮次 |
| 900300064 | 待核 | 类别待核 | 只有哮喘线索，题名未覆盖两个概念 | 已保存的 PubMed 定时轮次 |

## 真实基准与本次缺项

公开基准记录旧版 `183bb285`、65 篇、末轮 11 采回、3 新增、1 更新以及水位 2026-12-10 UTC。人工收录 43034047 和略过 42728835 保留。 [#13 试用基准](https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7572529971)

本次未获得明确授权可读的原库路径或合规副本。真实库的升级、重开、恢复和对账未运行。PMID 38717124、38896362、42566286 的实际初筛、类别、理由及库内路径均待核。真实跟踪开关、实际名单及自然增量待核。#19 的 42860401、43034047、43109530 来自历史隔离试用。常驻入口切换及下一次自然运行需要单独授权。 [#21](https://github.com/bioinfo-truth/research-radar/issues/21) · [#19 试用记录](issue19-tracking-2026-12-09.md)

## 审查修复复跑

2026-12-10 UTC，Linux x86_64、Python 3.14.4、SQLite 3.46.1、Bash 5.3.9、Git 2.53.0。同一任务 worktree 与集成基线，前次审查树为 `87b485b8a1d5af8818bcab75060b5b5d19cad4c64ebf90554973083a38b02842`。本轮输入为仓库内固定历史版本和临时合成数据库，独立保存原轮记录。三个历史版本均由本仓库 `git archive` 导出。`183bb285` 使用当时的 `Store.save`、`complete` 和 `decide` 建库。#15 使用 `aa1bbbad` 的 `inbox/store.py` 第 96、113、241 行 schema 与该版种子、手动引文接口。#17 使用 `0a822c5c` 的 `inbox/store.py` 第 202、291 行 schema 与该版初筛及人工修订接口。HTTP 验证使用回环地址，采集和失败场景使用测试替身。真实环境未参与复跑。

```bash
set -eu -o pipefail
mkdir -p .rr-inbox/issue-21
review_dir=$(mktemp -d "$PWD/.rr-inbox/issue-21/review.XXXXXXXX")
mkdir "$review_dir/old" "$review_dir/issue15" "$review_dir/issue17"
git archive 183bb28561ffcdbf5dc770b58a7b138a97cd27a232eb5d666e4a7ef6507e0387 | tar -xf - -C "$review_dir/old"
git archive aa1bbbad34589f4179ac4fcb28b34ac24cadf6561bc915c98161b893ce7cf53c | tar -xf - -C "$review_dir/issue15"
git archive 0a822c5c2087a0d844dd4a9930ee13b592f3b8ca2eb807306c41313a06e67c8c | tar -xf - -C "$review_dir/issue17"
env -i PATH="$PATH" RR_TEST_ISSUE21_OLD_ROOT="$review_dir/old" \
  RR_TEST_ISSUE21_CITATIONS_ROOT="$review_dir/issue15" RR_TEST_ISSUE21_TRIAGE_ROOT="$review_dir/issue17" \
  python3 -m unittest -v inbox.test_maintenance 2>&1 | tee "$review_dir/maintenance.log"
env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 RR_TEST_ISSUE21_OLD_ROOT="$review_dir/old" \
  RR_TEST_ISSUE21_CITATIONS_ROOT="$review_dir/issue15" RR_TEST_ISSUE21_TRIAGE_ROOT="$review_dir/issue17" \
  python3 -m unittest discover -v 2>&1 | tee "$review_dir/inbox.log"
env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s research/m0/collection -v \
  2>&1 | tee "$review_dir/m0.log"
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --check
git diff --cached --check
```

| 验收 | 输入 | 复跑结果 |
| --- | --- | --- |
| SQLite 辅助文件 | 不存在的 `-journal`、`-wal`、`-shm` 及目录、源文件符号链接和源文件硬链接别名 | 已通过。打开源库前拒绝，源文件字节、源库后续写入和正常备份均验证成功，拒绝分支无目标或临时目录。初筛未生成的失败升级不会发布目标，临时文件已清理，合成源库和备份仍对账一致。 |
| 演练启动门控 | 直接执行 `UPGRADE.md` 中的 Bash 命令，用记录启动调用的替身代替最终服务进程 | 已通过。三轮各用新目录。升级失败时无目标且启动未触发。删除已升级目标的初筛后，真实 CLI 返回 `matches: false`、退出 1，启动仍未触发。完整对账通过时只启动一次，参数指向本轮目标库。 |
| 初筛覆盖和历史 | `183bb285` 的 65 篇、#17 的既有规则和人工历史、同 schema 的旧规则和过时结果键 | 已通过。完整建议匹配。删掉一条建议即退出 1。旧课题、旧规则及过时题名和身份的结果不能补足覆盖。人工决定和初筛修订的内容变化使对账失败；未补初筛的同 schema 原样恢复仍可按业务记录核对。 |
| 跟踪状态 | #15 的 schema 2、跨课题版本继承的跟踪种子、未标记种子和手动引文轮次 | 已通过。#15 报告可标记及当前版名单，无定期调度能力且 `runtime_enabled=false`。迁移后报告支持定期调度；无已存计划，`runtime_enabled=null`。已有调度记录的合成库同样保留运行开关为未知。 |
| 回归验证 | 精确 `183bb285`、#15、#17 归档，收件箱和 M0 合成套件 | 已通过。维护专项 10 项、收件箱 60 项（含维护专项）、M0 9 项均无跳过，Python 编译与差异检查通过。完整本地日志位于对应演练目录的 `maintenance.log`、`inbox.log`、`m0.log`。 |

## 两种对账模式的复审复跑

2026-12-10 UTC，沿用上述 Linux、Python、SQLite、Bash 和 Git 版本。基线为 `d219408c69c2967c3260009228ae1f644035d8a6703e0ff2f26546bbdb397ddb`，复审输入树为 `76631b4b66d6fd5356fa7145c58eec72b5a160ceefccd3c99872223a68a35475`。

修复前单跑三项对账用例，套件退出 1，保留 `reconcile-before.log`。实际 CLI 对初筛齐全的 #17 schema 3 备份、普通恢复中多一条当前规则建议，均错误退出 0。普通恢复遇到缺失或不同的 schema 版本、额外索引也错误退出 0。旧实现没有新增的 `schema_matches` 字段。

| 验收 | 合成 SQLite 输入 | 修复后 CLI 结果 |
| --- | --- | --- |
| 升级版本及覆盖 | 初筛齐全的 #17 schema 3 备份；缺失版本号（为 0）、schema 4、未来版本及缺失初筛表 | 已通过。错误目标退出 1。#17 初筛已齐全时可正常升级至 schema 5，原有建议全部保留且新增建议数为 0。合法升级及同版本补初筛退出 0。 |
| 恢复精确对账 | 原样恢复、已存业务记录改变、schema 版本或索引改变、仅多一条当前规则建议 | 已通过。原样恢复退出 0，其余退出 1。多余建议记录为 `added: 1`、`derived_added: 0`。 |
| 升级允许的派生记录 | 只补一条源库缺失的当前规则建议；另加其他规则的建议；改写已有同键建议的理由 | 已通过。第一种退出 0，单列 `derived_added: 1`。额外规则或既有理由变化使对账退出 1。 |
| 完整回归 | 按上节命令归档精确 `183bb285`、#15 和 #17，运行维护、收件箱、M0、编译及差异检查 | 已通过。维护 12 项、收件箱 62 项（含维护）、M0 9 项，均无跳过。辅助文件名、演练启动门控和跟踪状态通过原有用例。 |

复跑命令沿用上一节，使用隔离目录中的 `maintenance-final.log`、`inbox-final.log` 和 `m0-final.log` 保存最终结果。真实原库副本、三篇真实候选的初筛与路径、真实跟踪开关和名单、常驻入口切换及自然续跑仍未验证。

## 必需结构与初筛内容复审

2026-12-10 UTC，Linux x86_64、Python 3.14.4、SQLite 3.46.1、Bash 5.3.9、Git 2.53.0。集成基线 `d219408c69c2967c3260009228ae1f644035d8a6703e0ff2f26546bbdb397ddb`，本轮输入树 `c0ad3435c548f6add6b8d877265c68cb3a9be86b7ba6324689497a7f64721797`，复审 `81a6d2c9-b54a-4d74-a8b3-9c19fa9b94b1`。沿用上文三个固定仓库归档，所有数据库和故障注入均为隔离合成输入，服务验证使用回环及离线替身。

修复前后使用 `python3 -m inbox.maintenance backup SOURCE TARGET` 和 `python3 -m inbox.maintenance upgrade SOURCE TARGET` 生成实验副本，再用 `python3 -m inbox.maintenance reconcile --upgrade SOURCE TARGET` 跑下列反例。修复前两条反例均退出 0，详见演练目录的 `cli-before.log`。修复后保留 `cli-after.log` 和三份 `cli-*.json`。维护专项初次复跑有 1 项失败，因为旧断言仍要求缺表的 stderr 文本。该案例现核对拒绝退出码及 JSON 的结构差异、初筛缺失和移除计数。

| 验收 | 合成输入 | 复跑结果 |
| --- | --- | --- |
| 仅重标 #17 版本 | 精确 #17 schema 3，已存两条初筛，仅将副本版本标记改为 5 | CLI 退出 1，`schema_matches=false`，指出 `citation_schedule` 缺失及 `citation_run`、`citation_task`、`work` 结构差异。正常迁移退出 0，保留两条既有初筛。 |
| 声明当前版本的异常结构 | 分别移除计划表、调度时间列、任务跟踪理由列、PubMed 运行检索摘要列、单活运行索引 | 通过。普通恢复和升级对账均拒绝，与原库比较及异常库自比均退出 1。 |
| 规则内容 | 新增的合成原始研究建议保留键，先同时改档次和理由，再逐项测试档次、相关度、类别、理由、依据和错误状态 | 合法回填退出 0，`derived_added=1`。篡改退出 1，`added=1`、`derived_added=0`。新建议的入库时间允许不同，源库已有建议的入库时间变化使对账失败。 |
| 迁移新增数据与原有事实 | #15 的合法旧结构，修改新任务列并加一条计划；精确 `183bb285` 路径缺失书目被改作首次观察已知；注入迁移错误清掉旧版收录决定 | 通过。对账拒绝新任务列、计划和书目首次观察变化。注入错误时升级拒绝发布，即使迁移对照快照会重复该错误。 |
| 调度续跑和记录对账 | 精确旧版升级后执行原有中断、重启及定时引文演练，再备份完整计划与已运行轮次 | 通过。两种模式接受原样副本，拒绝删除调度计划及更改轮次计划时间。 |
| 完整回归 | 精确 `183bb285`、#15、#17，本节 CLI 与上文套件命令 | 维护 14 项、收件箱 64 项（含维护）、M0 9 项均通过，无跳过。Python 编译、工作区与暂存差异检查通过。 |

从仓库根目录沿用「审查修复复跑」的归档与测试命令，在各测试命令中使用同一 `review_dir`，设置所列三个归档变量。两项聚焦 CLI 复现可执行下列命令，测试内部生成 SQLite 副本并调用维护入口。

```bash
env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 RR_TEST_ISSUE21_TRIAGE_ROOT="$review_dir/issue17" \
  python3 -m unittest -v \
  inbox.test_maintenance.MaintenanceTest.test_issue17_upgrade_preserves_older_triage_and_requires_current_topic \
  inbox.test_maintenance.MaintenanceTest.test_upgrade_validates_every_new_rule_payload_field
```

本轮完整日志在隔离演练目录的 `maintenance-final.log`、`inbox-final.log`、`m0-final.log` 和 `checks-final.log`。真实库副本、三篇实际候选逐篇结果、实际跟踪开关与名单均未验证。原入口切换和下一次自然续跑仍需单独授权。

## 已存模型选择与 PubMed 续跑顺序复审

2026-12-10 UTC，Linux x86_64、Python 3.14.4、SQLite 3.46.1、Bash 5.3.9、Git 2.53.0。集成基线 `d219408c69c2967c3260009228ae1f644035d8a6703e0ff2f26546bbdb397ddb`，复审输入树 `67daf92c4df604f9967c57d0e3c4c6b4e11cd6107ca6249e986150d76d5e0616`，独立复审 `92d5b575-e798-4477-9e0d-06bb2ae8c24b`。延续三份固定历史归档，使用临时合成 SQLite、回环 HTTP 和离线替身。

| 验收 | 合成输入 | 复跑结果 |
| --- | --- | --- |
| 同秒建议 | 同书目、课题、题名和身份，写入不同模型的不同档次 | 修复前，仅改变 SQLite 相对行序就使无模型配置页面由「背景」变为「优先阅读」，普通及升级对账均错误退出 0。修复后，两种对账均退出 1，记录增删仍为 0，`model_selection_changes=1`。原样恢复和合法规则回填退出 0。重新编号或交换未被选中的两条判断也退出 0。 |
| 精确 #17 迁移 | schema 3 的历史版本内有两条同秒模型判断，当前版本缺少规则 | 正常迁移和规则回填退出 0。目标副本被反序时升级对账退出 1。给正常迁移和对账迁移同时注入反序时，源库所选判断核对失败，升级副本未发布。 |
| 已提交 PubMed 批次续跑 | 两条合成 PMID 反序暂存并报告同一 DOI。恢复副本执行 SQLite `ANALYZE` | 修复前，对账通过后续跑，扫描计划不同使 DOI 归属改变。发布按 PMID 排序后，两库续跑均将 DOI 归给 `900300000`，保留两条发现路径。引文发布按来源记录键排序，调度选取按显式 ID，页面的路径轮次号经过排序。 |
| 完整回归 | 精确 `183bb285`、#15、#17 归档及全部离线套件 | 维护 16 项、收件箱 66 项（含维护）、M0 9 项均通过，无跳过。Python 编译及工作区、暂存差异检查通过。 |

沿用「审查修复复跑」中的归档、套件及编译命令。聚焦用例使用 `python3 -m unittest -v` 运行下列测试。第三项须设置上文的 `RR_TEST_ISSUE21_TRIAGE_ROOT`。

```text
inbox.test_maintenance.MaintenanceTest.test_reconcile_preserves_the_selected_saved_model
inbox.test_maintenance.MaintenanceTest.test_resuming_pubmed_keeps_doi_ownership_after_analyze
inbox.test_maintenance.MaintenanceTest.test_issue17_upgrade_preserves_older_triage_and_requires_current_topic
```

原失败记录为隔离演练目录中的 `model-order-before.log` 和 `pubmed-resume-before.log`。最终结果保存在同目录的 `maintenance-final.log`、`inbox-final.log`、`m0-final.log` 和 `checks-final.log`。真实库副本、三篇真实候选的逐篇结果和实际跟踪状态未验证。原入口切换及自然续跑仍需单独授权。

## PR 说明草稿

目标分支为 `m1/literature-inbox`。交付可复用的 SQLite 一致性备份、离线迁移、逐行对账和旧版恢复。升级验收检查当前版本的必需结构、迁移前的业务事实、迁移新增字段和当前规则的初筛覆盖。只允许补入源库缺失且与实际规则输出一致的建议。恢复对账要求 schema 和已存记录一致。两种对账均核验未配置模型时选中的已存判断。演练在对账通过后启动，状态分别展示种子标记、调度能力和已存计划。收件箱按已存记录展示路径，显示实际初筛规则版本，并保留现有主题与引文处理流程。精确旧版合成库的备份、恢复、同一入口切换、重启续跑和自动初筛验证已通过。真实库逐篇核验、实际跟踪状态、原入口切换和上线后自然续跑仍待取得授权或合规副本。关联 [#21](https://github.com/bioinfo-truth/research-radar/issues/21) 和 [#13 基准](https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7572529971)。
