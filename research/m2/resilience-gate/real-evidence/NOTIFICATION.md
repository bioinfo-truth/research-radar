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
