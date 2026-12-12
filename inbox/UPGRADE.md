# 升级文献收件箱

适用于 `183bb285` 的 PMID 库及后续集成库。升级到 SQLite schema 17 时，依据已有书目题名和已存出版类型重算全局自动一级类型和标签，包括 schema 16 已存的自动值。历史库缺少出版类型时使用题名证据，证据不足的条目列为分类待核，人工分类修订逐条保留。升级时保留已暂存的采集批次，这些批次缺少出版类型时沿用书目已存证据。已有单主题归入 A，保留主题版本、书目标识、筛选决定、初筛修订、运行、水位和 Zotero 绑定。schema 7 的引文任务及调度记录保留，两个主题可以各自保有一轮在途引文任务。主题 B 从总览单独配置。浏览入口为收件箱的 `/`。

Schema 28 按旧库保存的具体引文来源键和可核实的任务顺序恢复读者证据，保留负责人原始路径、课题关系、阅读决定、资源绑定和回执。发现历史归并使用待核关联，且原书目关系无法安全还原时，对两侧读者隐藏该归并书目及其资源，负责人可在历史列表查看「历史归并待核」和原始轮次。证据充分的共享关系仍可展示。v27 已保存的待核标识是迁移依据；暂存书目缺失不将它改判为可信。只有独立证据才能核实关联。保留此前可核实的路径不等于核实当前待核来源，后续采集可使用独立确认的 PMID 或其他确切标识建立新关系。已丢失的原始载荷及归并前的归属不能凭最终标识恢复。

同秒取得的 PubMed 结果沿用已记录的提交顺序，或保留有明确入题记录的轮次。仍有多个可能轮次时，读者可查看已证实的首次途径，受影响回执的新增数显示未知并给出已确认数。历史 PubMed 暂存 DOI 在发布后清理，升级无法单凭当前 DOI 恢复其过去的来源或登记时间。

Schema 25 为新入题和引文任务补记提交顺序，并标记手动引文首次入题。旧任务的来源状态、路径和已记入题途径随迁移保留。旧轮次的完成证据足以还原比较顺序时可复用，旧手动轮次缺少入题归属时显示未知。

Schema 30 新增持久课题身份与登记回执，保留 A/B 的 1/2 标识、版本、阅读决定、关联及调度。升级对账允许新增这两个保留身份；登记后重复升级须保留所有身份与回执，补齐各课题规则初筛。建议先用 [#68 合成试用](evidence/issue68-topic-registration.md) 复验。

Schema 31 新增独立的公开标准目录检查及待复核差异表；既有目录、课题、订阅与书目记录保持不变，升级时两表为空（未检查）。按 [#87 隔离复验](evidence/issue87.md) 检查正式目录和读者权限；后续备份和恢复保留检查及差异回执。

Schema 32 新增负责人 MCP 的种子写入请求回执表。首次从 v31 升级时回执表为空，不改写既有种子、跟踪理由、引文路径或调度；后续备份与对账保留已写回执。用升级后的授权副本及同版程序运行负责人和读者入口，按 [#91 隔离复验](evidence/issue91-seed-mcp.md) 核对。

## 在授权副本上演练

M7 的[合成恢复与告警演练](evidence/issue102-rehearsal.md)复用本手册的命令，可从空库演练部署、备份和隔离恢复，并生成带时间戳的回执。

在集成版本的仓库根目录用 Bash 整段执行。源库需有明确的读取授权，或由库的所有者提供合规的一致性备份。将下列路径换成获准的源库及已存在的本机私有目录。每次演练创建新的 `$RUN`，全部检查成功后才启动收件箱。数据库、命令输出和候选核验明细留在授权环境。

```bash
SOURCE=/path/to/authorized/inbox.sqlite3
PRIVATE_ROOT=/path/to/private/upgrade-work
RUN=$(mktemp -d "$PRIVATE_ROOT/inbox-upgrade.XXXXXXXX") &&
  python3 -m inbox.maintenance backup "$SOURCE" "$RUN/before.sqlite3" &&
  python3 -m inbox.maintenance status "$RUN/before.sqlite3" &&
  python3 -m inbox.maintenance upgrade "$RUN/before.sqlite3" "$RUN/upgraded.sqlite3" &&
  python3 -m inbox.maintenance reconcile --upgrade "$RUN/before.sqlite3" "$RUN/upgraded.sqlite3" &&
  python3 -m inbox.maintenance status "$RUN/upgraded.sqlite3" &&
  python3 -m inbox --db "$RUN/upgraded.sqlite3" --offline --tracking-interval-seconds 0 --port 18765
```

- `backup` 通过 SQLite 在线备份接口从只读连接取一致快照，包含已经提交到 WAL 的事务。使用源库的标准 WAL 锁与共享内存机制。若原目录权限或边界不允许 SQLite 协调辅助文件，请使用所有者提供的一致备份。直接复制主文件可能遗漏 WAL 中已提交的数据。 [SQLite Backup API](https://sqlite.org/backup.html) · [SQLite WAL](https://sqlite.org/wal.html#read_only_databases)
- `upgrade` 在私有临时库使用收件箱的正常迁移和 `title-concepts-1` 初筛规则。完整性、外键和逐行对账通过后，才将独立 SQLite 文件放到指定路径。备份、升级及恢复都要求新的目标文件名，拒绝将源库的 SQLite 辅助文件名用作目标，并检查目标旁有无 SQLite 辅助文件。
- `reconcile` 比较两端各表记录。旧库升级时按 PMID 对齐书目和发现路径，核对书目字段、人工决定及 PubMed 运行关联。检查主题版本、运行历史、窗口水位和已提交的批次及暂存记录。已集成库还对账引文、种子、调度、Zotero 绑定以及已保存的人工修订和推荐。单主题库生成的 A 关联按源书目、决定和首次发现标记核对。
- 普通 `reconcile` 要求 SQLite 的 `user_version`、应用 schema 定义和表记录一致。声明当前版本的库还必须具有当前版本的必需结构。执行升级对账时显式传入 `--upgrade`。目标须符合当前版本，业务记录按源库快照经过现有迁移应产生的值核对，包括迁移新增列的值。
- Schema 24 升级保留直接记录的首次命中快照，并重新核对旧回执推断的历史题名、摘要和触发途径。缺字段时将该字段记为未知，直到回执提供新值或同窗保存了实际评估输入。旧回执明确给出的空字符串遵循当时的合并规则，沿用有证据支持的前值。早期库的重评先于新画像下的成功窗口，成功窗口按水位确定先后，可区分同秒连续发布。秒级旧时间保留原精度，证据不足的归因保留未知。冲突订阅观察按历史载荷限制关联，升级保留书目身份状态、人工决定和原始窗口。 [#32 分项验收](evidence/issue32-subscriptions.md)
- 升级到 schema 17 后，在「全局唯一书目」和两主题历史列表核对分类统计。逐个打开一级类型计数，核对同一范围的明细数、已分类数和分类待核数。重开副本后核对人工类型和标签，以及两主题的筛选决定和全文绑定。已有 schema 12 至 16 用同一 `backup`、`upgrade`、`reconcile --upgrade` 入口，沿用库内已存出版类型。 [#30 共识解读冒号复验](evidence/issue30-classification.md#共识解读冒号复验)
- 升级后，当前课题的全部书目应有匹配当前题名和身份状态的当前规则结果。源库已有的建议按整行核对。源库缺少的建议须匹配规则回填的分类、相关度、类别、理由、依据和错误状态，只有新建议的入库时间可以不同。
- 两种对账都核对各书目、课题版本、题名和身份状态在未配置模型时会选中的已存模型结果。同秒写入时沿用页面的取值顺序。`model_selection_changes` 计入所选模型变更的组数，结构不符时为 `null`。判断内容由逐行对账核对。
- `schema_matches` 报告结构和版本是否符合，`schema_changes` 列出有差异的结构名称，`triage_coverage` 报告初筛键的覆盖情况。`derived_added` 计入允许补入的规则结果。同计数的内容变化会报告移除和新增。通过时 `matches` 为 `true`，退出码为 0。对账不符时退出码为 1。运行后的自然增量应留单独的验收记录。
- `status` 默认检查 A，附加 `--topic 2` 可检查 B，新增课题使用登记得到的 ID。回执列出全局书目数、所选主题的关联和决定数、版本、最近 PubMed 轮次及各版水位。`tracking` 报告种子标记能力 `seed_marking_supported`、当前版标记名单、定期调度能力 `schedule_supported`、已存调度和最近定期轮次的冻结种子。库结构无调度能力时 `runtime_enabled` 为 `false`。有调度能力时为 `null`，实际开关需核对获准的服务运行参数。
- 打开 `http://127.0.0.1:18765/`，核对课题版本、人工决定、运行记录及逐篇初筛档次、文献类别、理由和发现路径。可用浏览器在当前版本和「历史累计」查找 PMID。历史只显示库中保存的路径。缺记录时显示待核，首次观察时间不足时显示未知。本命令未配置模型，逐条标明题名规则版本或所用的已保存模型判断。用相同参数重开后再次比对状态。
- PubMed 定时检查从每次进程启动后的所设间隔开始。增量窗口始终以库中已提交的水位为准。未完成任务从已提交批次继续。定期引文的已存到期时间和冻结名单沿用原调度逻辑。

## 离线录入出版类型

日常 PubMed 采集使用同批 ESummary 中的 `pubtype`，随书目暂存并在发布时更新全局自动分类。字段缺失或为空时保留已存证据。人工分类修订优先。下列离线入口用于补录历史书目。

升级和对账通过后，从已获准的公开书目快照提取精确的 PMID 及出版类型列表，记录来源与核对日期，再存为本地 UTF-8 JSON。Europe PMC 的 `MED` 记录可用 `id` 和 `pubTypeList.pubType`。下例使用合成编号。升级和录入均离线运行。

```json
[
  {"pmid": "900000001", "publication_types": ["Journal Article", "Review"]}
]
```

```bash
python3 -m inbox.maintenance backup "$RUN/upgraded.sqlite3" "$RUN/classified.sqlite3" &&
  python3 -m inbox.maintenance apply-publication-types "$RUN/classified.sqlite3" "$RUN/publication-types.json" &&
  python3 -m inbox --db "$RUN/classified.sqlite3" --offline --tracking-interval-seconds 0 --port 18765
```

每个 PMID 必须唯一且已存在。批次中有无法匹配的 PMID 时整体回滚。录入以列表替换该 PMID 的书目证据并立即重算自动分类。相同列表复跑时 `updated` 为 0。空列表清除该 PMID 的已存证据。单独的 `Journal Article` 无法支持机制研究，机制词也需有明确的原始研究信号。兼容的 DOI 与 PMID 记录归并时，出版类型随 PMID 保留，身份待核的记录仍按待核处理。人工类型和标签继续优先。保存录入前备份及命令回执，使用分类下钻核对录入后的变化。

## 在隔离环境验证旧版恢复

从升级前备份恢复一份新文件，保留备份供重复验证。

```bash
python3 -m inbox.maintenance restore "$RUN/before.sqlite3" "$RUN/restored.sqlite3"
python3 -m inbox.maintenance reconcile "$RUN/before.sqlite3" "$RUN/restored.sqlite3"
```

由原版本读取 `restored.sqlite3` 并复核原课题、人工决定和运行历史。验证环境应禁止访问外部网络。若备份存在排队或进行中的采集，先用 `status` 和 `reconcile` 验证数据。旧版启动后会处理已入队任务，即使周期参数为 0。

## 原入口切换和回退

这一节供服务所有者在另行授权的维护窗口执行。先在管控范围内确认原入口、实际数据库路径和文件属主权限、现用启动参数及已保存调度。上线验收需覆盖同一入口和下一次自然到期运行。

1. 保留原版本和启动参数。在停止写入、旧进程退出后做最终一致性备份。对最终备份重新执行 `upgrade` 和 `reconcile --upgrade`，两项均通过后继续。演练之后已提交的自然增量应包含在最终备份内。
2. 由维护者确认原库已关闭，并检查与原数据库文件同名的 SQLite WAL、共享内存和日志文件。若仍存在，先通过原库的正常 SQLite 恢复流程处理，再复核最终快照。把原库保存在私有回退位置。在同一文件系统把已验收的升级文件换到原路径，保持原服务账号能访问且权限等同原库。
3. 使用集成版本和原数据库路径、端口及 PubMed 检查间隔启动。跟踪周期和名单使用另行确认的值。原服务只运行主题增量时，可显式传入 `--tracking-interval-seconds 0`。从原访问入口复核课题、候选及决定，记录首次自然到期的新增、更新及来源。
4. 需要回退时，先停止集成版本的写入并独立备份升级后的库，保留故障和切换后新写入的证据。用 `restore` 从最终旧备份生成文件并对账，在库已关闭且 sidecar 处理完毕后放回原路径，以旧版本和原参数启动。回退的可见数据对应最终旧快照的时间点。切换后的新增书目和人工决定需另行核对并按授权处理。
