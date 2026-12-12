# #120 课题页引文排期隔离验收

开发基线为远端默认分支 `930c1e9b44e80d775a61f72744228963e063a7089c859563f40bdafbe9b49867`，含 #119 与 #121。#121 只修改路线图。2026-12-12 在 Research Radar 隔离工作树复验，使用 Python 3.14.4、SQLite 3.46.1、回环 HTTP、合成 SQLite 库、模拟 systemd D-Bus 与 journal 返回、Chrome 155。另以 systemd 259 的项目调度元数据只读核对适配器，核对时计时器处于等待状态，下次计划为 12 月 13 日 08:00 HKT，尚无自然触发。生产入口及真实库的端到端复验留待部署阶段。 [事项 #120](https://github.com/bioinfo-truth/research-radar/issues/120) · [#119](https://github.com/bioinfo-truth/research-radar/pull/119) · [#121](https://github.com/bioinfo-truth/research-radar/pull/121)

## 状态来源

- 项目绑定由现有负责人入口接收 `--citation-timer TOPIC PMID TIMER SERVICE RUNNER_SHA256`。参数取自已审查的项目调度，摘要针对实际单篇入队脚本，并与脚本的课题、PMID 一起核对。适配器验证 systemd 加载的定时器与服务配对、单一 Python 入队脚本的摘要，以及服务的 `RADAR_DB` 与收件箱数据库路径一致。绑定或服务配置漂移时，页面提示无法核实。实际绑定值由各自的授权环境管理。
- 排期来自用户管理器的活动状态、日历时区与 `NextElapseUSecRealtime`。支持现有带显式时区的单一每日 `OnCalendar`，页面读取将来时点。systemd 的实际启动可受计时精度、运行中任务及系统休眠影响。定时器停止或只有旧时点时，页面分别显示停用或暂无可信下次时间。当前目标还须是所属课题当前版本的已标记种子。
- 基线使用同一课题、同一 PMID、两个引文来源的首次完整前向检查。两源的基线来自同一个单篇轮次时，页面显示跨源去重数与首次入题数，并链接已有明细。
- 最近自然运行回执以外部计时器的最近自然触发为起点，核对同次服务启动、journal 中同一调用的新增入队编号，以及 SQLite 中同课题、同 PMID 的单篇前向轮次和创建时间。手工补录及重用既有轮次的日志无法满足这些条件。日志缺失、时间关联不充分或轮次尚未可读时，页面分别显示触发与回执核实情况。计时器尚无触发时显示「暂无自然运行回执」。
- 内建模式使用当前进程的跟踪间隔、课题标记名单，以及同间隔下 SQLite 保存的未来到期时间（UTC）。已有入队和冻结名单规则继续由内建工作进程执行。离线页面保留基线，显示网络采集暂停。单课题读者入口沿用原有可见范围。

外部资料在 2026-12-12 按 systemd v259 核验。实现调用已安装的查询接口，未引入外部脚本或源码。 [计时器属性，dbus-timer.c 第 101–117 行](https://github.com/systemd/systemd/blob/v259/src/core/dbus-timer.c#L101-L117) · [列出已加载单元，dbus-manager.c 第 1308 行](https://github.com/systemd/systemd/blob/v259/src/core/dbus-manager.c#L1308) · [服务启动消息 ID，sd-messages.h 第 153 行](https://github.com/systemd/systemd/blob/v259/src/systemd/sd-messages.h#L153) · [日志调用标识，journalctl.xml 第 330–380 行](https://github.com/systemd/systemd/blob/v259/man/journalctl.xml#L330-L380) · [systemd 许可，相关文件为 LGPL-2.1-or-later](https://github.com/systemd/systemd/blob/v259/LICENSES/README.md)

## 页面证据与复跑

```bash
RR120_PAGE_EVIDENCE=.rr-inbox/issue120-evidence python3 -m unittest -v inbox.test_citation_schedule
test -f inbox/__main__.py && python3 -m unittest discover -v && python3 -m unittest discover -s research/m0/collection -v && git diff --check
```

首条命令生成下表所列完整 HTML 和配套样式，已替换合成负责人会话的临时表单令牌。浏览时打开各文件的 `#citation-panel`。日期按复跑日生成，合成排期固定香港时间 08:00。测试不接触系统计时器或真实文献端点。

| 页面文件 | 回读结果 |
| --- | --- |
| `active.html` | 首课题仅安排 PMID 39530534，每日 08:00（Asia/Hong_Kong）。基线轮次 #1 跨源去重 41 篇，36 篇首次入题。暂无自然运行回执，同时有未来计划。[截图](issue120-active.png) |
| `other-topic.html` | 第二课题也标记同一 PMID，仍无该外部排期。[截图](issue120-other-topic.png) |
| `natural.html` | 合成自然触发关联独立的轮次 #2，基线仍为 #1，下次计划单列。[截图](issue120-natural.png) |
| `disabled.html`、`unavailable.html`、`expired.html`、`ineligible.html` | 停用、不可读、已过期、取消标记均给出当前状态，页面省去下次时间。 |
| `builtin.html`、`offline.html`、`reader.html` | 内建按本课题名单和 UTC 到期时间显示。离线暂停，单课题读者入口保持原权限。 |

4 项专测已通过。刷新前后对比隔离 SQLite 全量转储，并核对工作进程未被唤醒。检查保留项包括跟踪名单、人工收录和略过、人工初筛、引文明细及单课题读者的 GET 和 POST 权限。审查覆盖项目绑定和库路径匹配、停用与过期状态、日志缺口、课题和种子隔离，以及页面读取路径的副作用。

项目指定检查链退出 0。主套件发现 252 项，249 项通过，3 项历史夹具按默认条件跳过。补入仓库归档 `183bb285`、`aa1bbbad`、`0a822c5c` 后单独复跑这 3 项，全部通过。M0 采集 9 项和工作区、暂存差异检查均通过。 [历史夹具复跑方式](issue21-upgrade-2026-12-10.md#审查修复复跑)
