# #68 课题登记接入原收件箱：隔离试用与验收

本次交付接续 [#28](https://github.com/bioinfo-truth/research-radar/issues/28)、[#50](https://github.com/bioinfo-truth/research-radar/issues/50)、[#60](https://github.com/bioinfo-truth/research-radar/issues/60) 和 [#64](https://github.com/bioinfo-truth/research-radar/issues/64)。分析基线为 `646dadeeded6554b8fd132c69848779ce3feb069c5f6d293f8171dc456498e19`，开发基线为其后的路线图合并 `97d692bb5c815d62e6752755872dae229d1d810565c7b4d787c8ecc02d4a0d8b`。本页记录同版代码的隔离验收，不代表常驻上线。

## 登记协议与权限

- A/B 永远保留身份 1/2，已存在的配置版本、运行 ID、种子、调度、决定和书目关联不重编号；空的 A/B 仍可从网页设置。新身份由数据库事务分配。课题名不是身份，允许同名。
- `topic_register` 接收稳定的 `request_key` 和完整配置 `name, scope, criteria, query, start, end`，复用网页保存的字段校验、规范化和回溯日期语义。返回 `topic_id`、初始配置 `version`。相同键、相同规范化配置返回原回执（即使后续已修订）；同键不同配置报错，不创建新课题、不覆盖现有配置。并发登记在同一个 SQLite 写事务中分配身份、保存版本、写入回执。
- `topic_read` 不带参数返回所有已分配身份与其 `current`、`history`（从新到旧）；带 `topic_id` 只读一个身份。空的保留槽位当前配置为 null。修订使用 `topic_revise`，提交完整配置及当前 `expected_version`；旧版本拒绝，即使提交的内容恰好与当前版本相同。读取最新配置后再决定是否重试，不能盲目改写。
- 修订配置时仍沿用原版本规则（复制种子、历史关联与决定保留，运行固定入队时的配置版本）。登记本身不发起网络、不给出虚假的已检查水位；首次及换版后需按已保存的窗口发起回溯，成功后才进入既有 PubMed 定时增量逻辑。在线运行中的 worker 每轮重新枚举身份，包括定期引文调度、初筛轮转。不需要重启已运行的 schema 30 负责人服务。
- MCP 为 **负责人本地 stdio**，沿用已有文件和进程授权。只读网页不提供 MCP，不开放负责人入口，不运行写任务。运营人员仍按固定身份分配监听器与网关访问权限。禁止将数据库访问、MCP 进程启动或负责人监听器权限授予单课题读者。此处没有面向不可信本地用户的 MCP 身份验证，也没有新增网络服务。

## 可复现的合成试用

以下从空的临时库开始建立双课题数据；所有标识、检索式及运行输入均为合成。**不要将这些命令指向生产数据库。** 如已有获准试用副本，先按[升级手册](../UPGRADE.md)使用 `upgrade` 和 `reconcile --upgrade`，把实际回执的 ID、版本代入下文。

在仓库根目录执行（Linux/macOS，可取独立临时目录）：

```bash
umask 077
RUN=$(mktemp -d)
DB="$RUN/inbox.sqlite3"
python3 - "$DB" <<'PY'
import sys
from inbox.store import Store
from inbox.test_inbox import Provider
from inbox.worker import collect
s = Store(sys.argv[1])
for i in (1, 2):
    topic = s.for_topic(i)
    topic.save(dict(name=f"Synthetic legacy {i}", scope="Synthetic", criteria="Synthetic",
                    query=f"fixture-{i}", start="2025-01-01", end="2025-01-02"))
    provider = Provider()
    if i == 2:
        provider.ids = ["900000009"]
    topic.enqueue("backfill")
    collect(s, provider, s.claim(topic_id=i))
PY
```

以现有负责人授权启动 MCP；以下每行是一个 JSON-RPC 消息，也可通过支持 stdio 的客户端发送。此独立新库的双课题配置版本为 1、2，因此登记返回身份 3、版本 3，重放返回相同回执。

```bash
python3 -m inbox.monitor_cli --db "$DB" mcp <<'JSONL'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"fixture","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"topic_register","arguments":{"request_key":"fixture-c-registration","name":"Synthetic third topic","scope":"Synthetic observations","criteria":"Synthetic trial","query":"fixture-c","start":"2025-01-01","end":"2025-01-02"}}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"topic_register","arguments":{"request_key":"fixture-c-registration","name":"Synthetic third topic","scope":"Synthetic observations","criteria":"Synthetic trial","query":"fixture-c","start":"2025-01-01","end":"2025-01-02"}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"topic_read","arguments":{"topic_id":3}}}
JSONL
```

启动网页，取终端提示的回环地址。在总览打开「课题 3 · Synthetic third topic」，看到「尚未成功检查」「未建立」及当前版本尚未完成回溯。负责人仍可切换 A/B、手动配置、筛选、回溯、查看历史及已收录文献分析。试用模式禁止真实网络采集。

```bash
python3 -m inbox --db "$DB" --offline --port 0
```

结束该试用进程，再用合成提供器模拟已经入队的 PubMed 回溯（正常在线操作是点击「按已保存窗口回溯」）。合成 C 的两篇中，900000000 已存在于 A，900000001 是 C 独有。此时全局唯一书目 3、各课题关联数 1/1/2，C 版本 3 的窗口为 `[2025-01-01, 2025-01-03)`，水位为 2025-01-03。

```bash
python3 - "$DB" <<'PY'
import sys
from inbox.store import Store
from inbox.test_inbox import Provider
from inbox.worker import collect
s = Store(sys.argv[1])
c = s.for_topic(3)
c.enqueue("backfill")
collect(s, Provider(2), s.claim(topic_id=3))
c.decide(s.work_id("900000000"), "included")
PY
python3 -m inbox.maintenance status "$DB" --topic 3
```

再使用 MCP 修订配置：版本 3 是本例第一次登记的返回值。第一条修订创建版本 4；第二条旧版本重放报错；最后读取的历史为 4、3，查询分别为 fixture-c-revised、fixture-c。新版本需重新完成回溯，旧运行仍指向版本 3。

```bash
python3 -m inbox.monitor_cli --db "$DB" mcp <<'JSONL'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"topic_revise","arguments":{"topic_id":3,"expected_version":3,"name":"Synthetic third topic","scope":"Synthetic observations","criteria":"Synthetic trial","query":"fixture-c-revised","start":"2025-01-01","end":"2025-01-02"}}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"topic_revise","arguments":{"topic_id":3,"expected_version":3,"name":"Synthetic third topic","scope":"Synthetic observations","criteria":"Synthetic trial","query":"fixture-c-revised","start":"2025-01-01","end":"2025-01-02"}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"topic_read","arguments":{"topic_id":3}}}
JSONL
```

重开负责人页面，切换 C 的「历史累计」可见旧运行及收录决定。另开终端，用同一绝对数据库路径启动 A/B 只读监听器（各自取终端提示端口）。只读入口根路径仍为各自课题；尝试 `/?topic=3`、`/catalog?topic=3`、`/analysis?topic=3`、`/monitoring` 或 `/mcp` 均不能访问 C/负责人数据。所有 POST 均返回 403。经另外授权时可用 `--read-only-topic 3` 分配 C 读者。

```bash
python3 -m inbox --db "$DB" --offline --read-only-topic 1 --port 0
# 另一个终端：同一 DB，--read-only-topic 2
```

停止负责人网页后，使用 #64 的分析入口固定 C 的已收录证据并按相同输入标识交付。例：

```bash
INPUT=$(python3 -m inbox.analysis --db "$DB" --topic 3 freeze)
python3 -m inbox.analysis --db "$DB" --topic 3 deliver "$INPUT" type
python3 -m inbox.analysis --db "$DB" --topic 3 deliver "$INPUT" source
```

## 逐项隔离验收

环境：2026-12-11，本地 Linux、Python 3.14.4、SQLite 3.46.1、临时 SQLite 库，合成 PubMed、模型、Zotero 回环服务及 PDF。无真实主题、文库、外部账号或生产服务。复跑：

```bash
python3 -m unittest inbox.test_registration -v
```

| 验收项 | 对应测试/可核对的业务事实 |
|---|---|
| 登记并发及重放 | `test_registration_replay_concurrent_and_revision`：4 个同时启动的 MCP stdio 请求全部返回身份 3、初始版本 3；只有 1 个新课题。相同键不同查询、无效日期和类型被拒绝。 |
| 共享书目/覆盖/决定/全文 | `test_shared_membership_reader_permissions_and_analysis`：全局 3 篇，关联 1/1/2；C 初始运行版本 3、左闭右开窗口 2025-01-01 至 2025-01-03；A 将共享篇改为略过，C 两篇仍收录；共享的 PDF 附件键保持 SHPDF222。拥有 C 权限的读者和负责人从回环 Zotero 取得原合成 PDF，A 无权打开共享篇。 |
| 修改及历史 | `test_registration_replay_concurrent_and_revision`：C 版本 3→4，前后两轮各自冻结相应版本、水位 2025-01-03；旧版修改报错，登记重放仍返回初始版本，历史查询不变。 |
| 页面和分析范围 | `test_shared_membership_reader_permissions_and_analysis`：原 A/B 读者与原负责人网页先启动；登记后负责人能访问 C，A/B 总览不显示 C，越权 GET 404、POST 403、读者 Store 无法启动 MCP。C 分析包含两篇、两种分析模式与证据链接按 C 范围；人工保存成功，重放旧表单 400。 |
| 活跃 worker | `test_running_worker_discovers_third_topic_and_rotates`：运行中有 5+5 的 A/B 积压，首次初筛期间登记 C 并补入 5 篇；前 6 次模型调用为 1,2,3,1,2,3，15 次全部完成。`test_running_worker_discovers_third_topic_for_periodic_collection`：从运行中的两课题 worker 新增 C，回溯完成后由原计时器提交一次增量，并建立 C 的独立引文调度记录。 |
| 升级、复验 | `test_upgrade_copy_with_old_topic_constraints`：从具有 v29 旧约束的双课题库副本升级，逐表对账通过；通过 MCP 登记、重放 C；再次升级和重新打开仍保留登记回执。 |

额外历史版本复验：从上述分析基线用 `git archive <基线> inbox research tests` 提取原仓库代码，在独立临时目录使用当时的 Store、Provider、collect 实际生成 schema 29 文件。A/B 分别保存两个版本，运行分别固定版本 2/4，完成窗口均为 `[2025-01-01,2025-01-03)`，共享篇 A 收录 B 略过；保存 A/B 调度以及规则结果。随后用本版执行 `python3 -m inbox.maintenance upgrade OLD NEW` 和 `python3 -m inbox.maintenance reconcile OLD NEW --upgrade`。两次均返回 matches=true、schema_matches=true、29→30、规则覆盖 expected=3/missing=0、model_selection_changes=0；登记 C 得到身份 3/版本 5，再次升级对账 matches=true。源库无写入。可在回归测试的 v29 约束夹具上等价复验。

## 回归记录

| 命令/试验 | 结果 |
|---|---|
| `test -f inbox/__main__.py` | 通过 |
| `python3 -m unittest discover -v` | 219 项，216 通过，3 项因未指定历史源码夹具跳过；无失败 |
| `python3 -m unittest discover -s research/m0/collection -v` | 9 项全部通过 |
| `git diff --check` | 通过 |
| 以上 3 项默认跳过的旧库回归 | 单独导出历史仓库树，以 `RR_TEST_ISSUE21_OLD_ROOT`（183bb285）、`RR_TEST_ISSUE21_CITATIONS_ROOT`（aa1bbba）、`RR_TEST_ISSUE21_TRIAGE_ROOT`（0a822c5）指向独立目录，执行 `python3 -m unittest inbox.test_maintenance.MaintenanceTest.test_issue15_seed_marking_without_scheduled_tracking inbox.test_maintenance.MaintenanceTest.test_issue17_upgrade_preserves_older_triage_and_requires_current_topic inbox.test_maintenance.MaintenanceTest.test_old_inbox_upgrade_restore_and_offline_due_run -v`；3 项全部通过 |
| 文档中建库、MCP 登记/重放、合成采集、修订/旧版重放、分析 CLI 示例 | 实际运行（不启动长驻网页），退出 0，登记和修订回执、过期拒绝、分析交付符合说明 |
| 新课题推荐选入 | 基于 `tests.test_monitor.MonitorTest` 的合成订阅夹具运行负责人网页，启动后登记 C，推荐表单按身份 3 选入；关联为待筛且选入事件持久记录 C，实际通过 |

开发中间运行记录：新增用例首次执行发现测试辅助方法参数名冲突、带引号的 SQLite DDL 重建问题和调度回执键误用，均修正后通过。一次与源文件修改重叠的全量回归因进程内与子进程读取了不一致的 schema 定义及 MCP 工具集而报告 11 项失败；固定最终代码后重新执行全部指定检查，结果见上表。预期故障注入的错误日志不作为成功证据，依据各测试断言的业务事实验收。

## 限制和接续

- 已完成隔离库和合成输入验收；未执行真实课题登记、外部账号授权、生产数据库迁移、生产进程切换及实际自然到期运行。生产部署由负责人另行安排，须使用授权副本及既有升级/回退流程。
- 本次不新增课题删除/归档、面向外部的 MCP 鉴权或自动改变原推荐优先规则。课题登记不自动发起回溯，首次成功前水位未建立。
- 现有独立分析 CLI 仍要求持有隔离库的负责人授权，并在负责人网页进程未持有该库锁时运行。新课题不改变读者已获授权的范围。
