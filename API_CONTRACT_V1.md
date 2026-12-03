# RentMate API Contract v1

> 版本：v1（2026-11-26）｜状态：**P0 已冻结**
> 依据：阶段五 §4（45 端点）、阶段四（29 表）、需求 V1.2、页面清单 33 页、D-103～D-105、A1–A6。
> 配套：[ENUM_DICTIONARY_V1.md](ENUM_DICTIONARY_V1.md)、[ERROR_CODE_V1.md](ERROR_CODE_V1.md)、[API_OPENAPI_V1.yaml](API_OPENAPI_V1.yaml)、`mock/fixtures/`。
> 本文件**不改变任何业务规则**；与阶段五冲突处以本文件为准（字段级细化），与阶段四冲突处以阶段四为准。

---

## 0. 范围与统计

| 项 | 数量 |
|---|---:|
| 接口总数 | **80** |
| 阶段五已有（含 11-26 增补的 recheck） | **72** |
| 为实现既有 P0 功能补充 | **3**（MAT-09、MAT-10、CMP-06） |
| P1 暂缓（仍保留定义） | **1**（CMP-10 摘要） |
| 本期不实现（A2／D-103） | **3**（AUTH-05、ADM-04、ADM-05） |
| 本期不实现（随 A06，D-103） | **1**（ADM-06 审计） |
| **OpenAPI 覆盖的 operation 数** | **75**（= 80 − P1 1 − 不实现 4） |

---

## 1. 通用约定

### 1.1 基址与认证

- 基址：`/api/v1`
- 认证：**单会话令牌 + HttpOnly Cookie**（A2）。响应 Set-Cookie；客户端不读取令牌。
- CSRF：写请求必须带 `X-CSRF-Token` 头，值取自非 HttpOnly 的 `csrf_token` Cookie（双提交）。
- 幂等：手动触发类端点必须带 `Idempotency-Key`（见 §1.6）。
- 归属：服务端沿 `user → plan → resource` 校验，越权一律 `404 OVERREACH`，不接受请求中的 `user_id`。

### 1.2 通用格式

| 类型 | 格式 | 示例 |
|---|---|---|
| ID | UUID v4 字符串 | `"8f14e45f-ceea-4c1e-9c3a-1b2d3e4f5a6b"` |
| 时间 | ISO 8601 带时区偏移（服务端 UTC 存储，输出 +08:00） | `"2026-11-26T13:34:00+08:00"` |
| 金额 | number，最多 4 位小数，单位「元」 | `4500`、`4500.5` |
| 面积 | number，2 位小数，单位「㎡」 | `68.5` |
| 布尔 | `true` / `false` | — |
| 枚举 | 下划线小写码值（见 ENUM_DICTIONARY_V1） | `"recheck"` |
| 长文本 | string，最大 20 000 字符；超长截断并在 `truncated: true` 标记 | — |
| 文件 | 不内联；返回 `material_id` + `download_url` | `"/api/v1/materials/{id}/content"` |
| 空值 | 可空字段返回 `null`，**不省略键** | — |

### 1.3 分页

```json
{ "items": [], "page": 1, "size": 20, "total": 37 }
```
`?page`（默认 1）`&size`（默认 20，上限 100）；非法值 → 422。

### 1.4 认证与会话时序

```
POST /auth/login → 200 + Set-Cookie(session, csrf_token)
登录失败      → 401 AUTH_REQUIRED（邮箱或密码不正确；不区分哪种错误）
后续请求      → Cookie 自动携带；写请求附 X-CSRF-Token
POST /auth/logout → 204；服务端置 revoked_at
会话失效      → 401 AUTH_EXPIRED
```
> **不实现** `POST /auth/refresh`（A2）。会话绝对有效期与闲置续期阈值由服务端配置，不写入契约；客户端只处理 `AUTH_EXPIRED`。此项不阻塞冻结。

### 1.5 文件上传

`multipart/form-data`，字段 `file`；或 JSON `{"content_text": "..."}`（纯文本粘贴）。
白名单：`.txt/.md/.pdf/.docx/.png/.jpg/.jpeg`；上限 `MAX_UPLOAD_MB`（默认 20）；服务端校验 magic bytes；文件名安全化后落盘。

### 1.6 幂等

| 端点类型 | 规则 |
|---|---|
| 手动触发且异步受理（`/extract`、`/organize`、`/verifications`） | `Idempotency-Key` **必填**。首次 `202`，重复提交 `200`；正文都含 `replayed` |
| 手动触发且同步完成（`/generate`） | 同样必填。首次与重复都是 `200`（阶段五规定同步返回结果），正文含 `replayed` |
| 自动触发（上传材料、沟通新版本） | 服务端 `enqueue_key` 保证；客户端无需带头 |
| 状态处置（confirm/exclude/recheck/resolve/dispose） | 同 action 重复 → `200` 幂等；改 action 或终态后改 → `409 STATE_ILLEGAL` |
| `dispose` 的 archive 二段式确认 | 第一次 confirmed 不同值返回 `409 STATE_ILLEGAL`，不算成功、零写入；第二次必须带 `confirm_replace=true` + `expected_item_version`，成功后才 `200`。成功后同一请求重复提交仍 `200`；历史轮即使同 action 也 `409` |

---

## 2. 接口总表

> 状态：`已有`＝阶段五已定义；`补充`＝为既有 P0 功能补齐；`不实现`＝本期不做；`待确认`＝需业务裁定。

### 2.1 认证（AUTH）

| ID | 方法 路径 | 说明 | 权限 | 页面/场景 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-AUTH-01 | POST `/auth/register` | 注册并建立会话 | 公开 | F02 | 阶段五 §4.2 + D-105 | 已有 |
| API-AUTH-02 | POST `/auth/login` | 登录 | 公开 | F01 | 阶段五 §4.2 | 已有 |
| API-AUTH-03 | POST `/auth/logout` | 退出（撤销会话） | 登录 | 全局页头 | 阶段五 §4.2 | 已有 |
| API-AUTH-04 | GET `/auth/me` | 当前用户与 CSRF 状态 | 登录 | 路由守卫 | 阶段五 §4.2 | 已有 |
| API-AUTH-05 | ~~POST `/auth/refresh`~~ | 刷新令牌 | — | — | A2 | **不实现** |

### 2.2 计划与需求（PLAN／REQ）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-PLAN-01 | GET `/plans` | 计划列表（含计数、演示标记） | 登录 | F04 | 阶段五 §4.3 | 已有 |
| API-PLAN-02 | POST `/plans` | 创建计划 | 登录 | F04 弹窗／F05 | 同上 | 已有 |
| API-PLAN-03 | GET `/plans/{plan_id}` | 计划详情 | 归属 | F06 | 同上 | 已有 |
| API-PLAN-04 | PATCH `/plans/{plan_id}` | 更新计划 | 归属 | F06 | 同上 | 已有 |
| API-REQ-01 | GET `/plans/{plan_id}/requirements` | 需求列表（仅支持 `status=active` 或 `status=shelved`；`deleted` 为软删终态，不通过列表查询） | 归属 | F06/F08 | 同上 | 已有 |
| API-REQ-02 | POST `/plans/{plan_id}/requirements` | 新增需求 | 归属 | F08 | 同上 | 已有 |
| API-REQ-03 | PATCH `/requirements/{rid}` | 修改／暂搁。结构化字段见 §4.12；暂搁改回生效 → 409 | 归属 | F08 | 同上 | 已有 |
| API-REQ-04 | DELETE `/requirements/{rid}` | 软删除。重复删除或已删除需求再修改 → 409 `STATE_ILLEGAL`；不存在/越权 → 404 | 归属 | F08 | 同上 | 已有 |

### 2.3 房源（PROP）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-PROP-01 | GET `/plans/{plan_id}/properties` | 房源列表（含计数；分页 page/size） | 归属 | F06 | 阶段五 §4.4 | 已有 |
| API-PROP-02 | POST `/plans/{plan_id}/properties` | 添加房源 | 归属 | F07 | 同上 | 已有 |
| API-PROP-03 | GET `/properties/{pid}` | 房源详情 | 归属 | F11 | 同上 | 已有 |
| API-PROP-04 | PATCH `/properties/{pid}` | 更新（含四态） | 归属 | F11 页头 | 同上 | 已有 |
| API-PROP-05 | GET `/properties/{pid}/overview` | 档案总览（分区计数＋徽标汇总） | 归属 | F12 | 阶段五 §4.5 | 已有 |

### 2.4 材料（MAT）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-MAT-01 | GET `/properties/{pid}/materials` | 当前房源的引用材料（分页 page/size） | 归属 | F17 | 阶段五 §4.4 | 已有 |
| API-MAT-02 | POST `/properties/{pid}/materials` | 上传／粘贴材料（自动入队提取） | 归属 | F17 | 同上 | 已有 |
| API-MAT-03 | GET `/materials/{mid}` | 材料详情（解析/任务状态） | 归属 | F17 | 同上 | 已有 |
| API-MAT-04 | GET `/materials/{mid}/content` | 鉴权下载原文/文件 | 归属 | F18 | 同上 | 已有 |
| API-MAT-05 | GET `/materials/{mid}/impact` | 删除影响预览 | 归属 | F19 | 阶段五 §4.4（预查） | 已有 |
| API-MAT-06 | DELETE `/materials/{mid}` | 墓碑删除＋入队清理 | 归属 | F17/F19 | 同上 | 已有 |
| API-MAT-07 | POST `/materials/{mid}/extract` | 手动重新提取。可选 body `{property_id: uuid}`；多房源未指定时 422，指定须为同计划 active property link | 归属 | F17 | 同上 | 已有 |
| API-MAT-08 | GET `/materials/{mid}/claims` | 本轮/历史提取候选 | 归属 | F13 | 同上 | 已有 |
| **API-MAT-09** | POST `/materials/{mid}/links` | 建立引用。目标六类型见 ENUM；目标须存在且与材料同计划，否则 `404 OVERREACH` | 归属 | F21/F23 附件 | 阶段五 §3.4 | **补充** |
| **API-MAT-10** | DELETE `/materials/{mid}/links/{target_type}/{target_id}` | 解除引用（不改材料本体）。`target_type` 与建立引用相同 | 归属 | 接口保留，本期页面无按钮 | 需求 §3.4 | **补充** |

### 2.5 信息项、历史与冲突（ITEM／DIFF）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-ITEM-01 | GET `/properties/{pid}/items` | 档案分区（可按状态/类别过滤） | 归属 | F12 | 阶段五 §4.5 | 已有 |
| API-ITEM-02 | POST `/properties/{pid}/items` | 手动录入（待确认） | 归属 | F16 | 同上 | 已有 |
| API-ITEM-03 | GET `/items/{iid}` | 信息项详情（值/基线/来源/历史摘要） | 归属 | F12/F15 | 同上 | 已有 |
| API-ITEM-04 | POST `/items/{iid}/confirm` | 确认／修改后确认 | 归属 | F13 | 同上 | 已有 |
| API-ITEM-05 | POST `/items/{iid}/exclude` | 排除 | 归属 | F13 | 同上 | 已有 |
| API-ITEM-06 | POST `/items/{iid}/restore` | 恢复 | 归属 | F12 | 同上 | 已有 |
| **API-ITEM-07** | POST `/items/{iid}/recheck` | 待复核四出口处置 | 归属 | F12 | D-104、阶段五 §4.5 | 已有（11-26 增补） |
| API-ITEM-08 | GET `/items/{iid}/history` | 变更历史（追加式） | 归属 | F15 | 阶段五 §4.5 | 已有 |
| API-ITEM-09 | GET `/items/{iid}/differences` | 差异列表（含已处理） | 归属 | F14 | 同上 | 已有 |
| API-DIFF-01 | POST `/differences/{did}/resolve` | 差异四出口裁决 | 归属 | F14 | 同上 | 已有 |

### 2.6 看房（VIEW）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-VIEW-01 | GET `/properties/{pid}/viewings` | 看房列表 | 归属 | F20/F21 | 阶段五 §4.6 | 已有 |
| API-VIEW-02 | POST `/properties/{pid}/viewings` | 发起看房（生成清单） | 归属 | F21 | 同上 | 已有 |
| API-VIEW-03 | GET `/viewings/{vid}` | 看房详情（含清单、观察） | 归属 | F21 | 同上 | 已有 |
| API-VIEW-04 | PATCH `/viewings/{vid}` | 更新备注与清单 | 归属 | F21 | 同上 | 已有 |
| API-VIEW-05 | POST `/viewings/{vid}/observations` | 追加文字观察 | 归属 | F21 | 同上 | 已有 |
| API-VIEW-06 | POST `/viewings/{vid}/organize` | 触发观察整理（手动） | 归属 | F21 | 同上 | 已有 |
| API-VIEW-07 | GET `/viewings/{vid}/claims` | 整理出的候选条目。默认当前轮；`disposition`/`job_id`/`include_history` 可选，历史轮只读 | 归属 | F21 | 同上 | 已有 |

### 2.7 沟通与条目（COMM／CLAIM）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-COMM-01 | GET `/properties/{pid}/communications` | 沟通列表（分页 page/size） | 归属 | F22/F23 | 阶段五 §4.7 | 已有 |
| API-COMM-02 | POST `/properties/{pid}/communications` | 新建沟通（自动入队提取） | 归属 | F22 | 同上 | 已有 |
| API-COMM-03 | GET `/communications/{cid}` | 详情（当前版本＋历史＋附件＋条目） | 归属 | F23 | 同上 | 已有 |
| API-COMM-04 | POST `/communications/{cid}/versions` | 修改/追加（生成新版本） | 归属 | F23 | 同上 | 已有 |
| API-COMM-05 | GET `/communications/{cid}/claims` | 条目列表。默认当前版本当前轮；`disposition`/`job_id`/`include_history`/`version_id` 可选，历史轮只读 | 归属 | F23 | 同上 | 已有 |
| API-CLAIM-01 | POST `/claims/{clid}/dispose` | 五档处置。archive 必须明确目标 Item 或新 Item 元数据；看房条目执行 `link_issue` 返回 422 | 归属 | F21/F23 | 同上 | 已有 |

### 2.8 问题（ISSUE）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-ISSUE-01 | GET `/properties/{pid}/issues` | 问题列表（按状态；分页 page/size） | 归属 | F26 | 阶段五 §4.8 | 已有 |
| API-ISSUE-02 | POST `/properties/{pid}/issues` | 创建问题 | 归属 | F26 | 同上 | 已有 |
| API-ISSUE-03 | GET `/issues/{iid}` | 问题详情＋依据＋日志 | 归属 | F27 | 同上 | 已有 |
| API-ISSUE-04 | PATCH `/issues/{iid}` | 更新状态。迁移见本节下段 | 归属 | F26/F27 | 同上 | 已有 |
| API-ISSUE-05 | POST `/issues/{iid}/logs` | 追加处理日志 | 归属 | F27 | 同上 | 已有 |
| API-ISSUE-06 | POST `/issues/{iid}/links` | 追加依据关联 | 归属 | F27 | 同上 | 已有 |

**问题状态迁移**（与 TC-ISS-01 一致）：两种终态都从 `tracking` 进入。允许从 `resolved` 重新打开为 `tracking`。不得把 `resolved` 直接改为 `closed_unresolved`，该请求返回 `409 STATE_ILLEGAL`。两种终态都不改变信息项。

### 2.9 合同核对（VER）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-VER-01 | GET `/properties/{pid}/verifications` | 核对任务列表 | 归属 | F24/F25 | 阶段五 §4.9 | 已有 |
| API-VER-02 | POST `/properties/{pid}/verifications` | 发起核对（material_id 或上传） | 归属 | F24 | 同上 | 已有 |
| API-VER-03 | GET `/verifications/{vid}` | 任务＋十项（含资格条目与徽标） | 归属 | F25 | 同上 | 已有 |
| API-VER-04 | GET `/verification-items/{viid}` | 单项详情 | 归属 | F25 抽屉 | 同上 | 已有 |
| API-VER-05 | POST `/verification-items/{viid}/disposition` | 逐项处置 | 归属 | F25 | 同上 | 已有 |

### 2.10 比较（CMP）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-CMP-01 | GET `/plans/{plan_id}/comparisons` | 方案列表 | 归属 | F09 | 阶段五 §4.10 | 已有 |
| API-CMP-02 | POST `/plans/{plan_id}/comparisons` | 创建方案 | 归属 | F09 | 同上 | 已有 |
| API-CMP-03 | GET `/comparisons/{cid}` | 方案＋维度 | 归属 | F09 | 同上 | 已有 |
| API-CMP-04 | PATCH `/comparisons/{cid}` | 维度整体替换（含排序） | 归属 | F09 | 同上 | 已有 |
| API-CMP-05 | POST `/comparisons/{cid}/properties` | 加入房源 | 归属 | F09 | 同上 | 已有 |
| **API-CMP-06** | DELETE `/comparisons/{cid}/properties/{property_id}` | 移除房源 | 归属 | F09 | 阶段五「DELETE + body」改写 | **补充** |
| API-CMP-07 | POST `/comparisons/{cid}/generate` | 生成快照（同步） | 归属 | F09→F10 | 同上 | 已有 |
| API-CMP-08 | GET `/comparisons/{cid}/results` | 结果列表 | 归属 | F10 | 同上 | 已有 |
| API-CMP-09 | GET `/results/{rid}` | 结果详情（含 `stale`，A3） | 归属 | F10 | 同上 | 已有 |
| API-CMP-10 | POST `/results/{rid}/summarize` | 生成摘要（异步） | 归属 | F10 | 同上 | **P1 暂缓** |

### 2.11 任务与后台（JOB／ADM）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-JOB-01 | GET `/jobs/{job_id}` | 任务状态 | 归属 | 各宿主页 | 阶段五 §4.11 | 已有 |
| API-JOB-02 | GET `/jobs?target_type=&target_id=` | 目标相关任务 | 归属 | 各宿主页 | 同上 | 已有 |
| API-ADM-01 | GET `/admin/overview` | 聚合计数。材料分 `pending` 与 `failed`（解析失败+提取失败），无正文；`pending` 只计 `parse_status='pending'`，不含 `stored` 图片 | admin | A01 | 阶段五 §4.11 + D-103 | 已有 |
| API-ADM-02 | POST `/admin/demo/reset` | 重置演示数据 | admin | A03/A04 | 同上 | 已有 |
| API-ADM-03 | GET `/admin/jobs` | 任务监控列表 | admin | A05 | 同上 | 已有 |
| API-ADM-04 | GET `/admin/users` | 用户管理 | admin | A02 | D-103 | **不实现** |
| API-ADM-05 | PATCH `/admin/users/{id}` | 启停用户 | admin | A02 | D-103 | **不实现** |
| **API-ADM-06** | GET `/admin/audit` | 审计日志 | admin | A06 | 阶段五 §3.12 有服务无路由 | **不实现**（D-103，转 v1.1） |

### 2.12 待业务确认的接口

| 编号 | 事项 | 现状 |
|---|---|---|
| Q-API-1 | 材料「解除引用」是否需要在 F17 提供 UI | 需求 §3.4 要求入口；页面清单 F17 未列入。已按**需要**定义 API-MAT-10 |
| Q-API-2 | 需求暂搁后是否允许恢复 | **本期不支持**。不新增恢复接口。`PATCH` 把 `shelved` 改回 `active` → `409 STATE_ILLEGAL` |
| Q-API-3 | 审计查询接口（API-ADM-06） | 随 A06 转 v1.1，本期不实现 |

---

## 3. 通用 DTO 定义

> **派生字段**以 `_count`、`has_`、`_status`（聚合）后缀标注，不落库。存储枚举使用阶段四的码。动作码（处置、手填）与存储码分开，映射见 ENUM 与下表。

### 3.0 列名映射（接口名 → 阶段四列）

只列名称不同、含义相同的字段。服务层转换，不改表。

| 接口字段 | 阶段四列 |
|---|---|
| `Plan.city` / `Plan.area` | `target_city` / `target_area` |
| `Requirement.kind` / `content` | `constraint_type` / `description` |
| `Requirement.value_number` | `value_num` |
| `Property.source_url` | `source_link` |
| `Material.is_deleted` | 由 `deleted_at` 派生 |
| `Material.original_filename` | 展示名，对应 `title`；不是落盘键 |
| `Item.value_number` / `value_unit` | `value_num` / `unit` |
| `Item.baseline_value_number` | `baseline_value_num` |
| `Assertion.carrier_id` | 按 `source_type` 对应 `material_id`、`communication_version_id` 或 `viewing_observation_id` |
| `History.actor` | `actor_type`（含 `agent`） |
| `History.id` | `bigserial` 整数，不是 UUID |
| `Job.queued_at` | `created_at` |
| `Job.error_message` | `last_error` |

### 3.1 `UserDTO`
| 字段 | 类型 | 必填 | 可空 | 说明 |
|---|---|---|---|---|
| `id` | uuid | 是 | 否 | |
| `email` | string | 是 | 否 | 登录标识 |
| `display_name` | string | 是 | 否 | |
| `role` | enum | 是 | 否 | `user`/`admin` |
| `created_at` | datetime | 是 | 否 | |

### 3.2 `PlanDTO`
| 字段 | 类型 | 必填 | 可空 | 说明 |
|---|---|---|---|---|
| `id` / `name` | uuid / string | 是 | 否 | 名称 1–80 字 |
| `city` / `area` / `note` | string | 否 | 是 | 均可空 |
| `is_demo` | bool | 是 | 否 | 演示数据分区（F04） |
| `requirement_count` | int | 是 | 否 | 派生，仅 `active` |
| `property_count` | int | 是 | 否 | 派生 |
| `created_at` / `updated_at` | datetime | 是 | 否 | |

### 3.3 `RequirementDTO`
| 字段 | 类型 | 必填 | 可空 | 说明 |
|---|---|---|---|---|
| `id` / `plan_id` | uuid | 是 | 否 | |
| `name` | string | 是 | 否 | 1–80 字 |
| `content` | string | 否 | 是 | ≤2000；对应 `description` |
| `kind` | enum | 是 | 否 | `hard`/`preference`；对应 `constraint_type` |
| `dimension` | string | 创建必填 | 否 | 1–32 字。阶段四非空 |
| `unit` | string | 否 | 是 | 可空字符串，不设枚举 |
| `operator` | string | 否 | 是 | 可空字符串，不设枚举。无法解释时比较匹配为 `undetermined` |
| `value_number` | number | 否 | 是 | 对应 `value_num` |
| `value_text` | string | 否 | 是 | |
| `item_code` | string | 否 | 是 | 开放目录，未知代码不拒收 |
| `importance` | int | 否 | 是 | 1–3 |
| `status` | enum | 是 | 否 | `active`/`shelved`/`deleted`。`shelved`→`active` 本期返回 409 |
| `created_at` / `updated_at` | datetime | 是 | 否 | |

### 3.4 `PropertyDTO` / `PropertyOverviewDTO`
| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` / `plan_id` | uuid | 是 | |
| `name` | string | 是 | 识别名称 |
| `source_channel` / `source_url` | string | 否 | 识别信息，非业务事实 |
| `status` | enum | 是 | 四态，默认 `to_learn` |
| `material_count` / `pending_item_count` / `open_issue_count` | int | 是 | `PropertyDTO` 派生计数 |
| **Overview 额外** | | | |
| `sections.pending` / `.confirmed` / `.recheck` / `.excluded` | int | 是 | 四分区计数 |
| `badges.difference` / `.recheck` / `.source_unavailable` | int | 是 | 徽标汇总 |

### 3.5 `MaterialDTO`
| 字段 | 类型 | 必填 | 可空 | 说明 |
|---|---|---|---|---|
| `id` / `plan_id` | uuid | 是 | 否 | 材料属**计划** |
| `origin` | enum | 是 | 否 | `upload`/`communication`/`viewing`/`contract`/`other` |
| `material_type` | enum | 否 | 否 | `text`/`pdf`/`word`/`image`/`other`；后端始终返回，旧客户端可不依赖 |
| `original_filename` | string | 是 | 否 | 仅展示，不落盘 |
| `mime_type` | string | 是 | 否 | |
| `byte_size` | int | 是 | 否 | ≤ 20MB |
| `parse_status` | enum | 是 | 否 | `pending`/`parsed`/`parse_failed`/`extraction_failed`/`stored`；`stored` 表示图片等仅保存材料，不解析、不提取、无 AgentJob |
| `parse_error` | string | 否 | 是 | `stored` 时为 `null`；图片不把“无需解析”写成错误 |
| `is_deleted` | bool | 是 | 否 | 墓碑标记 |
| `latest_job` | `JobDTO` | 否 | 是 | 最近一次提取任务；`stored` 时为 `null` |
| `created_at` | datetime | 是 | 否 | |

### 3.6 `ItemDTO`（三维状态分别暴露）
| 字段 | 类型 | 必填 | 可空 | 说明 |
|---|---|---|---|---|
| `id` / `property_id` | uuid | 是 | 否 | |
| `item_code` | string | 否 | 是 | 开放目录。未知代码原样返回，不匹配到核对十项 |
| `name` / `category` | string | 是 | 否 | `category` 为自由字符串 |
| `nature` | string | 是 | 否 | 非空。不设五值闭集 |
| `value_type` | enum | 是 | 否 | `text`/`number`/`boolean`/`enum`；由值列派生，不是库列 |
| `value_text` / `value_unit` | string | 否 | 是 | |
| `value_number` | number | 否 | 是 | 4 位小数 |
| `condition_label` | string | 否 | 是 | 多条件兄弟项 |
| `group_id` | uuid | 否 | 是 | 事项组 |
| **`confirm_status`** | enum | 是 | 否 | `pending`/`confirmed`/`recheck`/`excluded` |
| **`has_open_difference`** | bool | 是 | 否 | 派生，非存储 |
| **`source_status`** | enum | 是 | 否 | `available`/`partial_deleted`/`unavailable` |
| `baseline_value_text` / `baseline_value_number` / `baseline_value_bool` / `baseline_value_unit` | 同值字段 | 否 | 是 | 仅 `confirmed`/`recheck` 有值 |
| `recheck_context` | object | 否 | 是 | **仅详情**。`confirm_status=recheck` 时给出基线、来源、修改前、修改后；否则 `null` |
| `assertion_count` | int | 是 | 否 | 来源条数 |
| `version` | int | 是 | 否 | 乐观锁 |
| `updated_at` | datetime | 是 | 否 | |

### 3.7 `AssertionDTO` / `HistoryDTO`
| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `Assertion.id` / `item_id` | uuid | 是 | |
| `source_type` | enum | 是 | `material`/`communication`/`viewing_observation`/`manual` |
| `carrier_id` | uuid | 否 | 载体 ID。沟通时为版本 id；`manual` 为空 |
| `excerpt` | string | 否 | 原文摘录；`source_status=deleted` 时为 null |
| `locator` | object | 否 | `{page, char_start, char_end}` |
| `source_status` | enum | 是 | `available`/`deleted` |
| `is_baseline` | bool | 是 | 是否当前基线来源 |
| `role` | enum | 差异断言必填 | `baseline`/`challenger`/`additional`。只在差异所含断言上必填；信息项详情里的断言可省略 |
| `History.id` | int | 是 | 阶段四 `bigserial`，不是 UUID |
| `History.item_id` | uuid | 是 | |
| `event_type` | enum | 是 | `created`/`confirmed`/`modified`/`recheck_entered`/`recheck_resolved`/`excluded`/`restored`/`difference_opened`/`difference_resolved`/`condition_split`/`source_deleted`/`source_revised` |
| `before_value` / `after_value` | object | 否 | 与摘录相同的键：`excerpt`、`value_text`、`value_number`、`value_bool`、`value_unit`。来源摘录被清空时，修改前内容写在这里 |
| `actor` | enum | 是 | `user`/`system`/`agent` |
| `created_at` | datetime | 是 | |

### 3.8 `DifferenceDTO`
| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` / `item_id` | uuid | 是 | |
| `status` | enum | 是 | `open`/`resolved` |
| `resolution_type` | enum | 否 | 存储码 `keep_baseline`/`adopt_new`/`split_conditions`；`open` 时为 null。动作码不出现在此字段 |
| `resolution_note` | string | 否 | |
| `assertions` | `AssertionDTO[]` | 是 | 每条必填 `role`：`baseline`/`challenger`/`additional` |
| `opened_at` / `resolved_at` | datetime | 是/否 | |

### 3.9 `ClaimDTO` / `ViewingDTO` / `CommunicationDTO`
| 字段 | 类型 | 说明 |
|---|---|---|
| `Claim.id` / `property_id` | uuid | |
| `claim_type` | enum | `condition`/`commitment`/`open_question` |
| `content` / `excerpt` / `content_modified` | string/bool | 用户修改后保留原文 |
| `disposition` | enum | 六值（见 ENUM §8） |
| `source_kind` + `source_id` | enum/uuid | `communication`（版本 id）或 `viewing_observation`（观察 id） |
| `resulting_item_id` / `resulting_issue_id` | uuid | 处置后回指 |
| `available_for_verification` | bool | 派生：`archived`+confirmed，或 `kept`+`commitment`；其他为 false（excluded 显示「档案信息待确认，无法对照」） |
| `target_item_code` / `target_item_name` / `condition_label` | string/null | Agent 对齐提示，不是已关联事项 |
| `agent_job_id` / `created_at` / `current_round` | uuid/datetime/bool | 所属提取轮次；`current_round=false` 为历史只读 |
| `Viewing.id` / `property_id` / `viewed_at` | uuid/datetime | |
| `Viewing.remark` | string/null | 看房记录备注；自由文本，不拆分为地点、参与人员、总体说明 |
| `checklist` | `ChecklistItem[]` | `{id,text,source_type,source_ref,checked,note,order}`。`source_type`：`requirement` / `confirmed_item` / `pending_item` / `difference_item`。后两者同属第三类。不为此新增接口 |
| `observations` | `{id,content,created_at}[]` | 只增不改 |
| `Communication.id` / `property_id` | uuid | 单个房源 |
| `occurred_at` / `counterparty` / `channel` / `content` | 多 | `channel`：`wechat`/`phone`/`offline`/`other` |
| `current_version` / `versions` | `{id,version_no,content,created_at}[]` | 版本不可变 |
| `attachments` | `MaterialDTO[]` | |

### 3.10 `IssueDTO` / `VerificationDTO`
| 字段 | 类型 | 说明 |
|---|---|---|
| `Issue.id` / `property_id` | uuid | |
| `title` / `description` | string | |
| `status` | enum | `tracking`/`resolved`/`closed_unresolved` |
| `links` | `{target_type,target_id,label}[]` | 依据。`target_type` 含 `extracted_claim`，不是 `claim` |
| `logs` | `{id,content,created_at}[]` | |
| `VerificationTask.id` / `property_id` / `material_id` | uuid | |
| `status` | enum | `processing`/`completed` |
| `items` | `VerificationItemDTO[10]` | **固定十项** |
| `VerificationItem.item_code` / `found` / `excerpt` / `locator` | 多 | |
| `text_match` | enum | `match`/`mismatch`/`undetermined`；`found=false` 时为 null |
| `archive_value` / `archive_item_id` | 多/uuid | 档案有效值快照 |
| `evidence` | `{role, claim_id?, excerpt?, label}[]` | D-100 三档 |
| `disposition` / `disposition_note` / `manual_excerpt` | enum/string | 存储只有 `pending`/`accepted`/`modified`/`ignored`。动作 `manual` 写入摘录后状态为 `modified` |
| `display_hint` | string | `found=false` 用「未检索到相关条款」；档案待确认或已排除用「档案信息待确认，无法对照」 |

### 3.11 `ComparisonDTO` / `ResultDTO`
| 字段 | 类型 | 说明 |
|---|---|---|
| `ComparisonPlan.id` / `plan_id` / `name` | uuid/string | |
| `dimensions` | `{name,item_code?,note?,source,sort_order}[]` | `source` 为 `default`/`custom`；`sort_order` 从 1 连续 |
| `property_ids` | uuid[] | 参与房源 |
| `Result.id` / `comparison_id` | uuid | |
| `created_at` | datetime | 快照生成时间 |
| `stale` | bool | **A3 派生**：任一输入 `updated_at > created_at` |
| `stale_reason` | string[] | `requirement_changed`/`item_changed`/`dimension_changed` |
| `columns` | `{property_id,property_name}[]` | |
| `rows` | `Row[]` | `{dimension, cells:[{property_id, info_status, match_status?, value, value_display, source_item_id?, source_status, evidence_count}]}` |
| `open_issue_count` | int | 未处理问题数（仅参考） |

### 3.12 `JobDTO` / `PageMeta`
| 字段 | 类型 | 说明 |
|---|---|---|
| `job.id` / `task_type` / `status` | uuid/enum/enum | |
| `target_type` / `target_id` | string/uuid | |
| `attempt` / `max_attempts` | int | 总执行次数语义（≤3） |
| `error_code` / `error_message` | string | 失败时 |
| `result_summary` | object | 如 `{created:3,rejected:1}` |
| `replayed` | bool | 幂等重放标记 |
| `queued_at`/`started_at`/`finished_at` | datetime | |
| `PageMeta` | `{page,size,total}` | |

---

## 4. 关键接口字段级定义（P0 高频 / 易错）

> 其余接口字段由 §3 的 DTO 与路径参数组合决定，OpenAPI 中已逐一给出。

### 4.1 API-AUTH-01 `POST /auth/register`
- 认证：公开；CSRF：不要求（无会话）
- Body：`{email:string(必填,email 格式), password:string(必填,≥8), display_name:string(必填,1–40)}`
- 200：`UserDTO` + `Set-Cookie(session, csrf_token)`
- 错误：`422 VALIDATION_FAILED`（含 `details:[{field:"email",issue:"duplicate"}]`）、`403 REGISTRATION_DISABLED`
- 校验：`users.email` 唯一（大小写不敏感）；密码 Argon2 哈希；注册即建独立数据空间

```json
// Request
{"email":"stella@example.com","password":"demo12345","display_name":"Stella"}
// 200
{"id":"6b1f0c9a-2f3e-4d5b-8a7c-1d2e3f4a5b6c","email":"stella@example.com","display_name":"Stella","role":"user","created_at":"2026-11-26T13:34:00+08:00"}
```

### 4.2 API-ITEM-01 `GET /properties/{pid}/items`
- Query：`confirm_status?`（四态）、`category?`、`page`、`size`
- 200：`{items: ItemDTO[], page, size, total}`，按 `category` 再按 `item_code` 排序；同 `group_id` 相邻但不折叠
- 错误：`404 OVERREACH`

### 4.3 API-ITEM-04 `POST /items/{iid}/confirm`
- Body：`{value?:{value_text?,value_number?,value_unit?}, version:int(必填)}`
- 200：`ItemDTO`（`confirm_status=confirmed`，写基线＋`InformationHistory(confirmed)`）
- 错误：`409 VERSION_CONFLICT`、`409 STATE_ILLEGAL`（非 `pending`；`recheck` 只能走 API-ITEM-07 四出口）、`404 OVERREACH`
- 校验：`value` 省略＝按候选原值确认；提供 `value`＝修改后确认（保留原始摘录）

### 4.4 API-ITEM-07 `POST /items/{iid}/recheck`（D-104）
- Body：`{outcome:"keep|adopt|split|uncertain", payload?:{value_text?,value_number?,value_bool?,value_unit?,condition_label?,note?,original?,sibling?}, version:int}`
- `split` 的 `original` 与 `sibling` 必填，各含用户已查看的值与 `condition_label`。缺则 `422`。不得只凭动作码自动确认未提交的内容。
- 200：`{items: ItemDTO[]}`。`keep`/`adopt`/`uncertain` 返回一条；`split` 返回原项与兄弟项，**两条 `confirm_status` 均为 `confirmed`**，待复核结束。
- 错误：`409 STATE_ILLEGAL`（当前不是 `recheck`）、`409 VERSION_CONFLICT`、`422`（`split` 缺已确认内容）
- 副作用：`keep`→回 confirmed、基线不变；`adopt`→更新基线；`uncertain`→**保持 recheck** 并开差异
- **处置前不得自动解除待复核**
- 详情 `GET /items/{iid}` 在 `recheck` 时带 `recheck_context`：`baseline`、`source{source_type,carrier_id}`、`before`、`after`。摘录已清空时，`before` 来自历史 `before_value`。不使用 `related_item_ids`。

### 4.5 API-DIFF-01 `POST /differences/{did}/resolve`
- Body：`{outcome:"keep|adopt|split|uncertain", note?, conditions?:[string], version:int}`。`version` 是当前信息项的乐观锁版本，取自 `ItemDTO.version`，不是差异记录上的字段。
- 存储：`keep`→`keep_baseline`，`adopt`→`adopt_new`，`split`→`split_conditions`，且 `status=resolved`。`uncertain` 保持 `open`，`resolution_type=null`。
- 200：`{difference:DifferenceDTO, item:ItemDTO, sibling_items?:ItemDTO[]}`
- 错误：`409 STATE_ILLEGAL`（已 resolved）、`422`（split 缺 conditions）

### 4.6 API-MAT-02 `POST /properties/{pid}/materials`
- Content-Type：`multipart/form-data`（`file`）或 `application/json`（`content_text`）
- 202：`{material: MaterialDTO, job: JobDTO|null}`；不可解析类型 `job=null`
- 错误：`413 PAYLOAD_TOO_LARGE`、`415 UNSUPPORTED_FORMAT`，正文均为统一错误结构；`404 OVERREACH`
- 校验：材料写入**计划**；可解析文本材料自动入队 `extract_material`；图片只存不解析，返回 `parse_status=stored`、`job=null`、`parse_error=null`，不产生 AgentJob；对图片调用 API-MAT-07 返回 `409 STATE_ILLEGAL`

### 4.7 API-MAT-05 `GET /materials/{mid}/impact`
- 200：`{material_id, links:[{target_type,target_id,label}], affected_items:{will_clear:int, will_keep:int}, will_clear_assertions:int}`
- required：`material_id`、`links`、`affected_items`、`will_clear_assertions`；`links` 无数据返回空数组，计数无数据返回 0。
- `label` 可空：property 目标可返回名称；其他目标可为 `null`，前端按 `target_type + target_id` 降级展示。不得由前端推断删除影响。
- 404：材料不存在或不属于当前用户返回 404（不暴露存在性）。
- 用途：F19 删除前告知“未确认候选值将被清除”；墓碑材料仍可查询，但 links/计数可能为空/0。
- 不在本接口返回逐项信息项/断言明细；F-08 若要求逐项明细，另行扩展，不与本契约最小字段捆绑。

### 4.8 API-VER-02 `POST /properties/{pid}/verifications`
- Header：`Idempotency-Key` **必填**
- Body：JSON `{material_id:uuid}`，或 `multipart/form-data` 字段 `file`（合同文件）
- 首次 `202`：`{verification_id, job_id, replayed:false}`；重复键 `200` 且 `replayed:true`。**同事务初始化 10 行**
- 逐项动作 `accept`/`modify`/`ignore`/`manual` 分别存为 `accepted`/`modified`/`ignored`/`modified`。`manual` 同时写入 `manual_excerpt`。
- `found=false` 时 `text_match=null`，提示「未检索到相关条款」。档案待确认或已排除时 `text_match=undetermined`，提示「档案信息待确认，无法对照」。
- 错误：`422`（`count!=10` 内部断言失败→`INTERNAL_ERROR`）、`409 STATE_ILLEGAL`（同材料已有未完成任务）

### 4.9 API-CMP-09 `GET /results/{rid}`（A3）
- 200：`ResultDTO`，其中 `stale` 与 `stale_reason[]` **读取时派生**：
  `requirements.updated_at`、参与房源 `information_items.updated_at`、`comparison_dimensions.updated_at` 任一 `> result.created_at` 即 `stale=true`
- 快照字段（`rows/columns/snapshot_version`）**永不因 stale 改变**

### 4.10 API-JOB-01 `GET /jobs/{job_id}`
- 200：`JobDTO`；`status∈{failed,needs_manual}` 时前端展示失败态与“手动录入”入口
- 前端轮询：2s 起、×1.5 退避、上限 15s，终态停止

### 4.11 API-ITEM-02 `POST /properties/{pid}/items`（手动创建信息项，本次补齐）

- 认证：登录用户；`pid` 必须属于当前用户，否则 404
- CSRF：`X-CSRF-Token` 必填
- Path：`pid`（uuid）
- Request Body（与 OpenAPI 的 `required: [name, category, nature, value_type]` 一致）

| 字段 | 类型 | 必填 | 可空 | 说明 |
|---|---|---|---|---|
| `name` | string | 是 | 否 | 非空 |
| `category` | string | 是 | 否 | 自由字符串；建议类别见枚举字典，不设闭集 |
| `nature` | string | 是 | 否 | **非空，长度 ≤ 32**（对应数据库 `varchar(32)`）；建议值见枚举字典，**不设封闭枚举** |
| `item_code` | string | 否 | 是 | 已知目录代码可传；未知代码原样返回，不匹配核对十项 |
| `value_type` | enum | 是 | 否 | `text` / `number` / `boolean` / `enum` |
| `value_text` | string | 否 | 是 | 与 `value_number` **至多填一个** |
| `value_number` | number | 否 | 是 | 最多 4 位小数；与 `value_text` 至多填一个 |
| `value_unit` | string | 否 | 是 | 单位，如「元/月」 |
| `condition_label` | string | 否 | 是 | 多条件兄弟项的适用条件 |

- **值列约束**：`value_text` 与 `value_number` 不可同时提供（对应数据库「值类型互斥」检查）。本接口**暂不开放** `value_bool` 与 `group_id`，与 OpenAPI 保持一致。
- 响应：`201` + 信息项 DTO；`confirm_status` 恒为 `pending`，无确认基线。
- 错误：`404 OVERREACH`（房源不属于当前用户）；`422 VALIDATION_FAILED`（必填缺失、`nature` 超长、两个值列同时提供）。
- 语义：手动录入与 Agent 候选共用同一信息项对象，同样必须经用户确认才具正式效力（D-93）；本接口不改变该规则。

---

### 4.12 API-REQ-03 `PATCH /requirements/{rid}`（结构化字段，D-108）

- Body 可写字段：`name`、`content`、`kind`、`importance`、`status`，以及 `dimension`、`unit`、`operator`、`value_number`、`value_text`、`item_code`。
- `dimension` 传入时不可为 `null`，长度 1–32；`unit` ≤16；`operator` ≤8；`value_text` ≤2000；`value_number` 为数值（按 4 位小数量化）；`item_code` ≤64。
- `unit`/`operator`/`value_text`/`value_number`/`item_code`/`content`/`importance` 可显式传 `null` 清空；`name`/`dimension`/`kind`/`status` 不可显式传 `null`。
- 需求模型没有 `value_bool` 列，本接口不引入该字段。
- 空 PATCH `{}` 不覆盖已存值；`status=shelved→active` 仍返回 409；已删除需求 PATCH 返回 409。
- 错误：`404 OVERREACH`、`422 VALIDATION_FAILED`、`409 STATE_ILLEGAL`。

### 4.13 API-VIEW-04 `PATCH /viewings/{vid}`（清单整份替换，D-109）

- Body：`{remark?: string|null, checklist?: ChecklistItem[]}`；`checklist` 为完整数组，服务端整体替换。
- 数组内省略的旧项视为删除；省略 `checklist` 字段表示清单不变；空数组清空清单。
- `ChecklistItem`：`id`（已有项保留原 ID；新项由客户端生成 UUID）、`text`、`source_type`（`requirement`/`confirmed_item`/`pending_item`/`difference_item`）、`source_ref?`、`checked`、`note?`、`order`。
- 服务端不按数组重排 `order`，不做局部合并；前端应提交完整、已归一化的数组。
- 错误：`404 OVERREACH`、`422 VALIDATION_FAILED`（清单结构非法/`checklist:null`）。

### 4.14 API-CLAIM-01 `POST /claims/{clid}/dispose`（archive 扩展）

请求按 `action` 区分：

- `archive`：`target_item_id` 与 `new_item` 二选一；`value` 必填且必须是 `{value_text|value_number|value_bool, value_unit?}` 三选一；`content` 可选；`confirm_replace` 默认 false；`expected_item_version` 仅在 `confirm_replace=true` 时必填。
- 其他 action：保留 `content`、`value`（旧语义）和 `issue_id`；携带 archive 专用字段返回 422。

`new_item` 字段：`item_code?`、`name`、`category`、`nature`、`value_type`（`text`/`number`/`boolean`/`enum`）、`unit?`、`condition_label?`、`group_id?`；`group_id` 非空时 `condition_label` 必填。`new_item.unit` 与 `value.value_unit` 同时存在时必须一致，否则 422。

校验和错误：

- `target_item_id`/`new_item` 同时或都缺失 → `422 VALIDATION_FAILED`
- `archive` 带 `issue_id`、其他 action 带 archive 字段 → `422 VALIDATION_FAILED`
- `confirm_replace=true` 但缺 `expected_item_version` → `422 VALIDATION_FAILED`
- `new_item` 带 `expected_item_version`/`confirm_replace` → `422 VALIDATION_FAILED`
- 目标不存在/跨用户/跨房源 → `404 OVERREACH`
- recheck/excluded/open difference → `409 STATE_ILLEGAL`
- confirmed 不同值未确认 → `409 STATE_ILLEGAL`，`details` 固定包含 `reason=confirm_replace_required`、`item_id`、`item_version`、`current_value`、`proposed_value`
- `expected_item_version` 过期 → `409 VERSION_CONFLICT`，`details` 固定包含 `expected_version`、`actual_version`
- 历史提取轮次只读 → `409 STATE_ILLEGAL`

成功响应仍为 `Claim`；不公开 `resulting_assertion_id`。`available_for_verification` 按 D-100 派生。

### 4.15 API-COMM-05 / API-VIEW-07 条目列表

- 默认只返回当前轮：沟通为当前版本对应的最新成功 `extract_commitments` Job；看房为最新成功 `organize_observation` Job。当前版本/轮次没有成功 Job 时返回空列表，不回退到旧轮。
- `disposition` 过滤六种处置状态；非法值 422。
- `include_history=true` 返回该来源全部轮次，按轮次倒序、`created_at DESC`；每项 `current_round=false/true` 标明是否可处置。
- 沟通额外支持 `version_id` 查看指定历史版本；`job_id` 可过滤到某一轮。
- 返回 `ClaimPage`：`items`、`total`、`current_job_id`（无当前轮为 null）。
- 历史轮只读；`POST /claims/{clid}/dispose` 对历史轮返回 409 `STATE_ILLEGAL`。
- 条目列表不写库；`available_for_verification` 仍按 D-100 派生，`current_round` 与 eligibility 是两个独立字段。

## 5. 完整示例

### 5.1 冲突中的档案（F12/F14）
```json
// GET /properties/{pid}/items?confirm_status=confirmed
{
  "items": [
    {
      "id": "a1b2c3d4-0000-4000-8000-000000000001",
      "property_id": "20000000-0000-4000-8000-000000000001",
      "item_code": "rent_amount", "name": "租金", "category": "费用", "nature": "费用信息",
      "value_type": "number", "value_number": 4500, "value_unit": "元/月",
      "condition_label": null, "group_id": null,
      "confirm_status": "confirmed",
      "has_open_difference": true,
      "source_status": "available",
      "baseline_value_number": 4500, "baseline_value_unit": "元/月",
      "assertion_count": 2, "version": 3,
      "updated_at": "2026-11-26T10:12:00+08:00"
    }
  ],
  "page": 1, "size": 20, "total": 1
}
```

### 5.2 差异详情（F14）
```json
{
  "id": "d1000000-0000-4000-8000-000000000001",
  "item_id": "30000000-0000-4000-8000-000000000001",
  "status": "open", "resolution_type": null, "resolution_note": null,
  "assertions": [
    {"id":"d2000000-0000-4000-8000-000000000001","role":"baseline","source_type":"material","carrier_id":"40000000-0000-4000-8000-000000000001","excerpt":"租金 4500 元/月","locator":{"page":1,"char_start":120,"char_end":136},"source_status":"available","is_baseline":true},
    {"id":"d2000000-0000-4000-8000-000000000002","role":"challenger","source_type":"communication","carrier_id":"81000000-0000-4000-8000-000000000002","excerpt":"中介说可以谈到 4200","locator":{"char_start":15,"char_end":31},"source_status":"available","is_baseline":false}
  ],
  "opened_at": "2026-11-26T10:20:00+08:00", "resolved_at": null
}
```

### 5.3 待复核详情（GET /items/{iid}，D-104）
```json
{
  "id": "30000000-0000-4000-8000-000000000003",
  "confirm_status": "recheck",
  "baseline_value_text": "非人为损坏由房东承担",
  "version": 4,
  "recheck_context": {
    "baseline": {"value_text": "非人为损坏由房东承担", "value_number": null, "value_bool": null, "value_unit": null},
    "source": {"source_type": "communication", "carrier_id": "81000000-0000-4000-8000-000000000002"},
    "before": {"excerpt": "非人为损坏由房东承担", "value_text": "非人为损坏由房东承担", "value_number": null, "value_bool": null, "value_unit": null},
    "after": {"excerpt": "所有损坏均由租客承担", "value_text": "所有损坏均由租客承担", "value_number": null, "value_bool": null, "value_unit": null}
  }
}
```

### 5.4 异步受理与任务查询

三种正文不同，不要互相套用。手动重新提取和观察整理的 `202` 是 `{job_id, replayed}`，没有 `verification_id`，也不是下面的材料上传结构。

材料上传 `POST /properties/{pid}/materials`，首次 `202`。不可解析类型的 `job` 为 `null`。字段以 `MaterialDTO`、`JobDTO` 为准：

```json
{
  "material": {"id": "40000000-0000-4000-8000-000000000001", "parse_status": "pending"},
  "job": {
    "id": "50000000-0000-4000-8000-000000000001",
    "task_type": "extract_material",
    "status": "queued",
    "replayed": false
  }
}
```

核对受理 `POST /properties/{pid}/verifications`，首次 `202`。同一 `Idempotency-Key` 再提交为 `200`，`replayed` 为 `true`，字段不变：

```json
{"verification_id": "a0000000-0000-4000-8000-000000000001", "job_id": "50000000-0000-4000-8000-000000000002", "replayed": false}
```

任务查询 `GET /jobs/{job_id}` 返回 `200` 的 `JobDTO`，不是错误包络。`status` 为 `failed` 或 `needs_manual` 时仍然是这一结构：

```json
{"id": "50000000-0000-4000-8000-000000000001", "task_type": "extract_material", "status": "failed", "attempt": 3, "max_attempts": 3, "replayed": false}
```

### 5.5 比较结果（含 stale，A3）
```json
{
  "id":"91000000-0000-4000-8000-000000000001","comparison_id":"90000000-0000-4000-8000-000000000001","created_at":"2026-11-26T09:00:00+08:00",
  "stale":true,"stale_reason":["item_changed"],
  "columns":[
    {"property_id":"20000000-0000-4000-8000-000000000001","property_name":"徐汇两室"},
    {"property_id":"20000000-0000-4000-8000-000000000002","property_name":"淮海路一室"}
  ],
  "rows":[{"dimension":{"name":"租金","source":"default","sort_order":1},
    "cells":[
      {"property_id":"20000000-0000-4000-8000-000000000001","info_status":"confirmed","match_status":"match","value":4500,"value_display":"4500 元/月","source_item_id":"30000000-0000-4000-8000-000000000001","source_status":"available","evidence_count":2},
      {"property_id":"20000000-0000-4000-8000-000000000002","info_status":"difference","match_status":"undetermined","value":null,"value_display":"—","source_item_id":"30000000-0000-4000-8000-000000000021","source_status":"available","evidence_count":2}
    ]}],
  "open_issue_count":1
}
```

### 5.6 错误响应
```json
{"code":"STATE_ILLEGAL","message":"该信息项不是待复核状态","details":{"current_status":"confirmed"},"request_id":"req_7f3a"}
```

### 5.7 archive 二段式确认

第一次请求（confirmed Item 值不同，`confirm_replace=false`）：

```json
{"action":"archive","target_item_id":"30000000-0000-4000-8000-000000000005","value":{"value_text":null,"value_number":4200,"value_bool":null,"value_unit":"元/月"},"confirm_replace":false}
```

返回 `409`：

```json
{"code":"STATE_ILLEGAL","message":"目标信息项已确认且值不同，确认后才能替换","details":{"reason":"confirm_replace_required","item_id":"30000000-0000-4000-8000-000000000005","item_version":3,"current_value":{"value_text":null,"value_number":4500,"value_bool":null,"value_unit":"元/月"},"proposed_value":{"value_text":null,"value_number":4200,"value_bool":null,"value_unit":"元/月"}},"request_id":"req_7f3a"}
```

用户确认后第二次请求：

```json
{"action":"archive","target_item_id":"30000000-0000-4000-8000-000000000005","value":{"value_text":null,"value_number":4200,"value_bool":null,"value_unit":"元/月"},"expected_item_version":3,"confirm_replace":true}
```

版本已变化时返回 `409 VERSION_CONFLICT`：

```json
{"code":"VERSION_CONFLICT","message":"内容已被修改，请刷新后重试","details":{"expected_version":3,"actual_version":4},"request_id":"req_7f3a"}
```

---

## 6. 与数据库的一致性核对

| 检查项 | 结论 |
|---|---|
| 表/字段来源 | 全部 DTO 字段均可映射到阶段四 29 表；派生存（`*_count`、`has_open_difference`、`source_status` 聚合、`stale`）不落库 |
| 三维状态 | `confirm_status`、`has_open_difference`、`source_status` **分别返回**，未合并为单枚举（符合 D-94） |
| 十项固定 | `verification_items` 恒 10 行，`item_code` 用固定十值，接口不提供增删项 |
| 材料归属 | 上传路径挂 `properties/{pid}`，服务端自动建立指向该房源的 property 引用并落库 `plan_id`，符合 D-98 与 D-107；前端不得对同一房源重复 MAT-09 |
| 墓碑 | `is_deleted=true` 后 `content` 返回 404；`impact` 仍可查（保留元数据） |
| 快照不可变 | `ResultDTO.rows` 只读；`PATCH` 不存在 |
| 未落库字段 | 无 |

**发现的不一致（不自行修改）**

| # | 问题 | 处理 |
|---|---|---|
| C-1 | 阶段五 §4.10 用 DELETE + body | 契约使用路径参数（API-CMP-06）。阶段五正文未在本轮改 |
| C-2 | 材料 link/unlink | 已定义。目标类型为阶段四六值；跨计划 `404 OVERREACH`。F17 按钮不在本期页面范围 |
| C-3 | `item_code` | 开放目录，原样读写。不得自动匹配核对十项 |

---

## 7. 已处理事项（沿用既有编号）

T-1、T-2 已确定，不阻塞冻结。T-1：会话绝对有效期与闲置续期阈值由服务端配置，客户端处理 `AUTH_EXPIRED`。T-2：比较保留五值，本期不主动返回 `not_applicable`。

| 编号 | 事项 | 本契约的处理 |
|---|---|---|
| 拆分 | 原项与兄弟项 | 用户提交前须确认两边内容；成功后两条均为 `confirmed` |
| 手填摘录 | 动作 `manual` | 存储为 `modified`，不新增枚举 |
| 暂搁恢复 | 本期不做 | `shelved`→`active` 返回 409 |
| 未知 `item_code` | 开放目录 | 原样读写；不自动配对十项 |
| Q-API-1 | 解除引用按钮 | 接口保留；本期页面不做 |
| Q-API-3 | 审计 | 本期不实现 |
| B2 | 前端页面组织 | 本契约只定义接口，不预设路由 |
| B3 | 测试方案 | 本契约附 `mock/fixtures/`（见 `_manifest.json`）供任一方案使用 |
