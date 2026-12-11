# #87 标准发布方目录复查隔离验收

[事项 #87](https://github.com/bioinfo-truth/research-radar/issues/87)，功能起点 `e135715`（相对移交基线 `33ce127` 仅 #88 路线图登记）。执行日期 2026-12-12 香港时间（回执为 UTC 2026-12-11），Linux 任务 worktree、Python 3.14.4、SQLite 3.46.1、Chrome 155.0.8059.84、Node 22.22.3。无生产库、真实课题配置或生产定时启用。实取、模拟、浏览及升级各在独立临时/私有库内运行。

## 来源与固定输入

- [全国标准信息公共服务平台 GB/T 41910-2022](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94)，2026-12-12 香港时间核验目录页公开元数据，不涉及标准正文。网页文本提取第 5–38 行与 [事项既有来源摘录](https://github.com/bioinfo-truth/research-radar/issues/87#issuecomment-7627199907) 一致：编号 GB/T 41910-2022，名称为洗涤粪菌质量控制和粪菌样本分级，状态现行，发布/实施均 2022-10-12，发布单位为国家市场监督管理总局、国家标准化管理委员会。
- 历史留存完整文本的 SHA-256 `517e07982f9768c258debcf2cc22829d4efa3e6828917172358b881c177e63c9` 由事项提供，历史摘录不计本次实取。执行环境独立 curl GET 返回 HTTP 200、UTF-8 HTML，24,070 字节，SHA-256 `47b1010a1b9c1359f58f9dc8fc9494dbea2f77af858ab1c5bd366a5ec2d77ced`；原始 HTML 仅作本地读取核验，行 431、446、461–480、517–556 为相关字段。Python CLI 自行直接读取官方源（非 curl 文件回放），下列回执保留各自响应摘要。
- [固定回放输入](issue87-fixtures/directory.html) 是依据以上官方元数据与实际页面标签结构重建的最小 HTML，不是完整官方网页，也不是前述历史留存文本；SHA-256 `3612c45dad05ae20b995eb0c8d2f9f2e89461ec39fc504a7a94ad472f8980a86`。仅发布事实字段和独立构造的测试标记，不复制标准正文、网站代码或版权素材。其余输入由 `inbox/test_standard_review.py::fixtures` 确定性派生：装饰变化仅标签属性、内联包装与注释；状态与版本变化、缺字段、超时均为模拟，不是官方状态声明。
- [实测 JSON 回执](issue87-receipts.json) 分开保留 live、replay 和 upgrade 证据。正式目录及原核对日期（2026-12-11）不自动更新。

## 实取与回放结果

实取新隔离库直接执行三次 `python3 -m inbox.monitor_cli --db ... standard-check --source gb-t-41910-2022`，均退出 0：

| UTC 完成时间 | 结果 | 待复核差异数 |
| --- | --- | ---: |
| 2026-12-11 16:31:33.720325 | baseline | 0 |
| 2026-12-11 16:32:43.376331 | unchanged | 0 |
| 2026-12-11 16:34:58.886649 | unchanged | 0 |

执行环境直接读取未遇到读取错误或关键字段缺失。所有 CLI 读取均匹配正式记录，首两次与最终复验的响应 SHA-256 见 JSON（与独立 curl 返回的原始响应指纹不同，业务字段一致）。实取没有发现状态/版本变化，以下差异**仅是测试输入**。

| 回放 | 当轮状态 | 待复核记录 | 最近成功 / 最近与正式一致（回执 ID） |
| --- | --- | --- | --- |
| 未执行 | 未检查 | 无 | 无 |
| 固定输入 | baseline | 无 | 1 / 1 |
| 相同输入 | unchanged | 无 | 2 / 2 |
| 装饰变化 | unchanged | 无（原始哈希不同） | 3 / 3 |
| 模拟现行 → 废止 | changed | #1 | 4 / 3 |
| 重复同一状态变化 | changed | 仍 #1 | 5 / 3 |
| 模拟编号年份 2022 → 2025 | changed | #2 | 6 / 3 |
| 重复同一版本变化 | changed | 仍 #2 | 7 / 3 |
| 模拟 TimeoutError | read_failed | 保留 #1/#2 | 7 / 3 |
| 模拟缺发布单位 | missing_fields | 保留 #1/#2 | 7 / 3 |

最后两次失败保留同一个最近成功观察及指纹；旧正式目录不变。首次观察已经不同的情况不会建立虚假一致基线；并发旧检查在后续开始后被标为 superseded，最后成功仍为新检查，恢复一致时保留历史待核记录。回放与实取库禁止互换模式。

## 可点路径和权限

隔离 Chrome 实点（负责人和课题 2 读者、回放前未检查与回放后分别实点）均通过：
- 首页「粪菌移植相关」→ [已发布目录](http://127.0.0.1:8765/standards/fecal-transplant?status=published) → [GB/T 41910-2022 详情](http://127.0.0.1:8765/standards/fecal-transplant/gb-t-41910-2022?status=published)。
- [课题 2](http://127.0.0.1:8765/?topic=2) → [标准 4](http://127.0.0.1:8765/?filter=all&topic=2&type=standard) → [明确国标版本详情](http://127.0.0.1:8765/standards/fecal-transplant/gb-t-41910-2022?topic=2&scope=current&filter=all&arrival=all&type=standard) → 返回完全相同的原课题筛选。
- 回放后显示缺关键字段、本次时间、最近成功、测试输入标记、两条差异及官方依据。375 像素视口无横向溢出；原正式标准仍显示现行。HTTP 专项逐步验证全部回执状态、同差异去重及失败后保留成功依据。两课题读者无上下文时公开页一致，对方课题参数 404、读者 POST 403；浏览前后数据库 dump 一致，和检查前对账只有新标准复查表变化，`integrity_check=ok`、外键检查为空。
- 原三方向详情、发布状态筛选、原题名匹配、关联版本、历史草案样例单独目录及原 Zotero 全文权限经既有 `inbox.test_standards` 复验。没有新增正式文件或变更版本关系。

以上路径相对于隔离服务的地址，示例 [本地详情](http://127.0.0.1:8765/standards/fecal-transplant/gb-t-41910-2022) 和 [本地课题 2 标准筛选](http://127.0.0.1:8765/?filter=all&topic=2&type=standard) 可在下面的复现服务启动后打开（后者需要有合成课题书目的夹具库）。

## 复现

从仓库根目录运行：

```bash
umask 077
mkdir -p .rr-inbox/standard-check
export RR_MONITOR_DB="$PWD/.rr-inbox/standard-check/inbox.sqlite3"
# 首次使用新库，status 中标准 latest_attempt 为 null。
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" status
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" standard-check --source gb-t-41910-2022
python3 -m inbox.monitor_cli --db "$RR_MONITOR_DB" standard-check --source gb-t-41910-2022
python3 -m inbox --db "$RR_MONITOR_DB" --offline --tracking-interval-seconds 0 --port 8765
```

在另一个终端运行固定输入专项（独立临时 SQLite、合成课题、回环 Zotero 替身，对生产无网络请求）：

```bash
python3 -m unittest inbox.test_standard_review inbox.test_standards -v
python3 - <<'PY'
import json
from inbox.monitor import Monitor
from inbox.test_standard_review import replay_sequence, version_fixture
with version_fixture() as (store, ids, bases, library):
    monitor = Monitor(store)
    before = monitor.status()["standard_sources"][0]
    runs = replay_sequence(monitor)
    print(json.dumps({"before": before, "runs": runs,
                      "after": monitor.status()["standard_sources"][0]},
                     ensure_ascii=False, indent=2))
    print("隔离详情:", bases[2] + "/standards/fecal-transplant/gb-t-41910-2022")
    print("隔离课题筛选:", bases[2] + "/?filter=all&topic=2&type=standard")
    input("浏览结束后按回车退出隔离服务")
PY
```

真实 schema 30 升级：从 `git archive e135715 inbox research` 导出旧版本，在旧目录用旧 Store 创建合成课题库；当前代码执行 `python3 -m inbox.maintenance upgrade <旧库> <新库>`。首次仅导出 inbox，因未包含其 research 模块失败；补全同提交归档重跑通过，`matches=true`、`schema_matches=true`、`integrity=ok`、30→31，既有数据不变、新两表为空。原始结果在 JSON 的 upgrade 字段。

[标准手动工作流](../workflows/standard.json) 沿用现有 n8n 手动触发 / Execute Command 模式，执行同一已实测 CLI。已从工作流 JSON 提取 Execute Command 在独立库执行两次（baseline / unchanged，均退出 0，JSON 的 workflow_command_only 字段）；确认未激活、无定时节点。当前执行机未安装 n8n CLI，未在 n8n 进程内导入/运行；不声称 n8n 实测通过。生产定时启用及正式库升级不在本轮范围。

## 回归检查

Antumi 配置验收链已运行两次，均退出 0：

```bash
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

主套件均为 227 项（首轮 214.007 秒、复跑 228.497 秒），224 通过、3 项因未配置旧版归档路径按既有条件跳过；两轮采集套件均 9 项通过。按 [#21 固定历史归档变量](issue21-upgrade-2026-12-10.md#审查修复复跑) 导出 `183bb285`、`aa1bbbad`、`0a822c5c` 并补跑 `inbox.test_maintenance`，16 项全部通过（13.147 秒），包含主套件跳过的三项。最后的解析装饰容错及详情标注调整由标准专项 9 项复跑全部通过（2.169 秒），原始 curl 响应也用最终解析器复验一致。暂存差异检查通过。

原始本地日志、浏览试验脚本、完整目录响应及 SQLite 留在忽略目录 `.rr-inbox/issue87/`；提交仅包含实现、合成输入、公开元数据回执和说明，不提交数据库、完整官方网页、浏览器配置或环境日志。
