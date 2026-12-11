# 单课题已收录文献分析 · 隔离试用

甲课题的两份样例使用相同的 `input_id`。从任一分组的 `work_ids` 到同文件的 `references[].work_id`，可以逐篇核对书目、人工分类修订或自动分类、发现来源和已保存的 Zotero 绑定。两种分析分别有自己的交付标识。[文献类型结果](issue64-type.json) · [发现来源结果](issue64-source.json) · [交付回执](issue64-receipts.json)

## 从空目录试用

以下命令从仓库根目录执行，在临时目录中建立合成库。整个分析过程只使用 SQLite 中已有的证据。`--library` 只选择要核对的本地绑定记录，未提供时只导出书目和分类、发现证据。

```bash
trial_dir=$(mktemp -d)
trial_db="$trial_dir/fixture.sqlite3"
python3 -c 'from pathlib import Path; import sys; from inbox.test_analysis import seed_fixture; seed_fixture(Path(sys.argv[1]))' "$trial_db"

input_id=$(python3 -m inbox.analysis --db "$trial_db" --topic 1 freeze --library users/42)
python3 -m inbox.analysis --db "$trial_db" --topic 1 deliver "$input_id" type > "$trial_dir/type.json"
python3 -m inbox.analysis --db "$trial_db" --topic 1 deliver "$input_id" source > "$trial_dir/source.json"
```

输出含 `result` 和 `receipt`。书目、分类、发现或绑定变化后，可以再次固定输入；使用旧输入标识仍可复验原始交付。负责人命令使用与负责人服务相同的数据库进程锁，运行范围为独立试用库。当前收件箱数据库的 schema 版本号为 29，打开旧库副本时沿用收件箱迁移。

启动只读入口可在浏览器里从计数点回文献和发现回执。分别启动甲、乙入口可对比两题的共享论文和私有论文。示例中甲监听器只展示甲读者已核实的文献。可将启动参数改为 `--read-only-topic 2` 查看乙。

```bash
python3 -m inbox --offline --db "$trial_db" --port 8766 --read-only-topic 1
```

打开 [本机已收录文献分析](http://127.0.0.1:8766/analysis)。同页的两个分组使用一个 SQLite 读事务取得的输入。已配置 Zotero 的入口沿用原全文核验，离线试用无需文库账号。读者页面只呈现当前可见证据，负责人保存的历史交付由持有该隔离库的负责人导出。

## 逐篇对账

| 规范书目 | 课题决定 | 预期计数与引用 |
| --- | --- | --- |
| #1 共享随访 | 甲收录、乙略过 | 甲临床研究，人工修订 #1，标签为临床和随机对照试验。甲的 PubMed 轮次 1、2 合计一篇，OpenAlex 前向引文轮次 1 计一篇。沿用合成 Zotero 条目及 PDF 附件。乙的 Europe PMC 轮次不进入甲结果。 |
| #2 甲私有测量方法 | 甲收录 | 技术与工程、无标签。PubMed 和人工选入推荐各一篇，书目可核。 |
| #3 甲私有待筛 | 甲待筛 | 两种分析均排除。 |
| #4 乙私有综述 | 乙收录 | 乙仅此一篇。综述与证据综合、无标签，PubMed 轮次 3 计一篇。 |
| #5 甲历史书目 | 甲收录 | 负责人按原成员关系计一篇，分类待核、无标签、无已核来源。缺少可核实入题证据，甲只读入口沿用既有范围。 |

甲负责人分母为 3 篇。类型各一篇；标签「临床」「随机对照试验」各一篇，「无标签」两篇。来源 PubMed 2、OpenAlex 1、相关推荐 1、来源未知 1。多个来源或标签各自在组内按唯一文献计数，因此跨组相加可超过分母。甲读者分母为 2，乙负责人及读者均为 1。

## 恢复与复验

交付标识取自固定输入标识、分析方式和算法版本。每批完成后在同一事务中记录分组成员和下一篇位置。超时时，用同一课题、输入和方式重跑。最终回执与本地完成通知同时提交。通知按交付标识唯一，重放得到原回执。本轮通知仅落本地 SQLite，沿用无 Resend 的决定。

```bash
python3 -m unittest -v inbox.test_analysis
python3 -m inbox.test_analysis --samples "$trial_dir/samples"
diff inbox/evidence/issue64-type.json "$trial_dir/samples/issue64-type.json"
diff inbox/evidence/issue64-source.json "$trial_dir/samples/issue64-source.json"
diff inbox/evidence/issue64-receipts.json "$trial_dir/samples/issue64-receipts.json"
```

超时用例将批大小设为一篇，推进单调时钟使第一批事务提交后到期。中断时游标为 1，回执和通知均未发布。重新打开数据库，三个调用者同时续跑，再重复处理一次，最终三篇、一个交付、一条回执、一条本地通知。另一用例在两次分析间更改人工决定，验证旧输入保留原始引用、新输入反映当前决定。用例前后逐行比较两课题成员及决定、阅读事件、人工分类修订和 Zotero 绑定。

独立审查还用基线 main 生成了 v28 双课题合成库，将副本升级到 v29 后用维护工具核对原始记录，两种汇总使用同一输入。CLI 重放另以整个导出文件逐字节核对，误指向其他 SQLite 库的测试检查了拒绝操作前后的文件字节。

测试环境为 Linux、Python 3.14.4、SQLite 3.46.1、pdfinfo 26.01.0，使用临时数据库和回环 HTTP 服务。已验证读者在分析页看见的 PDF 链接返回合成 PDF，撤销收录后返回 404。检查命令如下，同版提交与实测数量记录在面向 main 的 PR。本轮仅验收隔离交付。外部模型、付费服务、生产数据写入和常驻服务切换均未运行。

```bash
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```
