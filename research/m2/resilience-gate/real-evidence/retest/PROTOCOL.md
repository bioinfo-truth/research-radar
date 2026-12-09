# C06-M2-RETEST-01 调度隔离复测冻结协议

2026-12-09 Han 确认本轮隔离范围、两档各两次及 5/20/60 秒参考门限。以 PR #10 的 `12e747eae534f4517f04e315089000bbac8c91d315e3f238e3a6913be73587b8` 为工作基线。以本目录首次进入 PR #10 的固定提交作为冻结版本，正式运行在 GitHub 回读该提交后开始，收据保存这一完整 SHA。后续变更执行器、输入或判定须单独注明冻结版本，已写入的试验及判定保留。 [草案及历史测量](../SCHEDULER-ACCEPTANCE-DRAFT.md) · [草稿 PR #10](https://github.com/bioinfo-truth/research-radar/pull/10)

## 执行范围与先验输入

- 专用 ARM64 Linux 隔离环境，Docker Server 29.1.3、Compose 2.40.3、本机默认 Unix socket。沿用 M0 的 4 CPU、5 GiB 分配量级。准入最低为 4 CPU 和 Docker 可见 4 GiB，记录实际资源及存储驱动。执行者确认这台主机或虚拟机已专用于该测试。预置 PostgreSQL 17.5、Temporal 1.29.7 的固定 OCI 摘要，和按 M0 Dockerfile、锁文件事先制备的应用镜像 ID。进程核对运行镜像、Python 3.12.11、Temporal SDK 1.15.0、PostgreSQL 版本及 Python 依赖锁。试验入口不安装、不拉取、不构建。 [基线镜像](../../protocol.json) · [M0 Dockerfile](../../../../m0/workflow-bench/Dockerfile) · [Python 依赖锁](../../../../m0/workflow-bench/requirements.lock)
- 每轮构造新 Compose 项目、空数据库、内部网络及临时应用镜像别名。所有在跑的服务都必须为本轮项目容器，零宿主端口，不启动通知服务。控制方只装载日历、启停隔离调度器并取证。数据库、Temporal、Worker 和驱动容器前后保持同一进程。只测试空闲调度进程的正常 SIGTERM 停启。 [基础 Compose](../../compose.yaml) · [墙钟调度入口](../wall.py) · [复测夹具挂载](compose.yaml)
- [固定夹具](fixture.json) 与 [独立逐窗真值](expected.json) 分别计算摘要。真值从 M1 前两窗的固定预期及草案每批日期和标识的算式生成，既不读取调度输出，也不从被测搜索、导出或游标推导。两档积压分别为 14 页／12 个新规范标识和 54 页／42 个。页长 2、耐久定时器 1 秒、回看一日。
- 数据库 UTC 读数作锚点 `T`。首窗固定 +15 秒，最迟 +29 秒确认停机。两窗档积压在 +30/+45 秒到期，+50 秒发出启动请求，新增窗 +130 秒。七窗档积压从 +30 至 +120 秒、间隔 15 秒，+125 秒发出启动请求，新增窗 +205 秒。启动最迟允许晚 1 秒。加载前将 UTC 日历及摘要写入证据。完整参数以 [协议参数](protocol.json) 为准。

## 固定入口

在获准专用环境签出 GitHub 已回读的冻结提交。设置 `rr_frozen_sha` 和预置应用镜像的完整本地 `rr_app_image` ID。证据目录放在工作树外。每次命令前确认签出及三类预置镜像。预检通过后，逐一运行两个档位各两次并保留各自的退出码，任一档阻塞不将其它档标为已运行。

```bash
rr_entry=research/m2/resilience-gate/real-evidence/retest
rr_receipts=$(mktemp -d /tmp/rr-m2-retest.XXXXXXXX)
PYTHONDONTWRITEBYTECODE=1 python3 "$rr_entry/run.py" preflight \
  --commit "$rr_frozen_sha" --image "$rr_app_image" --output "$rr_receipts/preflight"

for rr_case in two seven; do
  for rr_repeat in 1 2; do
    rr_trial="$rr_receipts/$rr_case-$rr_repeat"
    PYTHONDONTWRITEBYTECODE=1 python3 "$rr_entry/run.py" run --dedicated-environment \
      --commit "$rr_frozen_sha" --image "$rr_app_image" --case "$rr_case" --repeat "$rr_repeat" \
      --output "$rr_trial"
    PYTHONDONTWRITEBYTECODE=1 python3 "$rr_entry/audit.py" "$rr_trial" > "$rr_trial/verdict.json"
  done
done
```

## 计时与独立判定

- [控制器](run.py) 在起动命令进程前记录单调时间 `t0`，启动期间异步轮询。 [观察器](observer.py) 从 PostgreSQL 只读一致快照、Temporal Describe 与指定 Run History、原只读导出取证。只在建好环境后加载一次先验日历。启动后的持久认领与对应 `WorkflowExecutionStarted` 同时可见的首个样本末端为 `t1`。所有启动时积压窗的 Temporal 终态成功、DB 窗口完成、双源水位和代次吻合的首个样本末端为 `t2`。用 `t1−t0` 与 `t2−t0` 的观测上界分别判 5 秒与 20/60 秒，新增窗另按到期后 5/15 秒。报告精度以单调原始采样点为准。目标采样间隔 0.25 秒，相邻样本末端间隔上限 0.5 秒，UTC 对单调的映射偏移变化容差 0.1 秒。跨服务墙钟不相减。
- [对账器](audit.py) 仅使用已保存的原始观察、入参摘要及固定真值，在试验后离线独立判定。对照停机时尚无积压窗记录、认领、历史或发布。逐窗核对发现、一次持久认领、Temporal 实际启动和完成时间、顺序及全项目 Workflow ID/Run ID 清册，逐项比对两个来源的结果标识、页号、证据与摘要和代次。重复读回后续新增窗与正常重启，启动后至少再观察 1 秒，检查无新尝试或业务快照变化。观察到部分发布、漏窗、重复、提前派发或错误水位判正确性失败。耗时上界超出已冻结门限单列耗时失败。时钟跳变、采样缺口、依赖不符或缺少必要原始证据判对应项缺证。
- 保留 `run.json`（冻结提交、版本、命令、输入摘要）、`calendar.json`、`trace.jsonl`（命令、时间边界、只读原始样本及隔离状态）、三份 Temporal 历史和 `cleanup.json`，无论成败。退出只清理当轮项目容器、网络、卷和临时镜像别名，并回读残留。原始历史和本地故障日志先检查公开性，只有合成或获准字段入仓。预检阻塞时应保留原始阻塞和未触碰容器的清理回执。

历史两窗隔离证据仍定位于旧回执。本轮结论只适用于该停机类型、所选依赖可用性、合成负载及环境。生产目标另需实际调度日历、最高积压时长、峰值单窗／多主题负载、源限流、故障域与依赖恢复承诺。
