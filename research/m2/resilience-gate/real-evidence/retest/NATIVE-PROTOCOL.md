# C06-M2-RETEST-01 x86-64 原生复测协议

2026-12-09 采用经用户指定的 Linux x86-64 执行环境。本目录原 [ARM64 协议](PROTOCOL.md) 固定于 `f518e41e74f8e3ac460764e9d6b050e89f2c130f9945d3f7ab5548cb28d3ee9d`。原生模式以首次发布本协议的提交为独立冻结版本，所有计时试验从该提交的干净工作树启动。复用相同夹具、独立真值、日历、只读观察、对账和 5/20/60 秒门限，两档各两次。历史 ARM64 证据与本轮 x86-64 结果分别报告。

## 隔离与执行程序

- 在 Linux x86-64 上以非 root 用户运行，使用 Bubblewrap 创建独立的网络、PID、IPC、UTS 和用户命名空间。应用和依赖文件为只读，唯一宿主可写挂载为本轮空证据目录。启动前读回网络命名空间标识并要求只有回环接口。应用数据库和 Temporal 仅连接该回环地址，宿主不发布端口。运行环境从清空的环境变量集启动，无外部取数、通知及共享服务连接。
- 每轮创建新的 PostgreSQL 数据目录、应用数据库和 Temporal 双库，用官方 PostgreSQL schema 初始化 Temporal Server。数据、schema 与工作流历史均保存在本轮隔离范围。只给本轮调度进程发 SIGTERM，重新启动一个进程，核对 PostgreSQL、Temporal、worker 与只读观察进程的身份连续。回执记录未退出的进程、强制终止及状态目录残留，退出时销毁本轮命名空间。行级验收与定时定义沿用 [冻结参数](protocol.json) 和 [独立判定](audit.py)。
- 数据库原生 PostgreSQL 17.5，含源码树 `contrib/btree_gin`。Temporal Server 和 SQL tool 1.29.7，应用 CPython 3.12.11、Temporal SDK 1.15.0、psycopg 3.2.9。应用仅安装这条执行链需要的七个依赖，版本比对原 M0 锁。记录实际二进制 SHA-256，预检要求 Temporal schema 归档摘要。Docker、虚拟机镜像及外部生产数据不参与此轮。

## 依赖来源

| 依赖 | 固定版本、完整性与许可 |
| --- | --- |
| PostgreSQL | 官方 `postgresql-17.5.tar.bz2`，SHA-256 `fcb7ab38e23b264d1902cb25e6adafb4525a6ebcbd015434aeef9eda80f528d8`。仅执行经审阅的原生构建入口 `configure`、`make` 和 `make -C contrib/btree_gin install`，安装前缀在临时目录。PostgreSQL License。 [官方归档](https://www.postgresql.org/ftp/source/v17.5/) · [许可](https://www.postgresql.org/about/licence/) |
| Temporal | 官方 Linux AMD64 发布包 SHA-256 `e0177f9903facbf631466d7f86c3323bfec3fdf6dc704e749ca7e754d13fb622`。SQL schema 来自发布提交 `1f74f0c8e9935980d92a39069185671bbbba7c7e` 的 `schema/postgresql/v12`，源码归档 SHA-256 `17f01fef5b9d8e3704cf6e660e997d3597451d53da2c8da2bfdf762a97a566c0`。本轮只在专用新库执行该目录的版本化迁移。MIT。 [发布包](https://github.com/temporalio/temporal/releases/tag/v1.29.7) · [SQL schema](https://github.com/temporalio/temporal/tree/1f74f0c8e9935980d92a39069185671bbbba7c7e/schema/postgresql/v12) · [许可](https://github.com/temporalio/temporal/blob/1f74f0c8e9935980d92a39069185671bbbba7c7e/LICENSE) |
| Python 应用 | 用 uv 下载固定 CPython 3.12.11 并在临时前缀建虚拟环境。运行依赖为 `temporalio`、`psycopg`、`psycopg-binary`、`protobuf`、`nexus-rpc`、`types-protobuf` 和 `typing_extensions`。安装版本以锁为准，预检逐一读回。第三方归档与二进制不入仓。 [Python 许可](https://docs.python.org/release/3.12.11/license.html) · [M0 依赖锁](../../../../m0/workflow-bench/requirements.lock) |

## 复现入口

在宿主预置上述依赖到临时目录 `rr_runtime`。PostgreSQL 安装前缀为 `postgres/`，Temporal 发布包解到 `temporal/`，保留 `temporal-source.tar.gz` 并将固定 schema 解到 `temporal-schema/`，Python 环境为 `venv/`。所有路径均位于临时工作区。命令在已有权限创建命名空间的执行入口运行，可用 `bootstrap` 先验证依赖启动及清理，该模式不装载日历、不生成计时读数。正式预检及四轮依次执行。

```bash
rr_entry=research/m2/resilience-gate/real-evidence/retest
rr_root=$(mktemp -d /tmp/rr-native-receipts.XXXXXXXX)
mkdir "$rr_root/preflight"
bash "$rr_entry/native.sh" "$rr_runtime" "$rr_root/preflight" preflight --commit "$rr_frozen_sha"

for rr_case in two seven; do
  for rr_repeat in 1 2; do
    rr_trial="$rr_root/$rr_case-$rr_repeat"
    mkdir "$rr_trial"
    bash "$rr_entry/native.sh" "$rr_runtime" "$rr_trial" run \
      --commit "$rr_frozen_sha" --case "$rr_case" --repeat "$rr_repeat"
    PYTHONDONTWRITEBYTECODE=1 python3 "$rr_entry/audit.py" "$rr_trial" > "$rr_trial/verdict.json"
  done
done
```

原始样本、Temporal 历史、清理与状态回执采用原协议格式。本地进程诊断在各次运行的 `local-processes.log`，发布前检查是否含宿主细节。按原样保存原始样本及分类，正确性、计时和依赖缺证分别报告。
