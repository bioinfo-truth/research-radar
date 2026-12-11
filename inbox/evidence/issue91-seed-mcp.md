# #91 负责人关键文献 MCP：隔离验收

事项：[Research Radar #91](https://github.com/bioinfo-truth/research-radar/issues/91)。实际开发起点：获取的 `origin/main` 为 `437b88796e2624c3c1c31a034df310b74b3166157639f3ea81c2cbef595efffd`（含路线图 PR #92）。沿用 [#68](issue68-topic-registration.md) 本地负责人边界和 [#19](issue19-tracking-2026-12-09.md)、[#56](issue56-citation-history.md) 的同一套种子、跟踪和引文关系。

## 最小 MCP 调用

仅在私有临时目录运行。下例先保存两个合成课题，然后使用已授权的本地 stdio 入口。样例文献使用 [PubMed 39530534](https://pubmed.ncbi.nlm.nih.gov/39530534/) 的公开编号及简写题名（核对于 2026-12-11 UTC）；课题配置与两类理由均为试用输入。

```bash
umask 077
RUN=$(mktemp -d)
DB="$RUN/inbox.sqlite3"
python3 - "$DB" <<'PY'
import sys
from inbox.demo import DEMO
from inbox.store import Store

store = Store(sys.argv[1])
for i in (1, 2):
    store.for_topic(i).save(dict(DEMO, name=f"Synthetic topic {i}", query=f"fixture-{i}"))
PY
python3 -m inbox.monitor_cli --db "$DB" mcp <<'JSONL'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"fixture","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"topic_seed_read","arguments":{"topic_id":1}}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"topic_seed_register","arguments":{"topic_id":1,"expected_version":1,"request_key":"demo-register-39530534","pmid":"39530534","title":"Kao et al. — multicenter randomized Crohn’s disease trial","direction":"克罗恩病随机试验证据","reason":"用于对照后续随机试验的设计与结局定义。"}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"topic_seed_set_tracking","arguments":{"topic_id":1,"expected_version":1,"seed_id":1,"request_key":"demo-track-on","tracking":true,"tracking_reason":"核对后续综述如何引用这项随机试验。"}}}
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"topic_seed_read","arguments":{"topic_id":1}}}
{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"topic_seed_set_tracking","arguments":{"topic_id":1,"expected_version":1,"seed_id":1,"request_key":"demo-track-off","tracking":false}}}
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"topic_seed_read","arguments":{"topic_id":1}}}
JSONL
```

客户端根据读回的 `version` 和登记回执的 `seed_id` 发送后续请求；上面的值仅适用于这个空库。工具结果在 `result.content[0].text`（JSON 字符串），先检查 `result.isError`。同一操作重试用同一业务 `request_key`，JSON-RPC 的消息 `id` 可变化。回读应依次得到空列表、跟踪开启、跟踪关闭（上次理由仍在）；想在网页查看开启状态，可先发送到 id 5 为止。完整接口见 [负责人 MCP 说明](../MONITORING.md#登记关键文献与管理跟踪标记)。

## 原网页核对路径

```bash
python3 -m inbox --db "$DB" --offline --interval-seconds 0 --tracking-interval-seconds 0 --port 0
```

打开终端提示的回环地址，访问 `/?topic=1`，在「课题种子」核对 PMID、研究方向、入选理由和长期跟踪提示。访问 `/?topic=2` 核对其他课题不显示新种子。带有合成引文记录的验收库还通过 `/?topic=1&arrival=citation` 核对取消跟踪后书目的原引文路径；上面的最小调用没有采集步骤，因此不会凭空出现引文。未新增网页或读者 MCP 入口。

## 逐项回执

从仓库根目录运行：

```bash
python3 -m inbox.test_seed_mcp --receipt /tmp/issue91-seed-mcp-receipt.json
```

已完成的 [JSON 回执](issue91-seed-mcp-receipt.json) 记录实际 MCP 返回值、网页路径及逐阶段队列/定时快照。环境为 Linux x86_64、Python 3.14.4、SQLite 3.46.1，使用双课题临时库、实际回环 HTTP、实际 stdio 子进程及合成引文提供器。未连接生产数据库或真实采集服务。

| 核对项 | 已通过的业务事实 |
|---|---|
| 登记、回读、原网页、课题隔离 | 课题 1 新增一条公开样例（种子 ID 3），MCP 与原网页的 PMID、理由一致；重启 stdio 后用同键重放仍是一条，课题 2 种子清单逐字段不变。 |
| 并发、冲突、回滚 | 四个独立 stdio 进程并发用同一键均返回同一回执；同键改内容、同键改操作、换键重复 PMID 或已存在 DOI 均拒绝。隔离库注入回执写失败后，种子写入和标记修改分别回滚，解除注入后同键成功。 |
| 跟踪开关与关系保留 | 原网页和 MCP 回读开启及显式理由；取消后只改变标记，保留理由、种子、合成引文路径及已收录决定。登记和开启的迟到重试及网页修改前的旧 MCP 请求均不会撤销新的跟踪决定。 |
| 旧种子、权限、版本 | 原网页 `POST /seed` 建立的 DOI 种子可通过 MCP 读写跟踪，回到网页仍能操作。读者 POST 403、`/mcp` 404、只读 Store 无法启动 MCP，负责人网页无令牌 POST 403；错误课题种子 ID、过期版本及新版中的旧种子 ID 均拒绝。 |
| 采集与全局定时 | 登记前已有待采 PubMed 队列和课题 2 的历史定时行；登记前后全行一致。单独手工调用合成引文采集建立关系后，再对比启用与取消前后：`run`、`checkpoint`、`citation_run`、`citation_task`、`citation_schedule` 全行一致；两个全局间隔都保持 0，原网页仍提示定时关闭。 |

已用起点提交的实际程序建立一个 v31 双课题隔离库（2 条带理由的种子、2 条定时行、1 条引文路径、1 条收录关联）。本版 `python3 -m inbox.maintenance upgrade OLD NEW` 和 `python3 -m inbox.maintenance reconcile OLD NEW --upgrade` 均通过（31→32，`matches=true`、`schema_matches=true`）。旧种子、定时和关联逐表不变；新装的请求回执表为空。生产升级与启用未运行，不在本交付范围内。

文档中的最小 JSONL 已实际运行，所有调用成功，回读顺序为空、开启、关闭。另以 `inbox.maintenance.copy_database` 备份已有写入回执的合成库，在备份上重放后仍只有一条种子且回执不变；将独立备份文件改成仅可读后，同一非特权进程实际启动 MCP 被 SQLite 拒绝，未返回工具结果，文件哈希不变。

首次隔离用例夹具尝试为同一课题同时手动入队 PubMed 和引文，被既有互斥规则拒绝；修正为保留课题 2 的 PubMed 待采队列，仅显式为课题 1 建立合成引文关系。最终结果见 JSON 回执。

## 回归结果

| 检查 | 结果 |
|---|---|
| `test -f inbox/__main__.py` | 通过 |
| `python3 -m unittest discover -v` | 231 项，228 通过，3 项缺省跳过，无失败 |
| `python3 -m unittest discover -s research/m0/collection -v` | 9 项全部通过 |
| `git diff --check` 和 `git diff --cached --check` | 通过 |
| 单独复跑上述 3 项缺省跳过的历史回归 | 3 项全部通过：用 `183bb285`、`aa1bbba`、`0a822c5` 的导出树分别提供 `RR_TEST_ISSUE21_OLD_ROOT`、`RR_TEST_ISSUE21_CITATIONS_ROOT`、`RR_TEST_ISSUE21_TRIAGE_ROOT`，运行 `inbox.test_maintenance` 中对应的旧库升级和调度用例。 |
