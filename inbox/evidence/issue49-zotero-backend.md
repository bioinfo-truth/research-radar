# #49 Zotero 后台构造验收

2026-12-11。在 Linux x86_64 任务 worktree 中，从基线
`19f419fd3cd02f45633f9bd252ca418293dd9a339a3f0f3dab14a4165e29b4a1`
运行 Python 3.14.4、SQLite 3.46.1、Poppler 26.01.0。收件箱与 Zotero API 替身均监听回环地址，输入为临时 SQLite 库、合成书目和合成 PDF。期刊名称及 ISSN 取自仓库的公开订阅记录。 [三刊记录](issue32-subscriptions.md)

| 场景 | 隔离验证结果 |
| --- | --- |
| 导航与期刊 | 首页 `/` 经 `/monitoring` 显示 Gastroenterology、Gut、Microbiome，并可到达 `/monitoring/zotero`。 |
| 共享书目与历史范围 | 双课题收录同一篇，课题修订后仍显示历史收录。两个课题各自可辨认，共享书目和 PDF 各有一个链接。书目链接路径在回环 Zotero API 替身中解析到原条目。课题 B 的另一篇仅显示条目及全文缺失。 |
| 显式打开 | `/fulltext/<work_id>` 返回 HTTP 200，响应 PDF 与合成原件字节一致。合成原件 1 页，SHA-256 为 `073fa5d75e6e8a2a9ece47128ce79307d0f2fd55d04fb1b41a572a7c5b80a044`。模拟源端移除文件后，列表仍显示已存记录，点击实际返回 404，刷新列表后入口消失。原收录页仍显示同步和免费获取表单。 |
| 决定与身份保护 | 构造未配置、未绑定、其他库、PMID 过期、文献身份冲突、Zotero 绑定冲突、仅有冲突收录决定、待筛、略过、无课题关联、带参数的受限链接。受限样例未生成对应打开链接，直接 PDF 请求返回 404，未发出 Zotero 请求。另一课题有无冲突收录时，仍可打开共享 PDF。 |
| 只读与公开字段 | 连续读取页面结果一致，SQLite 全库 SQL 快照、Zotero 调用记录保持一致，未运行初筛、免费获取或唤醒同步。后台未显示 POST 表单、令牌、附件键、敏感详情或带参数的受限链接。 |

`inbox/test_zotero.py` 中的两项 `test_monitoring_zotero_*` 专项回归均通过。
本阶段验收合成样例。两个授权真实副本由独立验证员在交付提交上实点。 [#46 验收来源](https://github.com/bioinfo-truth/research-radar/issues/46#issuecomment-7614574966)

## 完整回归

从仓库归档 `183bb285`、`aa1bbbad` 和 `0a822c5c`，按 #21 记录设置三个旧版测试目录后执行以下命令。 [固定归档与环境变量](issue21-upgrade-2026-12-10.md)

```sh
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

命令退出 0。默认发现套件通过 172 项，含本次新增的两项。M0 采集套件通过 9 项，两套合计失败 0 项、跳过 0 项。三个旧版升级用例随完整回归运行并通过。
