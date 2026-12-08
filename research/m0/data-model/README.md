# D 核心数据模型与恢复边界

状态为候选模型，已实测合成 SQL 约束及事务回滚。原型不包含 HTTP 授权策略、完整的身份冲突审理、原始对象存储及通知进程。实现评审需结合 [A 源码调研](../source-review/README.md)、[B 工作流对照](../workflow-bench/README.md) 和 [C 采集验证](../collection/README.md)。

```mermaid
erDiagram
    accTitle: 文献采集与主题归属
    accDescr: 共享文献持有规范标识和来源观测，主题运行按配置版本记录窗口、页面和证据。
    TOPIC ||--o{ TOPIC_MEMBER : authorizes
    TOPIC ||--o{ TOPIC_CONFIG_VERSION : publishes
    TOPIC_CONFIG_VERSION ||--o{ TOPIC_PAPER : decides
    TOPIC_CONFIG_VERSION ||--o{ SOURCE_CURSOR : scopes
    SOURCE_CURSOR ||--o{ COLLECTION_RUN : tracks
    COLLECTION_RUN ||--o{ COLLECTION_PAGE : checkpoints
    COLLECTION_PAGE ||--o{ EVIDENCE : supports
    PAPER ||--o{ TOPIC_PAPER : appears
    PAPER ||--o{ PAPER_IDENTIFIER : identifies
    PAPER ||--o{ PAPER_SOURCE : maps
    PAPER_SOURCE ||--o{ PAPER_OBSERVATION : observes
    PAPER_OBSERVATION ||--o{ EVIDENCE : grounds
```

| 实体 | 标识和约束 | 数据归属 |
| --- | --- | --- |
| Topic | `id`，活跃配置只可引用自己的版本 | 主题 |
| TopicMember | `(topic_id, actor_id)`，角色为 owner、editor、viewer | 主题 |
| TopicConfigVersion | `(topic_id, version)`，保存配置、规范编码摘要、创建者和时间，发布后不可改写 | 主题 |
| Paper | `id`，经核实的 `(scheme, value)` 全局唯一，`(source, native_id)` 全局唯一 | 共享公开元数据 |
| PaperObservation | `(source, native_id, body_digest)`，保留修订和观测时间 | 可共享的公开来源记录 |
| TopicPaper | `(topic_id, paper_id, config_version)`，允许主题和版本分别筛选 | 主题 |
| SourceCursor | `id`，`(topic_id, config_version, source, query_digest, lane)` 唯一 | 主题 |
| CollectionRun | `id`，`(cursor_id, window_start, window_end, expected_generation)` 唯一 | 主题 |
| CollectionPage | `(run_id, scan_epoch, ordinal)`，同页重复提交校验内容摘要 | 主题 |
| Evidence | `id`，运行、页面、来源和内容摘要组成自然唯一键，复合外键保护主题、配置版本和来源绑定 | 主题 |

## 事务、幂等和数据来路

- 规范化后的独立标识和源记录映射分别建唯一约束。以明确的跨源标识查找共享 Paper。多个来源可以归到同一个 Paper，同时保留各自的观测。遇到标识冲突或疑似匹配时写入待审记录，保留两条来源，待确认后通过带审计的合并迁移引用。标题相似程度用于复核排序。
- 开始运行时冻结版本、规范化查询摘要、日期字段、半开窗口 `[start, end)` 和当前水位代数。按来源正确映射日期字段，其时间轴分别推进；调度生成重叠回看窗和离线补窗。只有成功覆盖完整且连续的区间才推进长期水位，已覆盖回看允许核对修订。
- Worker 在短事务中锁定运行行，给页收据写入响应摘要、序号及上下文，并在同一事务写入该页的文献映射、观察及证据。需要保留的原始对象先以摘要为键存入获授权的状态库，只有对象完整且资产策略满足才提交其数据库引用。重复提交同内容返回成功的既有收据，摘要变动触发整窗重扫或人工排查。源分页令牌属于运行内提示，令牌失效时递增扫描世代、重放同窗，保留原页收据用于审计。
- 最后一页在同一数据库事务内检查代数与连续覆盖、前移水位并完成运行。调用者在失败时回滚整页，随后复用持久收据恢复。通过页面收据逐批持久化观察，客户端的已完成输出只绑定验证完整的运行。短事务及固定锁顺序降低并发冲突。
- 筛选、分析与通知的结果以 `topic/config_version/paper/规则或分析版本` 作为业务幂等上下文。通知使用提交后持久待投递记录，下游幂等键按订阅和交付内容生成。同一目标的重复执行由业务收据消除；下游不能按键确认时保留异常歧义并人工核对。

## 主题权限和审计

主题角色来源由服务端认证确定。Owner 管成员与发布，editor 可编辑已授权主题的检索和筛选，viewer 按角色读取。API 列表、明细、导出、订阅、Worker 和带签名对象访问均检查主题成员关系及操作权限。数据库可用面向非所有者服务角色的行级策略作为第二道边界。数据库角色、会话身份传播及策略要配合连接池和负例验收。

共享域公开经许可核对的文献事实或资产。主题域保留私有检索上下文、主题命中、运行和证据关系，按本主题权限访问。审计事件追加保存主体、动作、对象、时间、配置版本和运行关联，授权更改和合并决策可回查。原始资产同时保存来源、校验摘要、获取时间、允许用途及留存状态。源响应的复制遵循当次内容的授权条件，默认仅保留获准字段及摘要。

## 验证设计与实测

| 场景 | 预期 | M0 本目录实测 |
| --- | --- | --- |
| 重复运行及内容冲突 | 同页和最终提交幂等，发现同键异内容即报错 | 通过，SQL 单会话 |
| 两源共享一个稳定标识 | 保留两条来源、独立主题决定，拒绝标识冲突 | 通过，SQL 合成夹具 |
| 游标失败与恢复 | 回滚后水位未动，续点可用，成功后推进一次。拒绝过期代数和中间缺口 | 通过，SQL 子事务注入及顺序代数校验 |
| 配置切换 | 老运行继续读旧版本，新版本有独立检查点，旧配置拒绝改写 | 通过，SQL 单会话 |
| 越主题或越来源挂证据 | 复合外键拒绝错误关系 | 通过，SQL 合成夹具 |
| 多连接竞争 | 两个并发事务争同一游标，过期事务不提交 | 通过，原生 PostgreSQL，确认第二连接处于锁等待后观察到收据回滚 |
| 断开的数据库会话 | 重启回读能正确恢复 | 待进程故障对照 |
| 跨成员身份的读取和导出 | 非成员的查询、直链、文件及订阅访问均被拒绝 | 待实现服务授权后跑集成负例 |

在嵌入式 PostgreSQL 17.5（`@electric-sql/pglite@0.3.14`）和独立的原生 PostgreSQL 17.5 容器均执行了 `schema.sql` 和 `verify.sql`。原生容器使用官方 `postgres:17.5-alpine`，镜像清单摘要为 `sha256:6567bca8d7bc8c82c5922425a0baee57be8402df92bae5eacad5f01ae9544daa`，实际架构为 ARM64。`verify_concurrency.sh` 启动两个独立的写连接和一个观察连接。观测到第二写入者等待首个事务锁，随后以过期游标代数失败。数据库回读确认水位只推进一次且失败事务的页收据未提交。引擎宕机、连接断开与 API 授权仍需各自实验。

用空白、一次性 PostgreSQL 数据库复跑以下命令。

```bash
psql "$RR_M0_TEST_DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f research/m0/data-model/schema.sql \
  -f research/m0/data-model/verify.sql
bash research/m0/data-model/verify_concurrency.sh
```

官方参考 [PostgreSQL 行级安全](https://www.postgresql.org/docs/current/ddl-rowsecurity.html) 与 [PGlite](https://pglite.dev/docs/)。
