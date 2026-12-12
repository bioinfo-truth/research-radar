# #103 肠菌检测 BSI 目录复查隔离验收

验收日期为 2026-12-12。远端 `main` 基线为 `7336a905328ebf809c457154e3b4eba32f67d6641e5bf2f341b50b4828197261`，包含 #98 和 #104。功能提交为 `1b8573a3bfe066ccf4e28021add7679ce23f735dd56c0be4a3b5affc5baa8162`。验证在 Linux x86_64 独立工作区进行，使用 Python 3.14.4、SQLite 3.46.1 和独立的实取与回放数据库。 [事项 #103](https://github.com/bioinfo-truth/research-radar/issues/103)

## 真实 BSI 目录读取

BSI Knowledge 公开页在 2026-12-12 的网页提取第 14–18 行列出英国版文号、英文题名和 `Current`。实取解析商品标题区的 `h1[data-testid="standard-designator"]`、题名 `h2` 和状态 `h3`，观察值与这三项一致。目录版权归 BSI，此处仅存证公开书目字段和响应指纹。 [PD CEN/TS 17626:2021 公开目录](https://knowledge.bsigroup.com/products/molecular-in-vitro-diagnostic-examinations-specifications-for-pre-examination-processes-for-human-specimen-isolated-microbiome-dna)

在新建隔离库交错调用两份 BSI 文件，三次直接读取均通过 HTTP 200、完整英国版文号和三个目录字段的校验，CLI 退出码均为 0。肠菌检测两次均观察到 `PD CEN/TS 17626:2021`、题名 “Molecular in vitro diagnostic examinations. Specifications for pre-examination processes for human specimen. Isolated microbiome DNA” 和状态 `Current`。

| 完成时间 UTC（2026-12-12） | 来源 ID | 回执 | 结果 | 待复核条数 |
| --- | --- | ---: | --- | ---: |
| 04:10:55.471742 | `pd-cen-ts-17626-2021` | 1 | `baseline` | 0 |
| 04:10:56.669489 | `bs-iso-19344-2015` | 2 | `baseline` | 0 |
| 04:10:57.914230 | `pd-cen-ts-17626-2021` | 3 | `unchanged` | 0 |

肠菌检测回执 1 和 3 的原始响应 SHA-256 均为 `c790e04deb3ddd58bc94b099c299df58fbb6bd29bd3047a4c179856c10fe9f88`。益生菌回执 2 使用其独立目录，响应 SHA-256 为 `f5a12ecf95a114264d844899e2b56ba804108512eeafcd89b469526a9708dc0d`。CLI `status` 与 MCP `monitor_status` 的结果一致。两个回环 HTTP 详情均返回 200，并显示各自的完成时间、输入指纹和「直接读取」。 [BS ISO 19344:2015 公开目录](https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry)

```bash
umask 077
mkdir -p .rr-inbox
trial_dir=$(mktemp -d "$PWD/.rr-inbox/issue103.XXXXXXXX")
db="$trial_dir/live.sqlite3"
python3 -m inbox.monitor_cli --db "$db" standard-check --source pd-cen-ts-17626-2021
python3 -m inbox.monitor_cli --db "$db" standard-check --source bs-iso-19344-2015
python3 -m inbox.monitor_cli --db "$db" standard-check --source pd-cen-ts-17626-2021
python3 -m inbox.monitor_cli --db "$db" status
python3 -m inbox --db "$db" --offline --interval-seconds 0 --tracking-interval-seconds 0 --port 8765
```

在回环收件箱选择「肠菌检测」，打开 PD CEN/TS 17626:2021 详情的「发布方目录复查」。正式详情保留技术规范类别、英国版现行依据和检验前适用范围。该次实取只反映当时的英国版公开目录状态。

## 隔离回放与回归

在独立回放库使用 [最小合成 HTML](issue103-fixtures/bsi-gut-testing-directory.html)，SHA-256 为 `2393eb0e7d74607cce477dc2001f2924aa4d5e4988b5a53b7536728e6ae970db`。下表中的撤销和超时均为模拟。国标回执 1 与益生菌回执 3 使用各自既有样本建立基线。

| 回放场景 | 回执与结果 | 最近成功 / 最近一致 | 对应来源的待复核差异 |
| --- | --- | --- | --- |
| 肠菌检测首次、重复相同输入 | 2 `baseline`，4 `unchanged` | 4 / 4 | 0 条 |
| 肠菌检测模拟 Current → Withdrawn 两次 | 5、6 `changed` | 6 / 4 | 同一条 #1，首次回执 5 |
| 肠菌检测模拟超时 | 7 `read_failed` | 6 / 4 | 保留 #1 |
| 肠菌检测收到益生菌文件 | 8 `missing_fields` | 6 / 4 | 保留 #1 |
| 益生菌收到肠菌检测文件 | 9 `missing_fields` | 3 / 3 | 0 条 |

专项测试通过 CLI 选择肠菌检测，核对 MCP 状态、读者侧栏、两课题独立入口和带标准筛选的返回路径。回放拒绝其他年份及仅有 CEN 文号的响应。模拟差异前后的正式详情一致，两个既有方向均无串档。首轮专项测试把不带课题参数的侧栏入口当成带课题筛选的入口，修正为分别验证「返回收件箱」和「返回原课题」后 12 项通过。

另从基线归档生成隔离库，包含 9 条国标回执、2 条益生菌回执及各自的待核。以功能版本打开时肠菌检测显示未检查，运行肠菌检测后产生独立回执 12。前后两份既有来源的状态及回执 JSON 逐字段一致。SQLite schema 维持 32，完整性检查和外键检查通过。

```bash
python3 -m unittest inbox.test_standard_review inbox.test_standards -v
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

配置检查退出 0。主套件共 238 项，235 项通过，3 项因默认命令未指定历史归档而跳过。按 #21 固定版本导出三份归档后单独运行 `python3 -m unittest -v inbox.test_maintenance`，16 项通过，覆盖这 3 项。M0 采集套件 9 项全部通过，差异检查通过。 [历史归档与复现命令](issue21-upgrade-2026-12-10.md#审查修复复跑)

本次为隔离开发和验证。详情查询回执，手动检查从 CLI 触发，MCP 用于读取状态。正文购买、生产定时与部署均未执行。提交范围为代码、合成样本及公开元数据验收记录。
