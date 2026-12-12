# #109 三方向标准维护隔离执行回执

2026-12-12 UTC，在 Linux x86_64 的独立工作树执行。任务基线为 `e18ae467`，目标 `main` 在执行前为 `c4e9f2fb`，交付前复核至 `bd458c5f`，与基线相比仅 `ROADMAP.md` 有差异。使用 n8n 2.44.6、Node.js 24.22.1、Python 3.14.4、SQLite 3.46.1。n8n 自身、真实目录读取和合成回放分别使用临时 SQLite 库。 [事项 #109](https://github.com/bioinfo-truth/research-radar/issues/109)

## 入口和未运行状态

导入 [仓库内工作流](../workflows/standard.json) `RadarStandard087`，文件 SHA-256 为 `1d71c68e60d83e28d9d519430779046f97136bdfb6b33d7505223afc75c65978`。使用[维护说明](../MONITORING.md#一次维护复查三个方向)配置独立 n8n 目录和回环端口，在实例中启用 Execute Command 节点。n8n 运行时使用本机已安装的 2.44.6，核对了该版 `bin/n8n` 的 CLI 入口和 `dist/commands/execute.js` 的执行输出。许可证见该版本安装包的 `LICENSE.md`。 [n8n Server CLI](https://docs.n8n.io/deploy/host-n8n/configure-n8n/use-the-command-line) · [Execute Command](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.executecommand)

```bash
n8n import:workflow --input=inbox/workflows/standard.json
n8n start
# 停止隔离实例服务进程后，通过同一隔离实例的 Server CLI 手动执行
n8n execute --id=RadarStandard087 --rawOutput
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" status
```

- 导入后 `active=false`、`activeVersionId=null`，只有 Manual Trigger 和 Execute Command 两个节点。实例就绪后观察 3 秒，执行记录为 0，收件箱库尚未创建。
- 建立新隔离库后，三个详情均返回 HTTP 200、显示「未检查」，`status` 的三个 `latest_attempt` 均为 `null`。移除 `RR_MONITOR_ROOT` 再手动执行，n8n 执行 #1 报错退出 1，三个详情仍显示「未检查」，标准回执为 0。

## 真实发布方读取

n8n 执行 #2 为 `cli` 模式，批次 UTC 时间 `05:11:16.888726` 至 `05:11:19.699975`。三个来源均从已登记的发布方公开 URL 直接读取，适配器通过 HTTP 200、响应完整性和字段校验。`stdout` 汇总为 `succeeded`，成功 3、失败 0。三个详情的 HTTP 200 页面逐项核对了结果、起止时间和输入指纹，数据库最新尝试与各自的汇总回执一致。

| 来源与详情路径 | 回执 | 完成 UTC | 状态与观察值 | 原始响应 SHA-256 |
| --- | ---: | --- | --- | --- |
| `/standards/fecal-transplant/gb-t-41910-2022` | 1 | 05:11:17.309417 | `baseline`，现行 | `892d6f24853ad91261c6ec7dde525f973fef0876585abff400206e02a57a0988` |
| `/standards/probiotics/bs-iso-19344-2015` | 2 | 05:11:18.412305 | `baseline`，英国版 `Current` | `f5a12ecf95a114264d844899e2b56ba804108512eeafcd89b469526a9708dc0d` |
| `/standards/gut-testing/pd-cen-ts-17626-2021` | 3 | 05:11:19.699640 | `baseline`，英国版 `Current` | `c790e04deb3ddd58bc94b099c299df58fbb6bd29bd3047a4c179856c10fe9f88` |

三份详情均显示「直接读取」，待复核差异各为 0 条。BSI 核对范围为各自英国版的目录元数据。 [国标公开目录](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94) · [BS ISO 19344:2015 公开目录](https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry) · [PD CEN/TS 17626:2021 公开目录](https://knowledge.bsigroup.com/products/molecular-in-vitro-diagnostic-examinations-specifications-for-pre-examination-processes-for-human-specimen-isolated-microbiome-dna)

前序隔离试跑也记录了真实网络失败。05:10:17 UTC 益生菌记录为 `read_failed`（`URLError: SSLEOFError (errno=8)`），国标和之后的肠菌检测均成功。05:10:50 UTC 原库重跑三项均成功，分别为 `unchanged`、`baseline`、`unchanged`。更早的实取三项均写入成功回执，但验收脚本将 n8n 日志级别设为 `error`，导致取不到成功执行的 JSON 输出，脚本退出 1。随后在新隔离实例改回 `info` 完成汇总和详情对账。

## 合成输入与故障回放

在另一份收件箱库，通过临时 Python `sitecustomize` 将 `inbox.monitor.check_standard` 接到既有 `standards_review.check(..., replay_fetch=...)`。仅在三次回放的 n8n 执行进程添加此模块到 `PYTHONPATH`。工作流仍执行同一条 `standard-check --all` 命令。基线使用既有[国标](issue87-fixtures/directory.html)、[益生菌](issue97-fixtures/bsi-directory.html)和[肠菌检测](issue103-fixtures/bsi-gut-testing-directory.html)合成 HTML。后两次运行让益生菌读取抛出 `TimeoutError`，把肠菌检测夹具的状态从 `Current` 改为 `Withdrawn`。两次使用相同变更字节，SHA-256 为 `3455aaa6d19b708b8cbdaee2cc90708118a41c1c3e140cfa51696b9c5fd4883c`。

| n8n 执行 / 批次开始 UTC | 汇总 | 国标回执 | 益生菌回执 | 肠菌检测回执 |
| --- | --- | --- | --- | --- |
| #3 / 05:11:22.233989 | `succeeded` | 1 `baseline` | 2 `baseline` | 3 `baseline` |
| #4 / 05:11:24.247863 | `partial_failure`，2 成功、1 失败 | 4 `unchanged` | 5 `read_failed`，最近成功仍为 2 | 6 `changed`，待复核 #1 |
| #5 / 05:11:26.361799 | `partial_failure`，2 成功、1 失败 | 7 `unchanged` | 8 `read_failed`，最近成功仍为 2 | 9 `changed`，同一待复核 #1 |

每轮三个详情均返回 HTTP 200、显示「隔离回放（测试输入）」，并与该轮的回执开始、完成时间及存在时的输入指纹相符。两次超时后，「最近成功检查」均显示益生菌回执 2 的时间和指纹 `127013fc5bf76c9705634e1384dee6b85cbc61df8abe38bc9b7f8958377635f5`。肠菌检测待复核差异在详情和数据库均只有 1 条，首次回执为 6，重跑新增的是检查回执 9。每轮均通过 SQLite 完整性及外键检查。这里的超时和状态变更均为模拟，未测量真实网络超时等待长度。

## 项目检查

```bash
python3 -m unittest inbox.test_standard_review -v
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

专项 8 项通过。项目配置检查退出 0，主套件 240 项中 237 项通过、3 项因默认未指定历史归档而跳过，M0 采集 9 项全部通过，差异检查通过。另按固定版本导出三份历史归档后运行 `python3 -m unittest -v inbox.test_maintenance`，16 项全部通过，覆盖默认跳过的 3 项。 [历史归档与命令](issue21-upgrade-2026-12-10.md#审查修复复跑)

正式 n8n 导入与生产定时未执行。本次仅核对公开目录元数据和合成回放，未检查标准全文或正式目录修订。
