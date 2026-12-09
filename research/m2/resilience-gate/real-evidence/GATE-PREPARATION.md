# C06 正式门禁准备与授权单

核查日期 2026-12-09。范围为当前仓库已获准的公开资料、固定回执及 GitHub Issue #7 和 PR #10。PubMed 查询请求、数据下载、Resend API 请求和凭据读取均为 0。此单记录 Han 可单独决定的授权，调度隔离复测沿其已有授权独立推进。 [Issue #7](https://github.com/bioinfo-truth/research-radar/issues/7) · [草稿 PR #10](https://github.com/bioinfo-truth/research-radar/pull/10)

## PubMed 参考资产

**正式证据缺失。** M2 的公开回执由 NCBI ESearch 产生，仅有计数及抽样。M0 私有归档的公开记录只确认留存过另一主题、日期及同一实时索引的响应，项目内实际持有人、当前位置和本轮访问权均无可核实记录。NLM 是官方 PubMed FTP 发布方，该路径的索引覆盖和时点仍需证明。没有证据表明项目已经持有或获准访问一个合格冻结镜像。 [候选与适用性](PUBMED-REFERENCE-REVIEW.md) · [M0 留存口径](../../../m0/collection/README.md) · [NLM 分发公告](https://www.nlm.nih.gov/pubs/techbull/so26/so26_pubmed_2027_baseline.html)

**请 Han 决定一项。** 指定一位实际数据持有人及一份已存在的冻结镜像或导出，由持有人在其获准环境提供单次只读核查。查询为 `(bibliometric*[Title/Abstract] OR "citation analysis"[Title/Abstract])`，`[crdt]`，半开父窗 `[1990-01-01,2026-01-01)`。先给版本、更新截止序号、时间、语料类别、完整清单摘要、查询与字段转换规则。资格审查成立后，允许持有人给同一父窗的 PMID、CRDT 和最少来源标记，至多 30,000 行且不超过 8 MiB。若完整产物超界，暂停并报告完整规模。标题、摘要和关键词如需用于本地等价性核验，由持有人在隔离区执行，额外访问另批。公开回执仅保留批准的计数、摘要和判定，完整标识集与差集留在受控位置。该授权单允许新增外部枚举和 FTP 下载各 **0 次**。线上对账须等资格与同点可证后独立批准预算。 [查询口径及请求上限草案](PUBMED-REFERENCE-REVIEW.md#待授权范围与上限)

如无现成合格资产，请 Han 记录“无已知持有人或可用资产”。同一实时索引的双路径、Europe PMC 和既有合成分页真值分别只能作为交叉证据或机制回归。FTP 年度与增量文件路径可论证独立枚举，须先核对口径、同点和语料覆盖，再为下载范围、文件数量、字节、许可、留存单独申请。正式完整性未证期间不推进该窗水位或发布部分结果。 [正式对账判定](PUBMED-REFERENCE-REVIEW.md#双向对账及失败处置)

## Resend 单轮沙盒授权

**正式证据缺失。** 请 Han 指定一个现有的专用 Resend 测试账户或团队、获准操作者和一个已可用的测试发件身份。仅用官方 `onboarding@resend.dev`（若账户允许该配对）或已验证的隔离测试域身份。收件范围仅含 `delivered@resend.dev` 及本轮固定的合成标签变体。使用唯一合成正文、主题及关联标签，无抄送、真实订阅人、自动回复或跟踪。发件实际身份和操作员通过获准渠道给出。仓库无需凭据。现无已确认的账户和授权。 [测试地址、标签和配额](https://resend.com/docs/dashboard/emails/send-test-emails) · [四场景脚本方案](NOTIFICATION.md#第一轮-resend-待批准执行草案)

申请只跑一轮，最少且最多 **5 次** `POST /emails`。明确拒绝 A、正常接受 B、响应丢失后仅靠事件确认 C 各一次，待确认下同键重试 D 两次。C 和 D 分开取证，使 C 在零重发时证明回调对账，D 在首次待确认时检验同键重试。其它程序化供应商 API 调用上限为 0；允许获准操作者使用控制台创建／撤销一把临时仅发送凭据并创建／停用或删除一个临时 webhook。计划观测上限为末次请求后 15 分钟。若指标无法在预算内收齐，保留待确认并停止。 [幂等键](https://resend.com/docs/dashboard/emails/idempotency-keys) · [Webhook 验签](https://resend.com/docs/webhooks/verify-webhooks-requests)

通过需逐场景对账发送尝试、转发器真实上游响应、不同消息 ID、验签及去重事件、模拟投递数，显示 A 无接受或投递、B 与 C 各一次、D 两次尝试对应同一个接受 ID 和一份模拟投递。C/D 丢包阶段先持久化待确认再释放事件，D 在 60 秒内按同键及同内容重试。超额接受、额外业务副作用或提前确认判失败；未能关联或观察不足判缺证。公布脱敏汇总与逐项判定。清理凭据、临时 webhook、转发器、接收器和本地临时数据，提供回执并标记提供方按规则保留的历史。Han 应以单独明确授权确认账户、操作者、测试身份、白名单、调用及清理范围。 [完整对账、退出及清理规则](NOTIFICATION.md#第一轮-resend-待批准执行草案)
