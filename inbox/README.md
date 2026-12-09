# 单主题文献收件箱

适用于一位研究者在本机试用。Linux 或 macOS 上需要 Python 3.11+、SQLite 3.30+ 和访问 PubMed、Europe PMC、OpenAlex 的网络。

```bash
python3 -m inbox --demo
```

打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。在「主题设置」调整主题范围、纳排偏好、PubMed 检索式和回溯起止日，再保存。点击「按已保存窗口回溯」并刷新采集记录。点击标题查看来源，使用「收录」「略过」或「恢复待筛」管理文献。主题、种子和筛选状态保存在 `.rr-inbox/inbox.sqlite3`，可用 `--db` 另建试用库。现有主题始终保留，空库可用 `--demo` 或页面按钮载入公开示例。

首页的列表、筛选计数和发现路径均对应当前版本。保存新版本后，会提示该版本尚未回溯。打开「历史累计」可查看所有版本，路径标明检索版本、来源、种子和方向。同一文献在新版本再次命中时，继承已保存的筛选决定。

## 课题种子

在「课题种子」面板保存课题调研产出的关键文献。每篇种子记录题名、PMID 或 DOI、研究方向、入选理由、来源链接；标记为长期跟踪的种子另有跟踪理由。种子属于保存时的主题版本，保存新版本时随主题复制到新版本，旧版本的种子和运行记录保留。citation 采集固定使用入队时的主题版本、种子和窗口；之后改题不会改变进行中的任务。

种子至少需要一个稳定的文献标识（PMID 或 DOI）。题名、研究方向和入选理由为必填。重复的 PMID、DOI 在同一版本内会被拒绝。

## 一层引文发现

「采集一层引文」一次显式触发，对当前版本的每篇种子查询：

| 来源 | 后向参考文献 | 前向引用 | 分页与完整性 |
| --- | --- | --- | --- |
| Europe PMC | `/MED/{id}/references` | `/MED/{id}/citations` | `pageSize=200` 逐页取，核对 `hitCount` 与已采回数 |
| OpenAlex | 种子作品的 `referenced_works`，按 50 个 ID 批量取书目 | `filter=cites:{work}`，游标分页 | 核对 `referenced_works_count`、`meta.count` 与已采回数 |

引文发现只访问 Europe PMC 和 OpenAlex，不增加 PubMed 请求。每组（种子 × 来源 × 方向）独立记录状态：

- **完成**：所有页取回，采回数不少于来源报告数。
- **空结果**：来源报告 0 条。
- **覆盖不足**：来源报告数大于实际采回数，或书目补全失败但保留了来源列表。
- **截断**：单组超过 1,000 条上限，或来源自身的列表被截断；不报完整成功。
- **失败**：请求在最多 3 次尝试后仍失败，或来源拒绝访问。失败的组被跳过，其余组继续；认证或权限拒绝会停止该来源的后续组。

一轮只有所有组都为「完成」或「空结果」时才显示「完成」，否则显示「部分完成」并列出每组状态与错误。失败的组可在页面「继续失败组」，从已提交的页继续；覆盖不足或截断的组需用顶部「采集一层引文」重新采集，避免把不完整结果当完整。

引文候选进入现有收件箱，与 PubMed 命中共用列表和筛选：

- **归并**：按相同 PMID 或规范化 DOI 跨来源、跨种子、跨主题版本合并为一篇；保留每条来源、种子、方向和版本路径。没有 PMID/DOI 的记录凭稳定的来源标识（如 `europepmc:PPR:123`）入箱。
- **身份冲突**：同一组标识指向不同 PMID 或不同 DOI 时不猜测合并。相关文献标为「身份冲突待核」，保留各自路径和标识，页面显示冲突说明。
- **筛选决定**：归并、重跑和改题都不覆盖已保存的收录/略过决定；同一文献的重复发现路径在页面合并展示，数据库保留每轮路径。
- **日期分窗**：使用可核实的发表日期与主题窗口（含起止日）比较。早于起日标「历史补充」，窗内标「窗内新增」，晚于止日标「晚于窗口」。只有年份、月份或缺失日期时标「日期待核」，同时显示日期依据（如 `europepmc:pubYear=2022`）。
- **书目补全**：Europe PMC 参考文献接口只返回出版年份，默认不额外请求。若设置 `RR_EPMC_ENRICH=1`，会用 Europe PMC core 检索补全 DOI 和首次发表日期；补全失败保留来源列表并将该组标为「覆盖不足」。OpenAlex 的书目自带 DOI、PMID 和完整发表日期。

## 采集与恢复

- 配置变更生成新版本。PubMed 采集固定使用入队时的版本和窗口。主题设置的纳排偏好供人工校准，实际发送给 PubMed 的是检索式和日期过滤。
- 回溯按 PubMed 创建日期（CRDT）搜索，界面包含起止两日。列表显示 PubMed 提供的发表日期。每窗最多 500 条，超出后任务失败并保留已提交水位，可缩小范围后发起新任务。
- ESearch 取回完整 PMID 集合后将它锁定。ESummary 按每批 50 条取书目，与来源响应摘要和下一批偏移一同提交。服务重启继续上一次已提交批次之后的工作。失败记录可在页面继续。整窗完成时同一事务更新收件箱、发现路径和水位。
- 以 PMID 去重。重跑刷新书目并保留筛选决定，重复窗口的同一发现路径在页面合并展示。查询版本和窗口变化后仍可通过原有路径追溯。活跃任务完成后可发起新的同窗回溯。
- 定时更新用 `python3 -m inbox --demo --interval-seconds 86400` 启用。服务按设定频率检查活跃版本，首次回溯完成后，从该版本的已提交末端向前重叠 7 天（限于主题起日），覆盖至最近一个结束的 UTC 日。增量使用 CRDT 或修改日期（MDAT），捕获迟到创建记录并刷新部分已有书目。修改主题后，新版本须先完成一次回溯。服务保持运行时才会触发定时检查。
- 试用使用 Python 标准库和回环地址。复用 [M0 PMID 解析](../research/m0/collection/verify.py)及从 [M1 页级提交实现](../research/m1/single-topic-pilot/store.py)提取的批次校验。沿用 M1 的不可变配置、提交后续跑和完成时推进水位，持久化由本机 SQLite 提供。

PubMed 接口用的是官方 `esearch.fcgi` 和 V2 `esummary.fcgi` JSON。Europe PMC 使用官方 REST 的 `references`/`citations` 与 `search`，OpenAlex 使用官方 Works API 与游标分页。持久化字段限于书目、筛选状态、发现路径和摘要校验值。接口及数据使用规则于 2026-12-09 核验；设置 `RR_OPENALEX_MAILTO` 可将 OpenAlex 请求归入 polite pool。 [NCBI E-utilities 参数](https://www.ncbi.nlm.nih.gov/sites/books/NBK25499/) · [NCBI 数据使用政策](https://www.ncbi.nlm.nih.gov/home/about/policies/) · [Europe PMC REST](https://europepmc.org/RestfulWebService) · [OpenAlex API](https://docs.openalex.org/)

## 公开演示（PubMed）

2026-12-09 在隔离试用库运行 `python3 -m inbox --db <试用库路径> --interval-seconds 15`。环境为本地 Linux、Python 3.14.4、SQLite 3.46.1 和 Antumi 浏览器。通过页面载入「淡水入侵贻贝的环境 DNA 监测」并保存使用 [v1 检索式](demo.py)。

以 PMID [25686279](https://pubmed.ncbi.nlm.nih.gov/25686279/) 和 [27966602](https://pubmed.ncbi.nlm.nih.gov/27966602/) 用于调词。从 `"environmental DNA"[tiab] AND Dreissena[tiab]` 扩展 eDNA、dreissenid 和两个英文俗名。同窗对照从 12 条增至 14 条，新增候选为 PMID [35450130](https://pubmed.ncbi.nlm.nih.gov/35450130/) 和 [37247541](https://pubmed.ncbi.nlm.nih.gov/37247541/)。三篇留出论文在运行主题查询前单独列定，其内容未用于调词或引文种子。扩词前后均找回 **3/3**。

| 留出 PMID | PubMed 收录 | v1 命中 | 采回 | 演示筛选决定 |
| --- | --- | --- | --- | --- |
| [29036210](https://pubmed.ncbi.nlm.nih.gov/29036210/) | 是 | 是 | 是 | 待筛 |
| [30988898](https://pubmed.ncbi.nlm.nih.gov/30988898/) | 是 | 是 | 是 | 待筛 |
| [33304534](https://pubmed.ncbi.nlm.nih.gov/33304534/) | 是 | 是 | 是 | 收录 |

留出漏检清单为空，结论仅适用于上表 3 篇。PubMed 匹配仍需人工筛选。例如，新增候选 PMID 37247541 在演示中略过，演示判断与待筛状态均保持到重跑完成。引文独有收录数尚未测量。

| 任务 | 窗口（含起止日） | 完成时间 UTC | 命中 / 采回 | 新增 | 书目更新 |
| --- | --- | --- | --- | --- | --- |
| #1 首次回溯 | 2015-01-01 至 2025-12-31 | 2026-12-09 02:35:25 | 14 / 14 | 14 | 0 |
| #2 真实定时更新 | 2025-12-25 至 2026-12-08 | 2026-12-09 02:35:36 | 1 / 1 | 1 | 0 |
| #3 同窗回溯重跑 | 2015-01-01 至 2025-12-31 | 2026-12-09 02:35:48 | 14 / 14 | 0 | 0 |

每次采集均完成 1 次搜索和 1 批书目读取。定时更新新增候选为 [PMID 42681984](https://pubmed.ncbi.nlm.nih.gov/42681984/)，仍待筛。最新状态为 15 篇（待筛 13，收录 1，略过 1），增量水位保留在 2026-12-09 UTC（右端点不含）。真实观察覆盖 1 次定时运行，迟到收录与已有书目更新尚无真实例，合成试验覆盖水位重叠、已有书目更新和筛选保留。

## 隔离试用（一层引文）

试用主题和种子是公开、可复现的：[trial.py](trial.py) 保存「菌群移植与炎症性肠病（隔离试用）」，窗口 2026-01-01 至 2026-12-09，并使用 #13 归档的三篇试用种子。三篇种子标记为长期跟踪，理由随种子保存；最终里程碑种子与跟踪名单由 #13 补齐。该命令不请求 PubMed。

```bash
python3 -m inbox.trial --db .rr-inbox/trial.sqlite3          # 保存试用主题与种子
python3 -m inbox.trial --db .rr-inbox/trial.sqlite3 --collect # 首跑并打印逐组回执
python3 -m inbox --db .rr-inbox/trial.sqlite3                # 浏览器查看收件箱
```

同一命令再次执行即为重跑：已存在的主题和种子不重复写入，新一轮引文采集的路径追加到同一批文献。`--collect` 在已有活跃任务时从上次提交的页继续。

首跑与重跑记录在[试用证据](evidence/trial-2026-12-09.md)，逐组列出采回数、去重候选数和入箱新增数。三篇种子在 [Europe PMC](https://europepmc.org/) 和 [OpenAlex](https://openalex.org/) 的一层查询与 [#14 归档](https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7544251458)的来源覆盖对照见同一文件。

## 校验

```bash
python3 -m unittest inbox.test_inbox inbox.test_citations -v
python3 -m unittest discover -s research/m0/collection -v
python3 -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --check
```

收件箱测试覆盖旧 PMID 库迁移与筛选保留、种子随主题版本、相同 PMID/DOI 跨来源/种子/版本归并、仅来源标识入箱、身份冲突不合并、窗口边界与缺日期、部分失败、认证停止、截断、覆盖不足、书目补全降级、页级中断续跑和同批重放。测试使用临时 SQLite 库和合成书目，不访问网络。M1 的隔离 Compose 全套未复跑，本环境没有 Docker。

## 边界

本单只做首次自动发现。深度调研选种、快速初筛效果、自动推荐和定期前向引文跟踪留在 #13 或路线图后续。没有实现身份冲突的人工解决界面：冲突文献标为待核并保留全部标识与路径，等待人工核对。Europe PMC 参考文献接口不提供 DOI 和完整发表日期；默认运行中这类候选按年份保留为「日期待核」，与 OpenAlex 命中同一 PMID/DOI 时采用可核实的完整日期。来源返回的列表若自身截断或分页无法补齐，只报「覆盖不足/截断」，不补造结果。
