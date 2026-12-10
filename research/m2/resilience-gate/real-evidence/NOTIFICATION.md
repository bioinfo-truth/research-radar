# 通知确认语义的文档核查

核查日期为 2026-12-08。以下是两个公开接口的文档边界，阶段状态为 **缺证**。本次只读取文档，实际发送、账户配置和沙盒验证均未执行。M2 模拟端允许将其独立台账中的一个逻辑副作用与响应对账，接入真实供应商时要分别记录请求被接受、邮件服务器接收及状态不明。

| 提供方 | 文档可以确认的语义 | 响应丢失时的处理依据 |
| --- | --- | --- |
| Resend `POST /emails` | `email.sent` 表示 API 请求成功，提供方将尝试交付。`email.delivered` 表示收件邮件服务器接受。两者可按邮件 ID 关联，真正的投递事件仍需取得。 [事件定义](https://resend.com/docs/webhooks/event-types) | 文档称同一请求可在 24 小时内携原 `Idempotency-Key` 重试并取得相同响应，不重复发送。重试前应保证请求内容和键保持一致。超过有文档保证的时段时，状态继续待核实。 [幂等键](https://resend.com/docs/dashboard/emails/idempotency-keys) |
| Amazon SES v2 `SendEmail` | HTTP `200` 中的 `MessageId` 表示 SES 已接受消息，SES 仍可能不发送。配置事件发布后，可将 `Delivery`、`Bounce`、`Reject` 等事件按 SES 消息 ID 关联。 [SendEmail](https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html) · [SNS 事件结构](https://docs.aws.amazon.com/ses/latest/dg/event-publishing-retrieving-sns-contents.html) | 所查 `SendEmail` 请求无声明的幂等键。可预置合成业务关联标签，独立尝试匹配事件以找回响应丢失的请求。关联能力、事件覆盖和延迟待沙盒验证。未取得可靠证据时保持待确认。 |

## 最小沙盒验收条件

1. 使用另行获准的隔离测试账户、测试发件身份和接收范围白名单。收件端只选供应商的测试目标，正文和关联 ID 均用合成数据。凭据及签名材料保留在授权环境。 [Resend 测试事件](https://resend.com/docs/dashboard/emails/send-test-emails) · [SES Mailbox Simulator](https://docs.aws.amazon.com/ses/latest/dg/send-an-email-from-console.html)
2. 三组最小对照分别验证明确拒绝、成功接受后保留响应、供应商已接受但客户端响应丢失。丢失响应由隔离测试转发器制造。转发器观察上游响应作为验收真值，发送代码只使用它实际收到的响应及经过验证的后续事件。
3. 支持幂等键时，记录首次请求摘要、稳定键、重试时距、提供方消息 ID 及独立事件个数，核对同键同内容取得相同 ID 和单一副作用。缺少幂等支持时，验证无确认期间不自动重发。过期、键冲突、事件重复或顺序变化分别留证。对回调验签，按回调事件 ID 去重，业务状态按消息 ID 关联。 [Resend 回调验签说明](https://resend.com/changelog/managing-webhooks-via-api)
4. 验收回执区分发送尝试、供应商接受、收件服务器接受、拒绝、待确认。供应商沙盒只能验证该测试路径的可观测行为。实际提供方条件和响应丢失端到端行为在本次仍未验证。

## 第一轮 Resend 待批准执行草案

2026-12-09 复核供应商公开文档。仓内发送器和接收器都属于合成夹具，`notification.py` 把识别到的本地接受回执映射为 `delivered`。真实供应商路径须分别持久化 API 接受与供应商的模拟投递事件。模拟接收器的 `503` 用自身结构化明示拒绝，Resend 的网络错误或通用 `5xx` 仍留待确认。 [本地发送器 84–127 行](../notification.py#L84-L127) · [本地通知回执](../evidence/first/notification-final.json) · [Resend 错误定义](https://resend.com/docs/api-reference/errors) · [事件含义](https://resend.com/docs/webhooks/event-types)

- 由 Han 单独明确批准并指定隔离测试账户或团队、有权限的操作者、发件身份和接收器。提议优先核准官方示例 `onboarding@resend.dev`。若该账户受试发身份限制，暂停，由 Han 另行选定已有验证的隔离测试域发件身份，生产账户、真实订阅人、DNS 变更均在本方案之外。允许的收件人只含供应商 `delivered@resend.dev` 或审批时固定的 `delivered+<合成标签>@resend.dev`，禁止 CC/BCC、实际邮箱和自动回复。正文、主题、关联标签用合成数据，跟踪功能关闭。 [Send Email 示例](https://resend.com/docs/api-reference/emails/send-email) · [测试地址、标签与配额](https://resend.com/docs/dashboard/emails/send-test-emails) · [试发限制](https://resend.com/docs/api-reference/errors)
- 只申请一次运行，**最多 5 次** `POST /emails`，每场景按表预留，失败请求也计数，不自动补发。最多有三个被接受的逻辑消息。建议从最后一次请求起最多观察 15 分钟。供应商账户管理使用操作员已获准的控制台，本方案其余程序化 API 调用上限为 0。控制台变更仅限创建和撤销一把临时发送凭据、创建和停用或删除一个临时 webhook。每轮本地对一个已验签的测试事件重放一次入账动作，以验证重复入账无副作用。 [Resend 管理密钥](https://resend.com/docs/dashboard/api-keys/introduction) · [Webhook 操作指南](https://resend.com/docs/webhooks/introduction)

| 场景 | 请求与真值 | 发送方状态与验收 |
| --- | --- | --- |
| A 明确拒绝 | 1 次。相同白名单身份和测试地址，使用 257 字符合成幂等键，预期明确返回 `400 invalid_idempotency_key`。 | 记录一个发送尝试及有因拒绝，接受 ID 为 0、关联模拟投递为 0。在有界观察期以控制台和接收日志对账。出现非预期响应即停止，按实际证据分类。 [已知错误](https://resend.com/docs/api-reference/errors) |
| B 正常接受 | 1 次。有效独立键，发送器完整收到成功响应与 Resend 邮件 ID。 | 一次尝试、一个提供方 ID。经验证事件分别核对一次逻辑接受与一次模拟投递。 |
| C 接受后响应丢失 | 1 次。使用另一有效键。隔离转发器只在确认上游成功和提供方 ID 后断开客户端响应，独立记录上游真值。 | 在处理回调事件前，发送器记录一次结果不明的尝试，状态为 `pending_confirmation` 且无响应中取得的 ID。待确认状态持久化后释放已验签事件，通过预先批准的合成标签关联邮件 ID，分别核对接受与模拟投递。无二次发送。 |
| D 同键重试 | 2 次。新有效键，首次同 C 丢响应，持久记录待确认后，于首发 60 秒内用同键与相同请求字节重试一次，再释放已验签事件。 | 两个尝试，转发器两次观察同一 Resend ID，重试后发送方回读同一 ID。去重后只产生一份逻辑接受及一份模拟投递。超时、冲突或键过期均保持待确认，暂停并回读已有证据。 [Resend 24 小时幂等语义](https://resend.com/docs/dashboard/emails/idempotency-keys) |

独立转发器存请求摘要、场景标签、初次发起、重试间距、HTTP 状态和 Resend ID，丢包场景的上游响应不传给发送器。签名验证器使用原始请求体与 `svix-id`、`svix-timestamp`、`svix-signature`。已验签事件先持久化，同一 `svix-id` 去重，再以 `data.email_id` 关联发送 API 返回的 ID，用 `(email_id, event type)` 核对每种业务副作用只一次。保留收到的每条消息与重复数，若出现不同事件 ID 的同类事件，独立核对控制台，禁止仅靠计数折叠消去额外发送。对乱序事件分别记接受和模拟投递，终态不回退。回执分别列出原始尝试数、不同接受 ID、各事件的原始条数和去重条数、模拟投递数、未匹配事件及逐场景判定。缺少确认或无法关联则保留待确认，观察到额外接受或额外业务副作用则失败。 [Webhook 验签](https://resend.com/docs/webhooks/verify-webhooks-requests) · [投递事件字段](https://resend.com/docs/webhooks/emails/delivered) · [事件重试规则](https://resend.com/docs/webhooks/retries-and-replays)

停止时保存脱敏前后账、清理人和 UTC 回执，核对撤销临时钥匙、停用或移除 webhook、关闭转发器和接收器，并清除本轮临时数据。提供方侧历史按获准留存期处理，回执标记仍留存的项目及原因。批准还须覆盖密钥和签名材料的授权访问、控制台变更、配额、观测期与证据保留。本轮只交文档，Han 尚未在本任务提供单独授权，发送、访问凭据、账户变更和 Resend 接口调用均未执行。

## 2026-12-10 真实发送尝试：配置阻塞

Han 已授权用测试地址真实发送并重试。执行前先做配置核查：**未发现任何 Resend 配置**，因此没有发送任何请求（`POST /emails` 为 0），Resend 仍为**缺证**。

已核查且为空的来源：进程环境变量、`/etc/environment`、`~/.zshenv`、`~/.config`、`~/.antumi/credentials.json`（只有 GitHub 与模型凭据）、仓内 `.env`、可用 Docker 环境。未发现 API 密钥、已验证发件身份、webhook 签名密钥或控制台凭据。

已备好的执行器具：[`notification_resend.py`](notification_resend.py)。固定幂等键、同一请求字节重试一次、只允许 `delivered[+tag]@resend.dev` 收件、回执不含密钥、用 `GET /emails/{id}` 的 `last_event` 区分受理与送达。离线自测通过：两次尝试（首次超时、同键重试）只得到一个提供方 ID，并读到 `delivered`。[配置核查](evidence/notification-live-2026-12-10/check.json) · [自测](evidence/notification-live-2026-12-10/self-test.json)

### 解除阻塞所需的最小操作

1. 在会话环境提供 `RESEND_API_KEY`（有发送权限的测试或正式密钥），例如写入 `~/.zshenv` 或 Antumi 凭据。
2. 确认发件身份：默认 `onboarding@resend.dev`。若该账户只允许发往账户本人邮箱，改提供一个已验证测试域的 `RESEND_FROM`。
3. 确认送达查询方式：同一密钥可读 `GET /emails/{id}` 的 `last_event` 即可；若只能靠 webhook，需提供签名密钥与可达端点。
4. 确认观察窗（默认 2 分钟轮询，可放宽到 15 分钟）。

以上就绪后执行一条命令即可产出受理与送达分离的回执：

```bash
python3 research/m2/resilience-gate/real-evidence/notification_resend.py \
  --run --out research/m2/resilience-gate/real-evidence/evidence/notification-live-2026-12-10/receipt.json
```
