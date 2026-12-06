# RentMate 错误码字典 v1（ERROR_CODE_V1）

> 依据：阶段五 §4.1（12 个错误码）、阶段二 §9.4、阶段六 §3.2。
> 统一响应包络，**所有非 2xx 响应体结构一致**。幂等重放和任务终态失败都是 `200` 的正常正文，不使用本错误包络。

## 1. 错误响应结构

```json
{
  "code": "VALIDATION_FAILED",
  "message": "计划名称不能为空",
  "details": [
    { "field": "name", "issue": "required" }
  ],
  "request_id": "req_01J8Z9K2QX"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `code` | string | 是 | 见 §2；**前端按 code 分支，不解析 message** |
| `message` | string | 是 | 面向用户的中文提示，可直接展示 |
| `details` | array \| object \| null | 否 | 字段级错误或补充上下文 |
| `request_id` | string | 是 | 与服务端日志、`X-Request-Id` 一致，用于报障 |

### 1.1 成功响应

- 单资源：直接返回资源对象（无 `data` 包裹）。
- 列表：`{ "items": [...], "page": 1, "size": 20, "total": 37 }`。
- 无内容：`204 No Content`（DELETE / logout）。
- 异步受理的正文按接口区分，不要套用同一种形状：
  - 材料上传 `POST /properties/{pid}/materials`：`202`，正文 `{ "material": MaterialDTO, "job": JobDTO | null }`。
  - 核对受理 `POST /properties/{pid}/verifications`：首次 `202`，正文 `{ "verification_id", "job_id", "replayed": false }`；同一幂等键再提交为 `200`，`replayed` 为 `true`。
  - 手动重新提取、观察整理：`202`，正文 `{ "job_id", "replayed": false }`。
- 任务查询 `GET /jobs/{job_id}`：`200` 的 `JobDTO`。`status` 为 `failed` 或 `needs_manual` 时仍是这一结构，不是带 `JOB_FAILED` 的错误包络。

## 2. 错误码总表

| code | HTTP | 触发条件 | 前端处理建议 | 依据 |
|---|---:|---|---|---|
| `AUTH_REQUIRED` | 401 | 无会话 Cookie 或会话不存在 | 跳登录页，丢弃当前路由状态 | 阶段五 §4.1 |
| `AUTH_EXPIRED` | 401 | 会话过期或被撤销（`revoked_at`/`session_version` 不匹配） | 提示“登录已失效”，跳登录页 | 阶段五 §4.1、A2 |
| `REGISTRATION_DISABLED` | 403 | `ALLOW_REGISTER=false` 时调用注册 | 隐藏/禁用注册入口并提示 | D-105 |
| `CSRF_INVALID` | 403 | `X-CSRF-Token` 缺失或与 Cookie 不匹配，或 `Origin`/`Referer` 缺失、格式非法、不在白名单、两者不一致 | 刷新页面重新获取 CSRF；检查 `ALLOWED_ORIGINS` 与访问来源，重试一次 | 阶段二 §9.4 |
| `OVERREACH` | 404 | 资源存在但不属于当前用户（归属链校验失败） | **提示“不存在”**，不暴露越权事实（防枚举） | 阶段二 §9.4 |
| `NOT_FOUND` | 404 | 资源确实不存在（含已墓碑的材料原文） | 提示不存在并返回上一页 | 阶段五 §4.1 |
| `VALIDATION_FAILED` | 422 | 字段缺失、类型/长度/枚举非法、账号重复 | 按 `details[].field` 定位表单控件 | 阶段五 §4.1 |
| `VERSION_CONFLICT` | 409 | 信息项乐观锁 `version` 不匹配 | 提示“内容已被修改”，刷新后重试 | 阶段五 §4.1 |
| `STATE_ILLEGAL` | 409 | 状态机不允许的迁移（重复确认、终态后改处置、已解决直接改为已关闭但未解决） | 提示当前状态并刷新详情 | 阶段三 §5.4、阶段五 §4.1、TC-ISS-01 |
| `IDEMPOTENT_REPLAY` | 200 | 同 `Idempotency-Key` 重复提交。正文是该接口的正常成功结构，并带 `replayed: true`，不是本错误包络 | **静默**跳转到已有对象/任务，不报错 | 阶段六 §3.3 |
| `JOB_FAILED` | 200 | 任务查询仍返回 `JobDTO`。`status` 为 `failed` 或 `needs_manual` 时展示失败态，不把响应当成错误包络 | 展示失败态与“手动录入”入口，不弹全局错误 | 阶段五 §4.1、§5.5 |
| `PAYLOAD_TOO_LARGE` | 413 | 文件超过 `MAX_UPLOAD_MB`（默认 20） | 前置拦截 + 明确上限提示 | 阶段六 §6 |
| `UNSUPPORTED_FORMAT` | 415 | 扩展名/magic bytes 不在白名单 | 提示支持的类型列表 | 阶段六 §6 |
| `INTERNAL_ERROR` | 500 | 未捕获异常 | 展示“系统繁忙”＋`request_id`，引导报障 | 阶段五 §4.1 |
| `SERVICE_UNAVAILABLE` | 503 | 数据库锁等待/闲置事务/语句超时（`55P03`/`25P03`/`57014`） | 提示“稍后重试”；非幂等写不自动重试 | W5 数据库超时防护 |

## 3. 按模块的高频错误

| 模块 | 常见 code | 场景 |
|---|---|---|
| auth | `AUTH_REQUIRED`、`AUTH_EXPIRED`、`REGISTRATION_DISABLED`、`VALIDATION_FAILED` | 账号重复返回 422 |
| plans/requirements | `OVERREACH`、`VALIDATION_FAILED`、`STATE_ILLEGAL` | 已删除需求再修改或重复删除 → `STATE_ILLEGAL` |
| properties | `OVERREACH`、`VALIDATION_FAILED` | 非法四态值 → 422 |
| materials | `PAYLOAD_TOO_LARGE`、`UNSUPPORTED_FORMAT`、`NOT_FOUND`（原文已删）、`STATE_ILLEGAL`（重复删除） | 删除幂等：重复 DELETE 返回 204 或 `STATE_ILLEGAL`，见 Contract |
| items | `VERSION_CONFLICT`、`STATE_ILLEGAL`、`OVERREACH` | 重复确认、已排除项再确认 |
| differences | `STATE_ILLEGAL`、`VERSION_CONFLICT` | 已 resolved 的差异再次 resolve |
| recheck | `STATE_ILLEGAL` | 非 `recheck` 状态调用处置 |
| viewings | `OVERREACH`、`VALIDATION_FAILED` | 清单结构非法 |
| claims | `STATE_ILLEGAL`、`OVERREACH`、`VALIDATION_FAILED` | 终态条目改处置；看房条目执行 `link_issue` 返回 422 |
| verification | `INTERNAL_ERROR`、`STATE_ILLEGAL`、`OVERREACH`、`VALIDATION_FAILED` | 十项数量/code 集合异常 → 500（不是 422）；任务/核验项终态或 closed → 409；重核时 Job 非 failed/cancelled → 409；越权/不存在 → 404 `OVERREACH`；非法 action/body、材料未引用或类型不符 → 422 |
| comparison | `VALIDATION_FAILED`、`STATE_ILLEGAL` | 参与房源 <2、跨计划房源 |
| jobs | `NOT_FOUND` | job 不存在或不属于当前用户 |
| admin | `AUTH_REQUIRED`、`OVERREACH` | 非 admin 访问 → 404 |

## 4. 幂等与重试约定

| 场景 | 规则 |
|---|---|
| 手动触发类端点（`/extract`、`/organize`、`/generate`、`/summarize`、`/verifications`） | **必须**携带 `Idempotency-Key`；缺失 → `422` |
| 重复提交 | 返回 `200`，正文为该接口的正常成功结构并带 `replayed: true`，不使用错误包络，**不产生第二次副作用** |
| 自动触发类（上传材料、沟通新版本） | 服务端以 `enqueue_key` 保证唯一，客户端无需带头 |
| 网络超时 | 客户端可**用同一 Key 重试**；不得生成新 Key |
| 写请求 | 必须带 `X-CSRF-Token`；缺失 → `403 CSRF_INVALID` |

## 5. 日志与排查

- 响应头统一返回 `X-Request-Id`。
- 服务端 JSON 日志字段：`request_id`、`user_id`、`module`、`action`、`latency_ms`、`error_code`。
- LLM 相关只记 `agent_job_id`、token、耗时、错误码，**不记录原文**（阶段六 §3.2）。

## 6. 待确认

| 编号 | 事项 | 影响 |
|---|---|---|
| E-1 | 重复 `DELETE /materials/{id}` 的语义（204 幂等 vs 409） | 建议：已墓碑材料再删返回 **204**（幂等），已在 Contract 中按此定义 |
| E-2 | 是否新增 `429 TOO_MANY_REQUESTS` | Alpha 不做限流，暂不定义 |
