# 离线评测与私有入口验收

[来源 #139](https://github.com/bioinfo-truth/research-radar/issues/139) · MTEST-34

2026-12-14 UTC，本地 Linux。合并基线 `f1de041fe2f92b51e608085cbc7ab082cdfe9155236720febcbbfb1a64840fb6` 含 #132、#134、#136。以下新增入口仅做离线复核，未接入远端。远端使用前须独立复审、PL 验收、合入 main 并记录实际运行的完整提交。

## 启动和试用

在独立低权限、无凭据、禁止出网的临时环境使用完整源码。仅需 Python 3.11+、SQLite 3.30+ 与仓库模块，保留 tests 目录。不要挂载现有库、配置、个人目录或服务。仓库根目录运行：

```sh
trial_home=$(mktemp -d)
env -i HOME="$trial_home" TMPDIR="$trial_home" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  python3 -B -m inbox.evidence.issue139_trial
```

仅在隔离控制台查看自动分配的本机入口。可用 `--port` 指定已分配的独占端口。无数据库路径选项。每次启动用当天 UTC 日期和 `inbox.test_today.fixture` 创建临时 SQLite 库，不启动后台任务、采集、模型、同步或推送。跨 UTC 日后选创建日或重置。

1. 确认「离线评测」标记。今日发现中 A、B 各两篇，合计去重三篇，各有一篇独有待筛。共享篇在 A 收录、B 略过。
2. 在 A 点引文来源，核对共享篇的检索、引文和期刊回执，进入收件箱。略过并刷新，核对 A 改判、B 不变。撤销后刷新，再返回今日发现，核对日期、分组和选中项。窄屏进入详情后可返回列表。分别试用明亮与深色。
3. 仅开放发现、阅读、搜索、筛选与撤销。原页面保留的管理链接和其他写入会被拒绝。不要跟随外部文献链接。

## 停用、重置与回退

先撤下本次试用映射，关闭试用标签，在独占控制台按 Ctrl+C，等待请求结束及临时库清理。用 `rmdir "$trial_home"` 检查目录为空。异常退出时按隔离环境流程销毁本次临时卷。重置时重新启动并用新浏览器上下文复核初始计数及决定。回退时保持入口关闭，仅在有上一版已验收的隔离实例且重新通过访问检查时恢复其映射。严禁切换至正式实例。

## 远端放行条件（未验证）

- 核实授权、现有实例和私密交付渠道。仅复用已有私网身份网关，限定指定评测者，所有路径和资源均需认证。回环本身没有身份认证，隔离网络空间内仅允许该网关接触监听器。不可转发普通负责人端口。
- 网关须限定外部 Host，针对写入先严格核对唯一的外部同源 Origin，拒绝缺失、null、重复或跨源请求，再向后端固定回环 Host 和对应的 HTTP Origin。不得无条件替换 Origin。保留请求防护和 CSRF 校验。任一条件无法满足则保持关闭。
- 独立远端客户端核验获准访问、未授权拒绝、无直连旁路、静态资源和上述操作。停用和重置后核对正式实例未受影响。仅通过已批准私密渠道交付链接和试用步骤。公开记录只含 UTC 时间、版本、环境类别、判定和交付状态。

## 本地复核

沿用 [UI-3 的空 HOME、历史导出和 offline_test](issue135/README.md#离线复跑)，浏览器脚本 125、133、135 均复制到临时目录执行，避免改写截图。CPython 3.13.15、SQLite 3.53.1、Playwright 1.66.0、greenlet 3.5.6、Chromium 151.0.7922.34。使用本机缓存，未联网安装。

```sh
offline_test -m unittest inbox.test_issue139
offline_test -m inbox.evidence.issue139_browser
offline_test -m unittest discover -v
offline_test -m unittest discover -s research/m0/collection -v
offline_test -m compileall -q inbox research/m0/collection research/m1/single-topic-pilot
git diff --check
git diff --cached --check
```

首次 Chromium 表单提交返回 403。试用处理器单独使用 same-origin 引用策略，保留 Origin 严格检查。重跑 1360、375 × 900 两种主题共四组通过，读取 SQLite 核对刷新后双课题决定和撤销。两个入口测试通过，覆盖临时库销毁重建、标记、管理路径拒绝、Host、来源和 CSRF。UI-1、UI-2、UI-3 各输出 PASS。未测试真实集成或正式实例。

### 独立复审返工 · 2026-12-14 UTC

在 `e8bd782d310e445782c993dce8a8e9dfd48e939e619a273d97d780d3e34976f9` 上，独立复审连续运行 6 次，4 次在选择文献后立即读取证据数时失败。本地修复前另跑 6 次均通过。引文组在选择前已可预览同一篇的六条记录，因此先等选择后的目标 URL，再用 Playwright 等待恰好六条证据，随后保存日期、分组和文献编号。进入引文组、打开阅读页和返回时也等待对应目标 URL。

在上述离线环境连续执行以下命令，10 轮全部完成。1360 和 375 宽度、明亮和深色各通过 10 次，共 40/40。每组均核对证据、阅读页定位、筛选与撤销后的刷新、主题偏好、双课题决定及返回原位置。未改变应用或远端状态。

```sh
for run in $(seq 1 10); do
  offline_test -m inbox.evidence.issue139_browser || exit 1
done
```
