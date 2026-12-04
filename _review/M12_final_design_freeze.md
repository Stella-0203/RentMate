# M12 后台管理模块：最终设计冻结

**文档版本：** 1.1（最终冻结稿）  
**日期：** 2026-12-04  
**仓库：** `D:\PythonProject\RentMate`  
**状态：** 设计冻结生效；D-111 已由产品负责人确认并已同步至总纲 §9.1、Alpha 决策记录 §8.6、需求 §4.11 注记、页面清单与阶段五；最终编号 **D-111**。本轮同步修改设计文档、D-111 相关正式文档、契约/OpenAPI/Mock、测试与 M12 实现。  
**性质：** 只做设计与文档整理，不实施业务代码；未修改代码、测试、数据库或 Git。本轮唯一修改文件为本设计文档。  
**上游依据：** `_review/M12_scope_convergence_review.md`；总纲 V1.2、产品 V1.2、需求 V1.2、阶段一至六、D-103/D-110、页面清单、现有契约/OpenAPI/Mock、M11 现有实现。  
**权威优先级：** 总纲 V1.2 ＞ 产品 V1.2 ＞ 需求 V1.2 及 §9.1 ＞ 阶段一收敛/验收 ＞ 阶段二至六 ＞ 模块说明书/契约/OpenAPI/Mock/开发计划。

> 本文件给出**一套已确认、可直接执行的最终设计**。D-111 正式文本见 §9，最终编号 D-111，已同步至正式文档。A01/A05 按本文件实现；对外引用以本文件与正式决策记录为准，不得宣称 F-21/D-110/T-103b 原文已完成。

### 修订记录

| 版本 | 日期 | 修订内容 |
|---|---|---|
| 1.0 | 2026-12-04 | 初版设计冻结稿 |
| 1.1 | 2026-12-04 | 按产品负责人确认：D-111 正式采用并定编号；A05 不返回用户标识、不引入 `user_ref`；`error_summary` 后端白名单映射；`target_type/target_id` 仅排障不跳转；补齐分页稳定排序与非法参数处理；接受真实空数据；移除全部待确认项 |

---

## 0. 冻结结论

| 项 | 最终决定 |
|---|---|
| M12 定位 | **只读运维后台 + 无副作用演示交互** |
| A01 管理概览 | **真实实现**：全系统聚合计数，只读，无正文 |
| A05 Agent 任务监控 | **真实实现**：跨用户只读任务摘要，安全字段白名单 |
| A03 数据维护 | **仅前端页面与交互**，不实现真实重置 |
| A04 重置确认 | **仅前端二次确认弹窗**；确认后明确“未执行、未修改任何数据” |
| A02 用户管理 | 本阶段不实现，保留原型/设计 |
| A06 审计日志 | 本阶段不实现，保留原型/设计 |
| 管理员认证 | 复用现有 Cookie 会话 + `require_admin`；后端为唯一授权边界 |
| 管理员开通 | 受控运维脚本 `scripts/create_admin.py`；公开注册固定 `role=user` |
| M11 边界 | M11 提供新的只读 `admin_queries` 出口；M12 不访问 M11 ORM/Repository/内部实现 |
| 数据库 | **0 张新表、0 个迁移、0 个字段/索引变更** |
| 审计 | 不创建 `audit_logs` 表；不把日志或 Job 记录包装成审计 |
| 演示数据 | **接受真实空数据**：A01 显示真实 0，A05 显示空列表；不引入模拟数据、重置机制或清理体系 |
| 决策状态 | D-111 已确认，最终编号 **D-111**；F-21/D-110/T-103b 的差异记录见 §9 |
| 用户端影响 | 无；新增路由/查询为加法，JOB-01/02 等既有接口不变 |

---

## 1. 最终范围与页面行为

### 1.1 范围表

| 页面/能力 | 最终行为 | 后端 | 前端 | 本阶段状态 |
|---|---|---|---|---|
| **A01 管理概览** | 展示全系统计划、房源、材料健康、任务健康计数 | `GET /api/v1/admin/overview` | `/admin/overview` | 真实实现 |
| **A05 Agent 任务监控** | 跨用户查看任务状态/类型/重试/错误码/时间；只读 | `GET /api/v1/admin/jobs` | `/admin/jobs` | 真实实现 |
| **A03 数据维护** | 说明演示数据范围；提供“重置演示数据”入口 | 无 | `/admin/demo` | 页面/交互保留，不执行重置 |
| **A04 重置确认** | 二次确认；确认后提示未启用真实重置、未修改数据 | 无 | A03 内弹窗 | 交互保留，不执行重置 |
| **A02 用户管理** | 仅原型展示账号/启停设计 | 无 | 无路由 | 不实现 |
| **A06 审计日志** | 仅原型展示操作类型/对象/时间/操作者 | 无 | 无路由 | 不实现 |
| 真实 demo 重置/种子 | 不做 | 无 | 无 | 明确不做 |
| 任务取消/重试/结果查看 | 不做 | 无 | 无 | 明确不做 |
| 用户启停/角色变更 | 不做 | 无 | 无 | 明确不做 |

### 1.2 后台导航与路由

```
/admin                    → 重定向 /admin/overview
/admin/overview           → A01
/admin/demo               → A03（A04 为页面内弹窗，不单独路由）
/admin/jobs               → A05
```

- 后台使用独立布局，不与用户端共用页头。
- 导航只出现：概览、演示数据、Agent 任务。
- A02/A06 不加入导航、不注册前端路由。
- 管理员登录后进入 `/admin/overview`；普通用户进入 `/plans`。
- 前端路由守卫只做体验层拦截；所有 `/admin/*` API 仍由后端 `require_admin` 授权。

### 1.3 页面状态原则

- A01/A05 必须区分“加载中”“加载失败”“空数据”“有数据”。
- 加载失败显示错误与 `request_id`，**不得把失败渲染成 0**。
- 空数据（真实 0 行）才显示 0/空列表；**接受真实空数据，不为演示造数、不引入重置或清理体系**。
- A03/A04 不发起任何重置请求；确认后只进入本地“未执行”状态。
- 任何页面不得出现“重置成功”“已清空”“数据已恢复”等与事实不符的文案。

---

## 2. 管理员身份与权限

### 2.1 现有机制核对

| 项 | 现状 | 证据 |
|---|---|---|
| 用户角色 | `users.role`，CHECK 仅 `user`/`admin` | `backend/app/db/checks.py:8` |
| 用户状态 | `users.status`，`active`/`disabled` | `USER_STATUS_CHECK` |
| 会话 | HttpOnly Cookie + 服务端 `user_sessions`；每次请求解析用户 | `backend/app/modules/identity/service.py:104-116` |
| 管理员守卫 | `require_admin` 检查 `role == "admin"`，否则 404 `OVERREACH` | `backend/app/modules/identity/api.py:44-48` |
| 注册 | 固定 `role="user"`，请求体无 role | `backend/app/modules/identity/service.py:42-50` |
| 管理员开通 | **无脚本/无流程** | 仓库无 `scripts/create_admin.py`/`create_user.py` |
| 角色变更 | 无 API；普通用户不能自升 | 无 `/admin/users` 实现 |

### 2.2 最终认证与授权契约

| 项 | 最终设计 |
|---|---|
| 登录入口 | 与普通用户共用 `POST /api/v1/auth/login`；不新增管理员登录端点 |
| 身份来源 | 服务端会话解析出的 `users.role`；不信任前端角色、不把角色放进可伪造的 JWT claim |
| 权限边界 | 后端 `require_admin` 为唯一授权边界；前端路由守卫只做 UX |
| 管理员 API | `GET /api/v1/admin/overview`、`GET /api/v1/admin/jobs` |
| 非管理员访问 | 404 `OVERREACH`（不暴露资源存在性），不是 403 |
| 未登录访问 | 401 `AUTH_REQUIRED` |
| 角色变更生效 | 下一次请求即生效；被降级/停用的管理员无法继续访问 |
| CSRF | A01/A05 均为 GET，不需要 CSRF；未来任何后台写接口必须要求 CSRF |
| 新角色 | 不新增 ops 角色；仍只有 `user`/`admin` |

### 2.3 管理员账号开通

新增受控运维脚本：

```
backend/scripts/create_admin.py
```

**调用方式：**

```bash
cd backend
python -m scripts.create_admin --email admin@example.com --display-name "运维管理员"
# 密码通过 getpass 提示输入两次，或通过 --password-stdin 从标准输入读取一行
```

**输入约束：**

- `email`：与 `RegisterIn` 相同的格式/长度规则；服务端按小写唯一索引查找。
- `display_name`：1–40 字符。
- `password`：至少 8 字符；仅创建新用户时需要；不得通过命令行参数传入，避免 shell 历史泄露。
- `--promote-existing`：显式允许把已存在的普通用户提升为 admin；不传时拒绝提升，避免误操作。
- 不提供 `--role` 参数；脚本只能创建/提升 admin。

**行为：**

1. 按小写邮箱查找 `users`。
2. 不存在：创建 `User`，`role="admin"`、`status="active"`、`session_version=0`，密码使用现有 `hash_password`（Argon2id）。
3. 已存在且 `role="admin"`：幂等 no-op，退出 0。
4. 已存在且 `role="user"`、`status="active"`：仅当显式传入 `--promote-existing` 时提升 `role="admin"`；否则拒绝并提示，不修改任何字段。提升时保留密码、会话、其他字段，不需要密码输入。
5. 已存在但 `status="disabled"`：拒绝并提示先由运维恢复账号；不静默激活。
6. 事务提交；输出 `created`/`promoted`/`already_admin`/`refused`；**不输出密码或哈希**。
7. 失败退出码非 0；不修改任何角色以外的字段。

**实现约束：**

- 使用现有 `users` 表，不新增表/列/迁移。
- 默认使用应用连接 `DATABASE_URL`；若应用角色无 `UPDATE users` 权限，使用 `DATABASE_URL_MIGRATOR`，但脚本不执行 GRANT/DDL。
- 不提供 HTTP 管理员创建接口；不开放注册时选择角色。
- 脚本的 stdout 日志是运维日志，不是 A06 审计；不宣称已写审计。

### 2.4 防止普通用户自行提升

- `RegisterIn` 没有 `role` 字段，注册服务硬编码 `role="user"`。
- 不实现 `PATCH /admin/users/{id}`，不存在角色修改 API。
- 管理员脚本只在服务器/运维环境执行，不暴露给前端。
- 每次 `/admin/*` 请求都由后端从数据库会话重新解析角色。
- 前端隐藏导航或路由守卫不能替代后端校验；测试必须直接请求 API 验证 404。

---

## 3. A01 管理概览最终设计

### 3.1 端点与响应

| 项 | 设计 |
|---|---|
| 方法/路径 | `GET /api/v1/admin/overview` |
| 权限 | 管理员；非 admin 404 `OVERREACH`；未登录 401 |
| 请求参数 | 无 |
| 成功响应 | `200 AdminOverviewDTO` |
| 失败响应 | 401/404/500；500 使用统一 `INTERNAL_ERROR` 包络 |
| 缓存 | 不做服务端缓存；每次请求实时计数 |
| 前端刷新 | 手动刷新；不强制轮询 |

**响应 Schema：**

```json
{
  "plans": 2,
  "properties": 3,
  "materials": { "pending": 0, "failed": 1 },
  "jobs": { "queued": 0, "running": 1, "failed": 1, "needs_manual": 1 }
}
```

字段约束：

- 所有计数为非负整数。
- 不返回名称、ID、正文、用户身份、时间戳或趋势。
- 不返回 `partial`、`users`、`comparisons`、`audit`、`storage` 等字段。

### 3.2 指标、来源与口径

| 指标 | 计算口径 | 数据来源 | 范围 | 可靠性/说明 |
|---|---|---|---|---|
| `plans` | `COUNT(*) FROM rental_plans` | `rental_plans` | 全系统，含 demo | 第一版无计划删除（D-98）；不按用户/状态过滤 |
| `properties` | `COUNT(*) FROM properties` | `properties` | 全系统，含 demo | 不按 `to_learn/considering/abandoned/signed` 过滤；如需只计“在跟”，另立决策 |
| `materials.pending` | `COUNT(*) WHERE deleted_at IS NULL AND parse_status='pending'` | `materials` | 全系统，含 demo | `stored` 图片不是 `pending`；墓碑排除 |
| `materials.failed` | `COUNT(*) WHERE deleted_at IS NULL AND parse_status IN ('parse_failed','extraction_failed')` | `materials` | 全系统，含 demo | 解析失败＋提取失败；不含墓碑 |
| `jobs.queued` | `COUNT(*) WHERE status='queued'` | `agent_jobs`（经 M11 查询） | 全系统，所有任务类型 | 当前快照 |
| `jobs.running` | `COUNT(*) WHERE status='running'` | `agent_jobs`（经 M11 查询） | 全系统，所有任务类型 | 含租约中的任务 |
| `jobs.failed` | `COUNT(*) WHERE status='failed'` | `agent_jobs`（经 M11 查询） | 全系统，所有任务类型 | 历史累计，不是 24h；文案不得称“今日失败” |
| `jobs.needs_manual` | `COUNT(*) WHERE status='needs_manual'` | `agent_jobs`（经 M11 查询） | 全系统，所有任务类型 | 当前代码中主要/仅 `cleanup_material_file` 耗尽时产生；不得解释为“所有需人工业务” |

**明确不出现的指标：**

- `users` 计数：A02 不实现，契约无字段；避免半成品用户管理。
- `comparisons` 计数：comparison 表尚未创建（M10 的 `0014`），A01 不依赖 M10。
- 审计/“上次重置时间”：无 `audit_logs` 表，本阶段无重置。
- “活跃用户”“成功率”“24h 趋势”“存储占用”：无明确定义/时间窗口/可靠数据源。
- demo/real 分解：D-110 的 A01=all 继续有效；本阶段不做 demo 数据体系，分解无产品价值。
- `succeeded`/`cancelled` 计数：契约不要求；不展示“成功率”，避免把 Job 成功等同于业务确认。

### 3.3 服务与查询结构

```
backend/app/modules/admin/
  api.py        # GET /admin/overview, GET /admin/jobs
  schemas.py    # AdminOverviewDTO, AdminJobSummaryDTO, AdminJobPageDTO
  service.py    # overview(), list_jobs(), 权限防御、错误摘要映射
  repo.py       # 只读 COUNT：rental_plans/properties/materials
```

- `AdminService.overview(db, actor)`：
  1. `_require_admin(actor)`（防御性；路由已由 `require_admin` 把关）。
  2. `repo.count_plans(db)`。
  3. `repo.count_properties(db)`。
  4. `repo.material_health(db)` 返回 `pending/failed`。
  5. `agent.admin_queries.count_admin_jobs_by_status(db)` 取任务计数，映射 `queued/running/failed/needs_manual`。
  6. 返回 `AdminOverviewDTO`。
- **独立 Admin Service 的含义**：`admin` 模块内的应用服务；不是独立进程、不是微服务、不是新数据库。
- **A01 聚合例外**：允许 `admin/repo.py` 对 `rental_plans`/`properties`/`materials` 做只读 `COUNT(*)`；必须只读、不读取行内容、不复制业务规则。Job 计数不得直接读 M11 表，必须走 M11 的 `admin_queries`。

### 3.4 失败与部分数据不可用

- 任一计数查询抛异常：不捕获、不降级、不返回 0；由 `RequestContextMiddleware` 统一返回 500 `INTERNAL_ERROR`（`request_id` 可用）。
- 不定义 `partial` 字段；不做“部分成功”。
- 空库是合法状态：A01 返回真实 0；0 是数据值，不是失败降级。**不为演示造数、不引入种子/重置/清理体系。**
- 前端收到 500 时显示错误状态，不保留“0”作为成功数据；若保留旧数据，必须明确标记为上次结果/过期，不得冒充当前值。
- 数据库不可达/权限错误/查询超时均按 500 处理。

### 3.5 测试验收

| 编号 | 场景 | 预期 |
|---|---|---|
| A01-T01 | 非 admin 请求 | 404 `OVERREACH` |
| A01-T02 | 未登录请求 | 401 `AUTH_REQUIRED` |
| A01-T03 | admin 请求，预置 2 计划/3 房源 | `plans=2`、`properties=3` |
| A01-T04 | 预置 pending 文本、stored 图片、deleted pending | `pending` 只计未墓碑的 pending，不含 stored/deleted |
| A01-T05 | 预置 parse_failed、extraction_failed、deleted failed | `failed` 只计未墓碑的两类失败 |
| A01-T06 | 预置六种 Job 状态 | queued/running/failed/needs_manual 计数正确；不返回 succeeded/cancelled |
| A01-T07 | 空库 | 四个计数均为 0，200 |
| A01-T08 | 任一计数查询抛异常 | 500 `INTERNAL_ERROR`，响应无伪造 0/partial |
| A01-T09 | 字段级检查 | 响应只有整数/嵌套整数；无名称/ID/正文/用户字段 |
| A01-T10 | 性能/语义 | `failed`/`needs_manual` 为当前累计；文档/页面文案不称“今日” |

---

## 4. A05 Agent 任务监控最终设计

### 4.1 现有 M11 事实与约束

| 项 | 现状 | 对设计的影响 |
|---|---|---|
| `JobQuery` | `get_owned_job`/`jobs_for_target`/`contract_jobs_for_task` 全部按 `user_id` 过滤 | 不能直接复用；不得取消用户隔离 |
| `JobView` | 含 `result_json`、`last_error` | 不能作为 admin DTO |
| `JobDTO` | 含 `error_message`、`result_summary` | 不能复用；admin 需独立 schema |
| `agent_jobs` 字段 | `payload`、`result_json`、`last_error`、`worker_id`、`lease_expires_at`、`next_attempt_at`、`enqueue_key`、`prompt_version`、`model`、`tokens_*`、`latency_ms` | 全部默认禁止暴露 |
| 状态 | `queued/running/succeeded/failed/needs_manual/cancelled` | 直接使用，不新增/不改语义 |
| 任务类型 | 七种：`extract_material`、`extract_commitments`、`organize_observation`、`extract_contract_items`、`summarize_comparison`、`cleanup_material_file`、`suggest_issues` | 筛选/展示使用现有枚举 |
| 目标类型 | 六种：`material`、`communication_version`、`viewing_record`、`verification_task`、`comparison_result`、`property` | 展示使用现有枚举 |
| 内容风险 | `commitments.py` 将 Claim 结果写入 `result_json` | 绝不返回 `result_json`/`result_summary` |
| `plan_id` | 列存在但 `enqueue` 未写入 | 不作为筛选/归属依据 |

**状态语义（必须按现有 ENUM 展示，不得改写）：**

| 状态 | 含义 | 管理端展示注意 |
|---|---|---|
| `queued` | 排队中 | 不代表已开始 |
| `running` | 执行中 | 有租约；不代表已写入 |
| `succeeded` | 已成功 | 仅表示候选已落库，**不代表用户已确认** |
| `failed` | 已失败 | 无业务写入；不代表档案被改写 |
| `needs_manual` | 需人工处理 | 当前主要/仅 cleanup 耗尽；不是“所有人工业务” |
| `cancelled` | 已取消 | 目标已失效/取消；不代表失败原因一定是模型 |

### 4.2 管理员可查询字段（白名单）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID | Job ID |
| `task_type` | string（现有七值） | 任务类型 |
| `status` | string（现有六值） | 任务状态 |
| `target_type` | string（现有六值） | 排障用目标类型；仅用于定位任务目标 |
| `target_id` | UUID | 排障用目标 ID；仅文本展示，不提供跳转 |
| `attempt` | int | 已执行次数 |
| `max_attempts` | int | 最大执行次数 |
| `error_code` | string/null | 机器错误码；可能是 `timeout/rate_limited/server_error/unauthorized/forbidden/config/schema/unsupported_task/handler_error/target_invalid` 等 |
| `error_summary` | string/null | 由 `error_code` 经服务端白名单映射出的安全文案；不来自 `last_error` |
| `queued_at` | datetime | 由 `created_at` 映射；+08:00 |
| `started_at` | datetime/null | 开始时间 |
| `finished_at` | datetime/null | 结束时间 |

> `target_type`/`target_id` 仅在排障定位任务目标时使用；A05 本身即排障页，因此列表行保留这两个字段属于“排障确有必要”，但不得被其他页面/用途复用。A05 不提供以它们为参数的详情/跳转接口，不链接用户资料、材料或业务详情，前端不据此生成路由链接。`target_id` 不是访问凭证：管理员调用用户端资源 API 时仍受原有归属校验约束，不能借 `target_id` 读取他人材料/档案。若未来安全评审认为非必要，可再次裁剪。

**禁止暴露（默认拒绝，不在 DTO 中即不返回）：**

- `payload`、`result_json`、`result_summary`
- `last_error`、`error_message`、原始异常文本、堆栈、原始模型响应
- `worker_id`、`lease_expires_at`、`next_attempt_at`
- `enqueue_key`、`prompt_version`、`model`、`tokens_in`、`tokens_out`、`latency_ms`
- 用户 `id`/`email`/`display_name`/`user_ref`（本阶段不返回任何用户标识，不引入 `user_ref`）
- 材料/合同/沟通/档案正文、摘录、storage_key、下载 URL、用户材料内容
- `replayed`（列表无意义）
- 任何可点击的用户资料、材料或业务详情深链

### 4.3 筛选、分页、排序

| 项 | 规则 |
|---|---|
| `status` | 可选；仅六值；非法 → 422 `VALIDATION_FAILED` |
| `task_type` | 可选；仅七值；非法 → 422 |
| `page` | 默认 1；≥1；无固定业务上限（仅受整数/offset 范围约束）；非法 → 422 |
| `size` | 默认 20；最小值 1，最大值 100；非法 → 422 |
| 组合 | `status` 与 `task_type` 为 AND；均可省略 |
| 排序 | 默认且固定 `created_at DESC, id DESC`；`id DESC` 为唯一最终键，保证 `created_at` 相同时翻页稳定、不重复/不遗漏；不开放客户端排序 |
| 分页 | `LIMIT/OFFSET`，`offset=(page-1)*size`；返回 `page/size/total`；`total` 为过滤后总数，不是当前页条数 |
| 空结果 | `200` + `items:[]` + `total:0` |
| 非法参数 | 非法 `status`/`task_type`/`page`/`size` 一律 422 `VALIDATION_FAILED`，不返回 500、不静默忽略 |
| 用户筛选 | **不支持**；不接收 `user_id`/`user_ref` |
| 目标筛选 | 本阶段不支持 `target_type/target_id` 查询参数；只展示 |
| 时间范围 | 本阶段不支持 |

### 4.4 错误信息的安全摘要规则

- API 只返回 `error_code` 与 `error_summary`；**不返回** `last_error`/`error_message`、堆栈、原始模型响应或任何原始异常信息。
- `error_summary` 必须由 M12 服务端按 `error_code` 白名单映射；**禁止直接截断、透传或拼接** `last_error`、异常字符串、模型原始响应或堆栈。
- 未知非空码统一为“任务失败”；`error_code=null` 时 `error_summary=null`。
- 映射表：

| `error_code` | `error_summary` |
|---|---|
| `timeout` | 模型调用超时 |
| `rate_limited` | 模型调用被限流 |
| `server_error` | 模型服务异常 |
| `unauthorized` | 模型鉴权失败 |
| `forbidden` | 模型访问被拒绝 |
| `config` | 模型配置异常 |
| `schema` | 模型输出格式无效 |
| `unsupported_task` | 不支持的任务类型 |
| `handler_error` | 任务处理异常 |
| `target_invalid` | 任务目标已失效 |
| 其他非空值 | 任务失败 |
| `null` | `null` |

- 前端可同时显示 `error_summary` 和 `error_code`；不得显示原始 `last_error`。

### 4.5 用户标识暴露决策

**最终决定（已确认）：A05 v1 不返回任何用户标识，不引入 `user_ref`。**

- 不返回 `user_id`、`email`、`display_name`。
- 不返回 `user_ref`。
- 理由：A05 是任务健康监控，不是用户管理；`id`/`target_id` 已足够定位任务；最小暴露原则优先。
- 不采用 UUID 前缀作为“不可逆标识”：UUID 前缀仍可关联/枚举，不是真正不可逆。
- 本阶段不引入 `user_ref`。仅未来若运营必须按用户归组/归因，另行决策新增：
  - `user_ref = HMAC-SHA256(server_secret, str(user_id))[:16]`（稳定、不可逆、不可枚举）；
  - 需要新增服务端密钥配置、契约字段和筛选参数；
  - 不作为本阶段实现内容。
- 不提供按用户筛选；避免通过筛选侧信道推断用户任务量。

### 4.6 不支持的操作

- 不提供任务取消、重试、删除、确认、结果查看、payload 查看。
- 不提供任务详情端点；列表行即全部管理视图。
- 不提供深链到材料/合同/沟通/档案/用户页面，不提供用户资料跳转。
- 不提供 CSV/导出（本阶段无需求，且增加数据外泄面）。
- 不提供批量操作。

理由：这些操作涉及租约、幂等键、回调副作用、用户上下文和业务一致性；A05 只做监控，避免越权与竞态。

### 4.7 M11 受控只读接口

新增文件：

```
backend/app/modules/agent/admin_queries.py
```

**DTO：**

```python
@dataclass(frozen=True)
class AdminJobView:
    id: uuid.UUID
    task_type: str
    status: str
    target_type: str
    target_id: uuid.UUID
    attempt: int
    max_attempts: int
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

@dataclass(frozen=True)
class AdminJobPage:
    items: tuple[AdminJobView, ...]
    total: int
```

**方法签名：**

```python
def list_admin_jobs(
    db: Session,
    *,
    status: str | None = None,
    task_type: str | None = None,
    page: int = 1,
    size: int = 20,
) -> AdminJobPage: ...

def count_admin_jobs_by_status(db: Session) -> dict[str, int]: ...
```

**行为契约：**

- `list_admin_jobs`：
  - `WHERE` 可选 `status`、`task_type`；两者 AND。
  - `ORDER BY created_at DESC, id DESC`。
  - `LIMIT :size OFFSET (:page-1)*:size`。
  - 用同一过滤条件执行 `COUNT(*)` 得 `total`。
  - 返回 `AdminJobPage`。
- `count_admin_jobs_by_status`：
  - `SELECT status, COUNT(*) FROM agent_jobs GROUP BY status`。
  - 返回六种状态的字典；缺失状态补 0。
- 输入校验：
  - `status in JOB_STATUSES`、`task_type in JOB_TASK_TYPES`、`page >= 1`、`1 <= size <= 100`；非法抛 `ValueError`（编程错误）。
  - M12 HTTP 层先用 Pydantic/`Literal` 校验并返回 422，正常不会把非法值传到 M11。
- 会话/事务：
  - 只读；不 `commit`/`rollback`；不加锁；调用方持有 session。
- 权限前提：
  - 该查询**不是 HTTP 接口**，只能由已通过 `require_admin` 的 M12 `AdminService` 调用。
  - 查询内部不接收 `user_id`、不做用户过滤；不得从用户端路由调用。
  - “受控”由三点保证：模块出口唯一、DTO 白名单、M12 运行时 admin 校验。
- 对现有 M11 的影响：
  - 只新增文件/函数/DTO；不修改 `queries.py`、`JobView`、`JobDTO`、JOB-01/02。
  - 不新增表/迁移/索引。
  - 现有 M11 测试不变；新增 admin query 单测。

### 4.8 M12 调用与权限位置

```
HTTP GET /api/v1/admin/jobs
  → admin/api.py: Depends(require_admin)        # 权威授权
  → admin/service.py: list_jobs(db, actor, ...) # 防御性 _require_admin(actor)
  → agent.admin_queries.list_admin_jobs(...)    # 只读、无用户过滤
  → AdminJobSummaryDTO + error_summary 映射
```

- `require_admin` 在路由层执行；非 admin 404。
- `AdminService` 再次检查 `actor.role == "admin"`，防止未来有人绕过路由直接调用服务；不是第二套权限模型。
- M11 查询不做角色判断；它是内部读模型，权限前提由 M12 保证。
- 不把 `CurrentUser` 传给 M11，避免 M11 依赖 HTTP/身份细节。

### 4.9 API Schema

**请求：**

```
GET /api/v1/admin/jobs?status=failed&task_type=extract_contract_items&page=1&size=20
```

**成功响应：**

```json
{
  "items": [
    {
      "id": "50000000-0000-4000-8000-000000000002",
      "task_type": "extract_contract_items",
      "status": "failed",
      "target_type": "verification_task",
      "target_id": "a0000000-0000-4000-8000-000000000001",
      "attempt": 3,
      "max_attempts": 3,
      "error_code": "schema",
      "error_summary": "模型输出格式无效",
      "queued_at": "2026-11-26T11:05:00+08:00",
      "started_at": "2026-11-26T11:05:01+08:00",
      "finished_at": "2026-11-26T11:06:40+08:00"
    }
  ],
  "page": 1,
  "size": 20,
  "total": 1
}
```

**错误：**

| 场景 | 状态/体 |
|---|---|
| 未登录 | 401 `AUTH_REQUIRED` |
| 非 admin | 404 `OVERREACH`，`message="资源不存在"` |
| `status`/`task_type` 非法 | 422 `VALIDATION_FAILED`，details 指明字段 |
| `page/size` 非法 | 422 `VALIDATION_FAILED` |
| 查询/数据库异常 | 500 `INTERNAL_ERROR` |
| 无结果 | 200，`items=[]`、`total=0` |

- 时间格式与现有 Job API 一致：`+08:00`、秒精度。
- 不返回 `error_message`、`result_summary`、`payload`、用户字段。
- 不新增错误码；复用现有 `ERROR_CODE_V1`。

### 4.10 前端 A05 页面

- 表格列：Job ID（短显示/复制）、任务类型、状态、目标类型/ID、`attempt/max_attempts`、`error_summary`（附 `error_code`）、`queued_at/started_at/finished_at`。
- 筛选：状态下拉、任务类型下拉、查询/重置；分页。
- 无行点击、无详情抽屉、无操作按钮、无深链。
- 状态文案使用 ENUM 字典；`succeeded` 旁可注“不代表用户已确认”；`failed` 旁可注“无业务写入”；`needs_manual` 不扩展为所有人工业务。
- 加载失败显示错误与 `request_id`，不显示空表冒充成功。
- 空结果显示“暂无任务”。
- 不自动轮询；手动刷新。

### 4.11 Mock 与契约变更

| 项 | 变更 |
|---|---|
| `mock/fixtures/admin_jobs.json` | **新增**：`{items,page,size,total}`，字段与 `AdminJobSummary` 一致；不含 `result_summary/error_message` |
| `mock/fixtures/jobs.json` | 保留给用户端 JOB-01/02，**不复用**于 A05 |
| `mock/fixtures/_manifest.json` | ADM-03 指向 `admin_jobs.json`；移除 ADM-02 reset 映射；ADM-04/05/06 保持不实现 |
| `API_CONTRACT_V1.md` §2.11 | ADM-03 改为 `AdminJobSummary`/`AdminJobPage`；ADM-02 标“不实现” |
| `API_OPENAPI_V1.yaml` | 新增 `AdminJobSummary`/`AdminJobPage`；`/admin/jobs` 使用新 schema；移除 `/admin/demo/reset` 可执行路径 |
| `docs/development/02_前端实现方案.md` | admin 任务字段改为安全字段；明确不适用于用户端 JOB-01/02 的 `result_summary/error_message` |

### 4.12 测试验收

| 编号 | 场景 | 预期 |
|---|---|---|
| A05-T01 | 非 admin | 404 `OVERREACH` |
| A05-T02 | 未登录 | 401 `AUTH_REQUIRED` |
| A05-T03 | admin 默认列表 | 200；按 `created_at DESC,id DESC`；分页/total 正确；`created_at` 相同数据也不重复/不遗漏 |
| A05-T04 | `status=failed` | 只返回 failed |
| A05-T05 | `task_type=extract_contract_items` | 只返回该类型 |
| A05-T06 | status+task_type 组合 | AND 过滤 |
| A05-T07 | 非法 status/task_type/page/size | 422，details 字段正确 |
| A05-T08 | 空结果 | 200，items=[]，total=0 |
| A05-T09 | 字段级白名单 | 不含 payload/result_json/result_summary/last_error/error_message/堆栈/原始模型响应/worker/lease/enqueue_key/model/tokens/user/email/display_name/user_ref |
| A05-T10 | 错误摘要 | 已知 code 映射正确；未知 code → “任务失败”；null → null；摘要不含原始 `last_error`/堆栈/模型响应 |
| A05-T11 | 状态语义 | 六状态原样返回；不新增/不改写 |
| A05-T12 | 无操作/详情/跳转 | 不存在取消/重试/详情端点；不存在以 `target_type/target_id` 跳转用户资料/材料/业务详情的路由 |
| A05-T13 | 用户端回归 | JOB-01/02 响应/权限不变 |
| A05-T14 | 边界检查 | M12 仅 import `agent.admin_queries`；不 import `AgentJob`/`agent.queries`/`agent.jobs` |
| A05-T15 | 稳定分页 | 构造多条 `created_at` 相同的记录，逐页遍历无重复/无遗漏 |

---

## 5. A03/A04 页面交互契约

### 5.1 页面入口

- 路由：`/admin/demo`；后台导航“演示数据”。
- A04 不是独立路由；是 A03 内的确认弹窗。
- 页面不依赖任何 `/admin/demo/*` API；不新增后端服务。
- 页面不读取/展示演示数据计数；只展示范围说明与当前状态，避免暗示存在 demo 数据集。

### 5.2 A03 页面

**页面状态：**

| 元素 | 最终内容 |
|---|---|
| 标题 | 演示数据 |
| 状态徽标 | 未启用真实重置 |
| 说明 | 当前版本仅保留演示数据范围说明与二次确认交互；确认不会删除或修改任何数据。 |
| 范围 | 演示计划及其关联的房源、材料、档案和业务记录（概念说明；不执行）。 |
| 影响 | 不影响真实用户的计划、材料、档案和业务记录。 |
| 主按钮 | “重置演示数据” → 打开 A04 |
| 次按钮 | 无（不提供任意范围选择、不提供清空全部数据） |

- 不显示“上次重置时间”“演示数据条数”“重置成功次数”等无数据来源信息。
- 不显示“全系统重置/清空所有数据”等错误表述。
- 不加载 `/admin/demo/status`（本阶段不存在）。

### 5.3 A04 弹窗与确认流程

**状态机：**

```
closed
  → open_confirm（点击“重置演示数据”）
  → not_enabled（点击“确认（仅演示）”）
  → closed（点击“关闭”/取消/ESC）
```

**open_confirm 内容：**

```
标题：确认重置演示数据？
正文：
- 影响范围：演示计划及其关联数据。
- 不影响：真实用户的计划、材料、档案和业务记录。
- 本版本不执行真实重置；确认后不会删除或修改任何数据。
按钮：[取消] [确认（仅演示）]
```

**not_enabled 内容：**

```
标题：未执行重置
正文：本版本未启用真实重置；没有删除或修改任何数据。
按钮：[关闭]
```

**交互要求：**

- 点击“取消”：关闭弹窗，无请求、无状态变更。
- 点击“确认（仅演示）”：只切换本地弹窗状态；**不发 HTTP 请求**。
- 不使用成功图标/绿色对勾/“重置成功”/“已恢复初始状态”等文案。
- 不写 `localStorage`/`sessionStorage` 业务状态；刷新后回到初始页面状态。
- 不要求 CSRF/Idempotency-Key；因为没有写请求。
- 不做 loading 动画假装执行；可即时切换。

### 5.4 如何保证前端不发出重置请求

- `frontend/src/api/admin.ts` **不提供** `resetDemo`/`post('/admin/demo/reset')` 方法。
- `AdminDemo.vue` 不导入任何 HTTP 客户端；确认处理函数只修改本地 `ref` 状态。
- 代码评审/静态检查：搜索 `demo/reset`，前端应 0 命中（文档/注释除外）。
- 验收时用浏览器 Network 面板或 Playwright 断言：点击确认后无 `/admin/demo/reset` 请求。
- 后端不注册 `/api/v1/admin/demo/reset`；旧路径请求返回 404 `NOT_FOUND`，不返回 200/410 假成功。
- 不创建空壳 POST 端点；不返回 `{reset:true}`。

### 5.5 数据修改与审计

- A03/A04 不修改任何业务表、不删除文件、不写 Job、不写审计。
- 不建设 demo namespace、特殊 owner、种子数据、文件清理、级联删除。
- 不记录“点击确认”为审计事件；没有审计表，也没有有意义的敏感操作。
- 验收时对比操作前后关键表行数（users/rental_plans/properties/materials/agent_jobs 等）应完全不变。

### 5.6 测试验收

| 编号 | 场景 | 预期 |
|---|---|---|
| A03-T01 | 打开 `/admin/demo` | 页面显示“未启用真实重置”、范围/影响说明 |
| A03-T02 | 点击“重置演示数据” | 打开 A04；无网络请求 |
| A03-T03 | 点击“取消” | 弹窗关闭；无请求、无数据变化 |
| A03-T04 | 点击“确认（仅演示）” | 显示“未执行重置”；无请求；无成功文案 |
| A03-T05 | Network 断言 | 无 `/admin/demo/reset` 请求 |
| A03-T06 | DB 断言 | 操作前后关键表行数不变 |
| A03-T07 | 文案检查 | 无“重置成功/已清空/已恢复初始” |
| A03-T08 | 导航检查 | 只有概览/演示数据/Agent 任务；A02/A06 不出现 |

---

## 6. 模块边界与工程结构

### 6.1 M12 / M11 职责

| 模块 | 负责 | 不负责 |
|---|---|---|
| **M12 admin** | 后台 HTTP API、管理员权限入口、A01 聚合协调、A05 安全摘要映射、后台页面、A03/A04 交互 | 不拥有 Job 表/状态机；不直接读 M11 ORM/Repository；不做真实重置/审计/用户管理 |
| **M11 agent** | `agent_jobs` 数据、Job 状态/队列语义、用户级查询、**admin 只读查询出口** | 不做后台 HTTP/页面；不判断管理员角色；不改用户级查询隔离 |
| **M01 identity** | 用户/会话/角色、`require_admin`、密码哈希 | 不做后台业务查询；不开放注册选 role |
| **M02/M03/M04** | 计划/房源/材料数据与业务规则 | 不感知后台；不新增后台专用字段 |

### 6.2 代码结构

```
backend/app/modules/admin/
  __init__.py
  api.py          # GET /admin/overview, GET /admin/jobs
  schemas.py      # AdminOverviewDTO, MaterialHealthDTO, JobHealthDTO,
                  # AdminJobSummaryDTO, AdminJobPageDTO
  service.py      # overview(), list_jobs(), _require_admin(), error summary map
  repo.py         # 只读 COUNT：rental_plans/properties/materials

backend/app/modules/agent/
  admin_queries.py  # AdminJobView, AdminJobPage, list_admin_jobs,
                    # count_admin_jobs_by_status
  # queries.py / api.py / models.py / jobs.py 不改

backend/scripts/
  create_admin.py  # 受控管理员创建/提升

frontend/src/
  layouts/AdminLayout.vue
  views/admin/AdminOverview.vue
  views/admin/AdminJobs.vue
  views/admin/AdminDemo.vue
  api/admin.ts
  router/index.ts   # /admin 子路由 + 角色守卫
```

- `main.py` 注册 `admin` router，前缀 `/api/v1`。
- `admin/api.py` 的每个端点都依赖 `require_admin`。
- `admin/service.py` 不 import `AgentJob`/`agent.queries`/`agent.jobs`；只 import `agent.admin_queries`。
- `admin/repo.py` 只做只读计数；不写、不读正文、不复制业务规则。

### 6.3 依赖方向

```
admin → identity (require_admin, CurrentUser)
admin → agent.admin_queries (只读 Job 摘要/计数)
admin → planning/property/archive (只读 COUNT 聚合例外)
任何模块 → admin: 无
agent → admin: 无
```

- 无循环依赖。
- M12 不因 A03/A04 依赖 M10/comparison。
- M12 不因 A01 依赖 M10：A01 不统计 comparison。
- M12 无迁移，不与 M10 `0014` 产生 Alembic 顺序冲突。

### 6.4 对现有功能的影响

- 新增 `/api/v1/admin/*` 路由；不修改现有路由。
- 新增 `agent/admin_queries.py`；不修改现有 M11 查询/接口。
- 新增 `admin` 模块与前端页面；不修改用户端页面。
- 不新增/修改表、列、索引、迁移。
- 不修改用户端权限、任务状态、业务流程。
- 现有 JOB-01/02、材料、档案、计划、看板等测试应保持通过。

### 6.5 数据库与迁移

| 项 | 决定 |
|---|---|
| 新表 | 0 |
| 修改表 | 0 |
| 新列/索引 | 0 |
| 迁移 | 0（不新增 `0014`/`0015`；M10 的 `0014` 与本设计无关） |
| `audit_logs` | 不创建；阶段四设计保留，未来 A06 再做 |
| `comparison_*` | 不创建；M10 负责 |
| `agent_jobs` | 不改结构；仅新增只读查询 |
| `users` | 不改结构；admin 脚本复用现有表 |
| 种子/重置脚本 | 不新增 |

### 6.6 契约/OpenAPI/Mock 变更

| 文件/项 | 变更 |
|---|---|
| `API_CONTRACT_V1.md` §2.11 | ADM-01 保留；ADM-02 标“不实现（D-111）”；ADM-03 改安全 schema；ADM-04/05/06 保持不实现 |
| `API_OPENAPI_V1.yaml` | 移除 `/admin/demo/reset` 可执行路径；`/admin/jobs` 使用 `AdminJobPage`/`AdminJobSummary`；`/admin/overview` 保持 |
| `mock/fixtures/admin_overview.json` | 保留；按最终口径校验 |
| `mock/fixtures/admin_jobs.json` | 新增 |
| `mock/fixtures/jobs.json` | 保留给用户端；不复用 |
| `mock/fixtures/_manifest.json` | 更新 ADM-01/03 映射；移除 ADM-02 reset |
| `docs/development/02_前端实现方案.md` | 更新 admin 字段说明；区分用户端 JobDTO 与 admin 摘要 |
| `ENUM_DICTIONARY_V1.md` | 不改；沿用现有 Job 状态/任务/目标类型 |
| `ERROR_CODE_V1.md` | 不改；复用现有错误码 |

> Mock/fixture 仅用于前端开发与自动化测试，不进入运行时数据库、不作为演示数据；不新增种子、重置或清理脚本。

---

## 7. API 契约汇总

### 7.1 端点

| ID | 方法/路径 | 权限 | 用途 | 状态 |
|---|---|---|---|---|
| ADM-01 | `GET /api/v1/admin/overview` | admin | A01 全系统聚合计数 | 实现 |
| ADM-03 | `GET /api/v1/admin/jobs` | admin | A05 跨用户任务摘要 | 实现 |
| ADM-02 | `POST /api/v1/admin/demo/reset` | — | 真实重置 | **不实现**（D-111） |
| ADM-04 | `GET /api/v1/admin/users` | — | 用户管理 | 不实现 |
| ADM-05 | `PATCH /api/v1/admin/users/{id}` | — | 启停用户 | 不实现 |
| ADM-06 | `GET /api/v1/admin/audit` | — | 审计查询 | 不实现 |

- 不新增 ADM-07；A03/A04 无后端 API。
- 旧 `/admin/demo/reset` 路径不存在；请求返回 404 `NOT_FOUND`，不返回假成功。

### 7.2 通用约定

- 前缀 `/api/v1`；认证 Cookie；GET 无 CSRF。
- 时间：`+08:00`、秒精度。
- 列表分页：`{items,page,size,total}`；默认 `page=1,size=20`，上限 100；非法 422。
- 错误包络：`{code,message,details?,request_id}`。
- 非 admin 统一 404 `OVERREACH`，不泄露存在性。
- 500 统一 `INTERNAL_ERROR`，不返回伪造数据。

### 7.3 A01 示例

```http
GET /api/v1/admin/overview
Cookie: session=...
```

```json
{
  "plans": 2,
  "properties": 3,
  "materials": { "pending": 0, "failed": 1 },
  "jobs": { "queued": 0, "running": 1, "failed": 1, "needs_manual": 1 }
}
```

### 7.4 A05 示例

```http
GET /api/v1/admin/jobs?status=failed&task_type=extract_contract_items&page=1&size=20
Cookie: session=...
```

```json
{
  "items": [
    {
      "id": "50000000-0000-4000-8000-000000000002",
      "task_type": "extract_contract_items",
      "status": "failed",
      "target_type": "verification_task",
      "target_id": "a0000000-0000-4000-8000-000000000001",
      "attempt": 3,
      "max_attempts": 3,
      "error_code": "schema",
      "error_summary": "模型输出格式无效",
      "queued_at": "2026-11-26T11:05:00+08:00",
      "started_at": "2026-11-26T11:05:01+08:00",
      "finished_at": "2026-11-26T11:06:40+08:00"
    }
  ],
  "page": 1,
  "size": 20,
  "total": 1
}
```

### 7.5 错误示例

```json
{
  "code": "OVERREACH",
  "message": "资源不存在",
  "details": null,
  "request_id": "req-..."
}
```

```json
{
  "code": "VALIDATION_FAILED",
  "message": "请求参数不正确",
  "details": [{"field": "status", "issue": "invalid"}],
  "request_id": "req-..."
}
```

---

## 8. 测试验收总清单

### 8.1 权限与认证

| 编号 | 场景 | 预期 |
|---|---|---|
| AUTH-M12-01 | 未登录访问 `/admin/overview`/`/admin/jobs` | 401 `AUTH_REQUIRED` |
| AUTH-M12-02 | 普通用户访问两个 admin API | 404 `OVERREACH` |
| AUTH-M12-03 | admin 访问两个 API | 200 |
| AUTH-M12-04 | 公开注册请求额外携带 `role=admin` | 该字段被忽略；仍创建 `role=user` |
| AUTH-M12-05 | 注册用户自行调用 admin API | 404 |
| AUTH-M12-06 | 管理员被降级为 user 后下一请求 | 404 `OVERREACH` |
| AUTH-M12-06b | 管理员被 disabled 后下一请求 | 401 `AUTH_EXPIRED`（按现有会话规则） |
| AUTH-M12-07 | 前端隐藏/显示导航 | 不构成授权；直接 API 测试为准 |

### 8.2 管理员开通脚本

| 编号 | 场景 | 预期 |
|---|---|---|
| ADMIN-S-01 | 新邮箱创建 admin | 成功；role=admin/status=active；可登录 |
| ADMIN-S-02 | 已存在 user + `--promote-existing` | role=admin；密码/会话不变 |
| ADMIN-S-02b | 已存在 user，未传 `--promote-existing` | 拒绝；role 不变 |
| ADMIN-S-03 | 已存在 admin 重复执行 | no-op，退出 0 |
| ADMIN-S-04 | disabled 用户 | 拒绝，不激活 |
| ADMIN-S-05 | 非法 email/display_name/password | 非 0 退出；不写库 |
| ADMIN-S-06 | 输出检查 | 不出现密码/哈希 |
| ADMIN-S-07 | 公开注册 | 仍固定 user；无角色选择 |

### 8.3 A01

见 §3.5 A01-T01～T10。

### 8.4 A05

见 §4.12 A05-T01～T14。

### 8.5 A03/A04

见 §5.6 A03-T01～T08。

### 8.6 边界与回归

| 编号 | 场景 | 预期 |
|---|---|---|
| BND-01 | 静态检查 M12 import | 仅 `agent.admin_queries`；无 `AgentJob`/`agent.queries`/`agent.jobs` |
| BND-02 | M11 admin query | 无 `user_id` 过滤；仅 admin service 调用 |
| BND-03 | 现有 M11 用户端 JOB-01/02 | 响应/权限不变；测试通过 |
| BND-04 | Alembic | 单头；无 M12 新迁移；无 `audit_logs` |
| BND-05 | 数据库结构 | 与 0013 一致；无新表/列/索引 |
| BND-06 | OpenAPI | 无 `/admin/demo/reset` 可执行路径；ADM-03 schema 正确 |
| BND-07 | Mock | `admin_jobs.json` 与 schema 一致；`jobs.json` 仍服务用户端 |
| BND-08 | 前端构建 | `npm run build` 通过 |
| BND-09 | 全量后端测试 | 现有测试不回归；新增 admin 测试通过 |

---

## 9. 与 F-21、D-110、T-103b 的关系及 D-111

### 9.1 差异表

| 项 | 原要求 | 本次收敛后 | 能否宣称完成 |
|---|---|---|---|
| **需求 F-21** | 存在可操作、可重置的虚构演示数据，且与用户数据隔离 | A03/A04 保留页面与确认交互；不执行真实重置；不创建 demo 数据集 | **不能宣称 F-21 完整通过**；只能称“交互保留、重置未启用” |
| **需求 §4.11** | 提供可重置的七要素演示数据；重置后恢复初始；不得删除用户数据 | 不创建种子、不实现重置；页面说明范围；确认零数据变更 | **不能宣称 §4.11 完成** |
| **D-110** | A01=all；A03/A04 demo-only reset；minimal audit；Advisory Lock+Idempotency-Key | A01=all 保留；reset/audit/lock/idempotency 本阶段不启用；设计保留 | 仅可称 A01=all 完成；其余暂不适用 |
| **T-103b** | A03/A04 重置页 + `POST /admin/demo/reset`；重置不影响真实数据 | A03/A04 页面/确认保留；不实现 POST；确认无数据变更 | **不能按 T-103b 原文宣称完成**；按 D-111 新验收 |
| **D-103** | A01/A03/A04/A05 为 P0 页面；A02/A06 保留设计不实现 | A01/A05 真实实现；A03/A04 页面/交互保留、实现深度收窄；A02/A06 仅原型/设计 | D-111 已确认；实现并通过验收后可按收敛后范围宣称，不得按原实现深度宣称 |
| **课程要求** | 前台 + 后台 A01–A06 原型 | 不变；原型仍须补齐 A01–A06 | 原型要求独立于实现范围；不因收敛取消 |
| **D-92** | 公开演示使用虚构数据；用户材料私有 | 不创建 demo 数据；无冲突 | 本阶段不涉及 |
| **D-105** | 开放注册；注册固定 user | 不变；管理员仅脚本开通 | 不冲突 |

### 9.2 正式文本：D-111

> 以下为产品负责人已确认的正式文本，最终编号 **D-111**；追加记录，不删除、不覆盖 D-103/D-110/F-21/T-103b。

**D-111（M12 后台范围收敛，2026-12-04，最终编号 D-111）：**

1. **范围。** M12 定位为只读运维后台 + 无副作用演示交互。Alpha/M12 阶段实现 A01 管理概览与 A05 Agent 任务监控；A03/A04 保留页面与二次确认交互但不执行真实重置；A02 用户管理、A06 审计日志仅保留原型与设计，不实现。
2. **A01。** `GET /api/v1/admin/overview` 返回全系统聚合计数：`plans`、`properties`、`materials.pending/failed`、`jobs.queued/running/failed/needs_manual`。统计来自真实数据；查询失败整体 500 `INTERNAL_ERROR`，不返回部分结果或伪造 0；不展示无可靠来源的用户/比较/审计/趋势指标。
3. **A03/A04。** 不实现 `POST /api/v1/admin/demo/reset`；A03/A04 保留页面与二次确认交互。最终确认后明确提示“本版本未启用真实重置、未修改任何数据”；不删除/修改业务数据，不建设 demo 数据隔离、特殊 owner、种子/文件清理或级联删除体系。接受真实空数据，不引入模拟数据、重置或清理机制。
4. **A05。** `GET /api/v1/admin/jobs` 仅返回安全任务元数据：`id`、`task_type`、`status`、`target_type`、`target_id`、`attempt`、`max_attempts`、`error_code`、`error_summary`、`queued_at`、`started_at`、`finished_at`。`error_summary` 必须由后端按 `error_code` 映射为固定安全摘要，不得截断/透传原始异常、堆栈或模型原始响应。不返回 `payload`、`result_json`/`result_summary`、`last_error`/`error_message`、用户身份或正文；本阶段不返回任何用户标识，不引入 `user_ref`；`target_type`/`target_id` 仅用于排障定位，不提供跳转至用户资料、材料或业务详情的能力；不提供任务详情、取消、重试等写操作，不提供按用户筛选。
5. **权限。** 管理员权限由后端 `require_admin` 校验；非 admin 访问 `/admin/*` 一律 404 `OVERREACH`；管理员账号仅通过受控运维脚本创建或提升；公开注册固定 `role=user`；不新增 ops 角色。
6. **数据层。** 本阶段不新增数据库表或迁移；不创建 `audit_logs` 表；不修改现有表结构；不影响用户端权限、任务状态和业务流程。
7. **历史决策关系。** 本决策为追加记录，不删除、不覆盖旧决策。自本决策生效起，在本阶段范围内：
   - D-103 的 A01/A03/A04/A05 P0 页面保留；A01/A05 按本决策实现，A03/A04 仅保留页面与确认交互、不含 `POST /admin/demo/reset`；A02/A06 仍不完整实现。
   - F-21/需求 §4.11 的“可重置”收窄为“保留 A03/A04 页面与确认交互，不执行真实重置”；不得宣称 F-21/§4.11 完整通过。
   - D-110 的 A01=all 继续有效；A03/A04 demo reset、minimal audit、Advisory Lock/Idempotency-Key 暂不启用，设计保留。
   - T-103b 的 `POST /admin/demo/reset` 验收改为“不实现该写接口、不产生数据变更”。
8. **课程原型。** 课程要求的 A01–A06 后台原型仍须按 D-103 补齐，不因实现收窄而取消。
9. **适用范围。** 本决策仅适用于 Alpha/M12 当前阶段；未来真实重置、审计、用户管理或任务操作需另立决策。

### 9.3 登记与同步

> D-111 已正式同步至总纲、Alpha 决策记录、需求注记、页面清单与阶段五；以下记录同步位置与后续契约/实现同步项。

- **编号核对：** 截至本轮，总纲 §9.1 与 Alpha 决策记录止于 D-110，未发现 D-111 的正式占用；最终采用 **D-111**。若后续正式记录出现编号冲突，按正式决策编号顺延并同步所有引用。
- **总纲 §9.1：** 已追加 D-111；保留 D-103/D-110 原文，未覆盖。
- **Alpha 决策记录：** 已追加 §8.6 D-111；保留 D-103～D-110 原文。
- **需求 F-21/§4.11：** 已加注“本阶段按 D-111 执行”；未重写历史正文，未宣称原验收完成。
- **页面清单 A03/A04/A05：** 已更新最终行为（A03/A04 无真实重置；A05 安全字段/无跳转）。
- **阶段五 §4.11：** 已标注 ADM-02 不实现、ADM-03 安全任务摘要；ADM-04/05/06 保持不实现。
- **契约/OpenAPI/Mock：** 已按 §6.6 同步；`/admin/demo/reset` 可执行路径已移除。
- **T-103b/验收条目：** 已记录“不实现 POST /admin/demo/reset、不产生数据变更”；保留原始条目与差异记录。
- **课程原型：** 继续补齐 A01–A06，不因 D-111 删除原型。

### 9.4 不可宣称的事项

- 不得宣称 F-21/§4.11 的“可重置演示数据”已完成。
- 不得宣称 D-110 的 demo reset/审计/锁/幂等已完成。
- 不得宣称 T-103b 的 `POST /admin/demo/reset` 已完成。
- 不得宣称 A02/A06 已实现。
- 不得宣称 A03/A04 会删除/重置任何数据。

---

## 10. 已确认事项与冻结状态

> 以下事项已由产品负责人确认，不再二次选择；本设计无待产品负责人确认的开放问题。

| 事项 | 已确认结论 | 文档落点 |
|---|---|---|
| D-111 与范围收窄 | 正式采用；最终编号 D-111；保留 F-21/D-110/T-103b 原始要求与差异记录 | §9 |
| A05 用户标识 | 不返回任何用户标识，不引入 `user_ref` | §4.5 |
| A05 错误摘要 | 后端按 `error_code` 白名单映射；禁止截断/透传原始异常、堆栈或模型响应 | §4.4 |
| A05 目标字段 | `target_type`/`target_id` 仅用于排障定位，不提供用户资料/材料/业务详情跳转 | §4.2、§4.6 |
| A05 分页 | 默认 `page=1/size=20`，`size` 上限 100；固定 `created_at DESC, id DESC`；非法参数 422 | §4.3 |
| 演示数据 | 接受真实空数据：A01 真实 0、A05 空列表；不引入模拟数据、重置或清理体系 | §1.3、§3.4、§5 |
| A03/A04 | 仅页面/确认交互，不调用重置 API、不修改数据、不写审计 | §5 |
| 数据库/迁移 | 0 新表、0 迁移；不建 `audit_logs` | §6.5 |

**结论：设计冻结无待确认事项、无阻塞问题。** 实现前置条件见 §11.1，属于工程准备与文档同步，不是产品决策。

---

## 11. 实施前置条件与完成定义

### 11.1 前置条件

1. D-111 正式记录回写（总纲 §9.1、Alpha 决策记录、需求注记、页面清单、阶段五）已完成；契约/OpenAPI/Mock 同步已完成。
2. 后端 A01/A05、管理员脚本与 M12 测试已按本冻结稿实现；前端 admin 页面与守卫已实现。
3. 管理员开通脚本可用，至少一个 admin 账号可登录（测试/部署环境按受控流程创建）。
4. 前端 `/admin` 布局、请求层、角色守卫已实现；登录页仍为既有 F01 范围。
5. 后端测试与前端构建环境可用；不要求真实 LLM。

### 11.2 完成定义（Definition of Done）

- A01/A05 API 实现并通过全部 A01/A05 验收用例。
- A05 字段级白名单测试通过；无任何敏感字段泄露。
- A03/A04 页面/弹窗实现；确认无请求、无数据变更、无虚假成功。
- 管理员脚本创建/提升 admin；普通用户无法访问 admin API。
- 现有用户端 JOB-01/02 及全量后端测试不回归。
- OpenAPI/Mock/契约与实现一致；无 `/admin/demo/reset` 可执行路径。
- 无新表/迁移；`alembic heads` 单头；数据库结构不变。
- 课程 A01–A06 原型补齐（独立交付项，不因实现收敛取消）。
- 文档回写：D-111、页面清单、契约、OpenAPI、Mock、前端方案。

---

## 附录 A：关键证据索引

| 主题 | 证据 |
|---|---|
| 现有 A01 契约 | `API_CONTRACT_V1.md:222-227`；`API_OPENAPI_V1.yaml:2203-2253` |
| 现有 A05 契约（需替换） | `API_OPENAPI_V1.yaml:2235-2253`（复用 `Job` schema） |
| AdminOverview schema | `API_OPENAPI_V1.yaml` `AdminOverview` |
| M11 JobQuery | `backend/app/modules/agent/queries.py:60-118` |
| M11 JobDTO | `backend/app/modules/agent/api.py:27-101` |
| Job 内容风险 | `backend/app/modules/agent/commitments.py:200` |
| Job 状态/任务/目标枚举 | `backend/app/db/checks.py:11-44`；`ENUM_DICTIONARY_V1.md:186-200` |
| Job 错误码 | `backend/app/modules/agent/llm.py:13-21,30-39`；`execution.py:31`；`jobs.py:31` |
| 权限守卫 | `backend/app/modules/identity/api.py:44-48` |
| 注册固定 user | `backend/app/modules/identity/service.py:42-50` |
| 会话状态检查 | `backend/app/modules/identity/service.py:104-116` |
| 密码哈希 | `backend/app/modules/identity/passwords.py` |
| 路由注册 | `backend/app/main.py:49-60` |
| 统一错误/500 | `backend/app/shared/errors.py`；`backend/app/shared/request_context.py:70-101` |
| 前端占位 | `frontend/src/router/index.ts`；`frontend/src/views/RouteShell.vue` |
| 当前 DB | revision `0013`；24 表；无 `audit_logs`/`comparison_*` |
| 历史决策 | `RentMate 项目总纲与设计基线_V1.0.md:449,460,467`；`RentMate Alpha 基线决策记录_2026-11-26.md:255-262` |
| F-21/§4.11 | `RentMate_需求分析文档_V1.0_修订稿.md:94,787-801,1311` |
| 页面清单 | `RentMate 页面清单与页面关系分析.md:71-76` |

## 附录 B：文档自检

- 本文件只做设计与文档整理；未修改代码、测试、数据库或 Git；本轮唯一修改文件为本文件。
- 已核对：A01 现有字段可复用；A05 现有 `Job` schema 含 `result_summary`/`error_message`，必须替换；M11 状态为六值；错误码来源已列出。
- 已明确：A03/A04 无后端 API、无数据修改、无审计；A02/A06 仅原型/设计。
- 已明确：管理员权限后端校验；管理员脚本；非 admin 404；不开放注册选 role。
- 已明确：M11/M12 边界；M12 只调用 `agent.admin_queries`；不改用户级查询。
- 已明确：0 新表/0 迁移；不建 `audit_logs`；不影响用户端。
- 已明确：F-21/D-110/T-103b 的差异与 D-111 正式文本；不宣称旧验收完成。
- 已明确：A05 不返回用户标识、不引入 `user_ref`；`error_summary` 仅后端白名单映射；`target_type/target_id` 仅排障、不跳转。
- 已明确：A05 分页默认值/上限、固定稳定排序、非法参数 422。
- 已确认：D-111 最终编号并已同步正式文档；A05 无用户标识；接受真实空数据；§10 无待确认项、无阻塞冻结问题。
- 本文件为设计冻结生效稿；D-111 已同步；不替代正式决策记录。
