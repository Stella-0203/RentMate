# 模块开发说明书：M01 identity

> 上游依据：阶段二 §4.1、§9.4；阶段五 §3.1、§4.2；阶段四 §3.1；[API_CONTRACT_V1](../../../API_CONTRACT_V1.md) §2.1/§3.1；D-105；A2。

## 1. 定位与职责边界

- **负责**：用户注册、登录、登出、当前用户、会话校验、`CurrentUser` 依赖、资源归属校验（`Ownership`）、admin 角色守卫、登录/删除/重置类审计写入。
- **不负责**：业务数据本身；计划/房源/材料的存在性校验由各模块的 `Ownership.require_*` **调用**本模块完成，但"该资源是否属于该计划"由资源所在模块判断。
- 会话模型：**单会话令牌 + HttpOnly Cookie**（A2）；不使用 JWT、不实现 refresh。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-01 的用户身份基础（登录/登出） | F01 登录 |
| D-105 开放注册 | F02 注册 |
| 隐私说明入口（文案占位） | F03 抽屉 |

## 3. 数据对象与表

| 对象 | 表 | 说明 |
|---|---|---|
| User | `users` | `email` 唯一（大小写不敏感）、`password_hash`(Argon2)、`role`、`status`、`session_version` |
| UserSession | `user_sessions` | `refresh_token_hash` 在 A2 下即**会话令牌 SHA-256**；`expires_at`/`revoked_at`/`last_seen_at` |
| AuditLog | `audit_logs` | 仅 INSERT；`action`/`target_type`/`target_id`/`actor` |

**不做 DDL 变更**（A2 明确复用现有列）。

## 4. 本模块负责的 API

| ID | 端点 | 备注 |
|---|---|---|
| AUTH-01 | `POST /auth/register` | `{email,password,display_name}`；重复 422；`ALLOW_REGISTER=false` → 403 |
| AUTH-02 | `POST /auth/login` | 成功 Set-Cookie（session + csrf_token） |
| AUTH-03 | `POST /auth/logout` | 置 `revoked_at`；204 |
| AUTH-04 | `GET /auth/me` | 返回 `UserDTO`；供路由守卫 |
| ~~AUTH-05~~ | `POST /auth/refresh` | **不实现** |

## 5. 依赖与被依赖

- **依赖**：仅 `shared`（错误、时钟、ID）。
- **被依赖**：M02–M12 全部（`CurrentUser`、`Ownership`、`require_admin`）。
- **不反向依赖任何业务模块**。

## 6. 代码结构与分层（A1：简单模块）

```
modules/identity/
  api.py        # 4 个路由 + 依赖注入
  service.py    # 注册/登录/登出/会话校验；Argon2 哈希；session_version 递增
  repo.py       # users / user_sessions 查询（带 user_id 条件）
  schemas.py    # RegisterIn / LoginIn / UserDTO
```

## 7. 关键流程与状态

- **注册**：校验 → 唯一性 → Argon2 哈希 → 建用户 → 建会话 → Set-Cookie → 写 audit（`auth.register`）。
- **登录**：查用户 → 校验哈希 → 建会话（`expires_at` 按配置）→ Set-Cookie。
- **每次请求**：Cookie 令牌 → SHA-256 → 查 `user_sessions`（`revoked_at IS NULL` 且 `expires_at > now`）→ 校验 `session_version` 与 `users.session_version` 一致 → 注入 `CurrentUser` → 更新 `last_seen_at`（节流）。
- **登出**：置 `revoked_at`；清 Cookie。
- **改密/禁用**：递增 `users.session_version` → 该用户全部会话立即失效。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 账号重复 | 422 `VALIDATION_FAILED`（`details[].issue=duplicate`） |
| 弱密码/格式非法 | 422 |
| 登录失败 | 422（不区分"账号不存在/密码错"，避免枚举） |
| 注册关闭 | 403 `REGISTRATION_DISABLED` |
| 无会话/已撤销/已过期 | 401 `AUTH_REQUIRED`／`AUTH_EXPIRED` |
| CSRF 缺失 | 403 `CSRF_INVALID` |
| 非 admin 访问后台 | 404 `OVERREACH` |

## 9. 与其他模块协作

1. **对外提供**：`CurrentUser` 依赖、`Ownership.require_plan/require_property/...`、`require_admin`。
2. **要求**：所有仓储查询必须带 `user_id` 归属链条件；越权一律 404，不得返回 403 细节。
3. **审计**：其他模块的敏感操作（删除材料、演示重置）通过 `audit` 服务写入，不直接插表。

## 10. 验收标准

- 注册→登录→刷新页面会话保持；登出后旧 Cookie 立即 401。
- 重复邮箱 422；关闭开关后 403 且登录不受影响。
- 任意资源的跨用户访问返回 404（不得 403）。
- 库内无明文密码；日志无令牌与密码。
- 改密后旧会话全部失效。

## 11. 设计依据

阶段二 §9.4（认证/会话/越权）；阶段五 §3.1、§4.2；阶段四 §3.1.1–3.1.3；契约 §4.1；ERROR_CODE §2；D-105；A2。
