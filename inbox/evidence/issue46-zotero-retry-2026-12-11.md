# #46 Zotero 全文打开和重试验收

2026-12-11 在独立工作树运行。对照版为当时的常驻代码 `3c27ae9`，实现基于 `7ec9674`，两者仅有两行路线图差异。环境为 Linux x86_64、Python 3.14.4、SQLite 3.46.1、Poppler 26.01.0、Chrome 155.0.8059.84 和 Node.js 22.22.3。收件箱用临时 SQLite，Zotero API 和文件存储用只读回环替身，输入为合成 DOI、PMID、一条书目和一份 PDF。 [旧版隔离回执](https://github.com/bioinfo-truth/research-radar/issues/46#issuecomment-7614296351) · [429 和 503 补验回执](https://github.com/bioinfo-truth/research-radar/issues/46#issuecomment-7614436175)

## 同一收件箱入口

先选入合成文献并等待 Zotero 核验就绪，从「收录」的「打开 PDF」获取基准字节。使回环服务器在一次指定 GET 上断开连接、截断文件响应或返回 429/503。刷新收件箱，按提示从原链接重试。使用一次性故障，后续正常响应均来自同一份样例。

| 输入与操作 | HTTP 观察 | 绑定与正文 |
| --- | --- | --- |
| 常驻基线，Zotero 元数据连接断开一次 | 初次 200，故障 404，恢复后原链接仍 404 | `ready` 变为 `failed`，附件键清空。「补同步」后恢复原绑定，原链接返回 200 和初始字节。 |
| 常驻基线，上游 429 或 503 | 两组首次打开及重试均为 404 | 两组均写为 `failed` 并清空附件键。 |
| 修复后，API 或文件存储断开一次，或文件响应截断 | 首次 503，返回刷新提示。再次点击原链接返回 200 | 故障前、故障后和重试后均为 `ready`，书目 `ARTICL22` 和附件 `ATTACH22` 保留。200 的 PDF 与基准逐字节相同。 |
| 修复后，上游 429 或 503 | 限流返回 429，服务暂时不可用返回 503。需要等待时返回 `Retry-After`，过早重试显示剩余秒数 | 等待中上游请求数保持不变。等待结束后，同一链接重新读取书目、附件清单及原键的文件，返回 200 和初始字节。 |

合成 PDF 的 SHA-256 为 `073fa5d75e6e8a2a9ece47128ce79307d0f2fd55d04fb1b41a572a7c5b80a044`。只读重试过程中，书目、附件、已登记文件及求助计数均为 `1/1/1/0`，Zotero 请求均是 GET。

另用独立 Chrome 配置实点「打开 PDF」，从浏览器请求读取状态、响应体与哈希。断连、上游 429、上游 503 的首次响应分别为 503、429、503，再次点击原链接都返回 200 和上述 PDF 哈希。旧记录在浏览器中实点「补同步」返回 303，队列完成后原链接返回 200 和相同哈希。

## 兼容、拦截与并发

- 对 `failed` 且附件键为空的旧记录，从收录文献的课题点击「补同步」。仅在原书目可辨认、当前存在唯一明确且可读的正文时恢复。合成样例中的多个正文候选进入待核，移除歧义后恢复 `ARTICL22/ATTACH22`。附件键或独立历史记录一旦丢失，收件箱只能验证当前正文，无法证明历史上使用了同一附件。
- 重试时若唯一正文候选已换成新键，原链接返回 404 并进入待核，且无新附件文件请求。DOI/PMID 冲突同样返回 404 和待核，且无文件请求。缺文件或校验值不一致返回带具体原因的 404 并进入无法核验。API 拒绝访问返回 403 并暂停后续 Zotero 请求。这些响应均为文本。
- 并发取消收录时，已开始的成功或断连请求返回 404，保留并发更新后的暂停状态。双课题仍共用一个条目和同一绑定。回归用例覆盖两边的课题决定、人工阅读修订、共享分类、推荐人工选入及历史事件。
- `open_pdf()` 的现有直接调用在正文不可用时仍返回 `None`。HTTP 路由显式读取用于反馈的状态码和原因。 [调用约定审查回执](https://github.com/bioinfo-truth/research-radar/issues/46#issuecomment-7614382322)

## 复跑

```bash
python3 -m unittest -v \
  inbox.test_zotero.ZoteroTest.test_fulltext_connection_failure_keeps_same_inbox_entry_and_binding \
  inbox.test_zotero.ZoteroTest.test_fulltext_upstream_429_and_503_keep_binding_and_respect_backoff \
  inbox.test_zotero.ZoteroTest.test_legacy_fulltext_failure_is_recovered_by_inbox_sync \
  inbox.test_zotero.ZoteroTest.test_retry_checks_current_identity_file_and_permissions \
  inbox.test_zotero.ZoteroTest.test_trash_does_not_block_live_pdf_but_stale_link_requires_sync \
  inbox.test_zotero.ZoteroTest.test_open_checks_selection_again_after_concurrent_change \
  inbox.test_zotero.ZoteroTest.test_topic_decisions_and_retriage_share_the_same_read_only_binding \
  tests.test_monitor.MonitorTest.test_topic_priority_groups_keep_order_and_reader_decisions \
  tests.test_monitor.MonitorTest.test_topic_actions_protect_decisions_and_aliases

test -f inbox/__main__.py &&
  python3 -m unittest discover -v &&
  python3 -m unittest discover -s research/m0/collection -v &&
  git diff --check
```

基线用 `git archive 3c27ae9` 导出，只复制本轮合成测试夹具，运行上述故障路径作为对照。全套测试按 [#21 固定源码归档](issue21-upgrade-2026-12-10.md#审查修复复跑) 设置三个 `RR_TEST_ISSUE21_*` 路径，覆盖历史升级。

原始合成记录保存在工作树的 `.rr-inbox/issue-46/`。基线、修复后测试与浏览器点击各有日志，浏览器脚本和最初的定位器失败记录一并保留。

隔离验收范围为合成样例。常驻切换及上线验收由 Work 接续。 [事项 #46](https://github.com/bioinfo-truth/research-radar/issues/46)
