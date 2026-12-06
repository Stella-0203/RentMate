# RentMate API Contract v1

> 版本：v1（2026-11-26）｜状态：**P0 已冻结**
> 依据：阶段五 §4（45 端点）、阶段四（29 表）、需求 V1.2、页面清单 33 页、D-103～D-105、A1–A6。
> 配套：[ENUM_DICTIONARY_V1.md](ENUM_DICTIONARY_V1.md)、[ERROR_CODE_V1.md](ERROR_CODE_V1.md)、[API_OPENAPI_V1.yaml](API_OPENAPI_V1.yaml)、`mock/fixtures/`。
> 本文件**不改变任何业务规则**；与阶段五冲突处以本文件为准（字段级细化），与阶段四冲突处以阶段四为准。

---

## 0. 范围与统计

| 项 | 数量 |
|---|---:|
| 接口总数 | **83** |
| 阶段五已有（含 11-26 增补的 recheck） | **72** |
| 为实现既有 P0 功能补充 | **5**（MAT-09、MAT-10、CMP-06、VER-06、VER-07） |
| P1 暂缓（仍保留定义） | **1**（CMP-10 摘要） |
| 本期不实现（A2／D-103） | **3**（AUTH-05、ADM-04、ADM-05） |
| 本期不实现（随 A06，D-103） | **1**（ADM-06 审计） |
| **OpenAPI 覆盖的 operation 数** | **78**（= 83 − P1 1 − 不实现 4） |

---

## 1. 通用约定

### 1.1 基址与认证

- 基址：`/api/v1`
- 认证：**单会话令牌 + HttpOnly Cookie**（A2）。响应 Set-Cookie；客户端不读取令牌。
- CSRF：写请求必须带 `X-CSRF-Token` 头，值取自非 HttpOnly 的 `csrf_token` Cookie（双提交）。所有 POST/PUT/PATCH/DELETE 同时校验 `Origin`/`Referer` 白名单：Origin 优先；Origin 缺失时用 Referer 的来源回退；两者不一致、缺失或不在白名单均返回 `403 CSRF_INVALID`。登录/注册/登出同样执行来源校验；登录/注册不新增 CSRF 要求，登出保留原 Service 层 CSRF。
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

`multipart/form-data`，字段 `file`；或 JSON `{"content_text": "...", "original_filename": "可选展示名"}`（纯文本粘贴；名称最长 200，缺省 `paste.txt`）。
白名单：`.txt/.md/.pdf/.docx/.png/.jpg/.jpeg`；上限 `MAX_UPLOAD_MB`（默认 20）；服务端校验 magic bytes；文件名安全化后落盘。

### 1.6 幂等

| 端点类型 | 规则 |
|---|---|
| 手动触发且异步受理（`/extract`、`/organize`、`/verifications`） | `Idempotency-Key` **必填**。首次 `202`，重复提交 `200`；正文都含 `replayed` |
| 手动触发且同步完成（`/generate`） | 同样必填。首次与重复都是 `200`（阶段五规定同步返回结果），正文含 `replayed`；同一 Key 用于其他比较方案或并发冲突为 `409 STATE_ILLEGAL`（四种来源与重试规则见 §4.9.2） |
| 自动触发（上传材料、沟通新版本） | 服务端 `enqueue_key` 保证；客户端无需带头 |
| 状态处置（confirm/exclude/recheck/resolve/dispose） | 同 action 重复 → `200` 幂等；改 action 或终态后改 → `409 STATE_ILLEGAL` |
| 核对项处置（VER-05） | 核验项已处置或任务已完成后再提交 → `409 STATE_ILLEGAL`；不按同 action 幂等 |
| 核对档案关联（VER-06／VER-07） | 不要求 `Idempotency-Key`；同一目标重复 `POST`、已 unlinked 时重复 `DELETE` 均幂等 |
| `dispose` 的 archive 二段式确认 | 第一次 confirmed 不同值返回 `409 STATE_ILLEGAL`，不算成功、零写入；第二次必须带 `confirm_replace=true` + `expected_item_version`，成功后才 `200`。成功后同一请求重复提交仍 `200`；历史轮即使同 action 也 `409` |

### 1.7 事务与响应

- 请求使用请求级 `Session`；业务 service 不自行提交，事务由路由/事务所有者负责。
- 关键写路由（M01 注册/登录/登出、M04 上传/删除/重新提取/引用增删、M05 看房/观察/整理、M06 沟通创建/追加、M07 处置、M08 创建/重核/逐项处置/档案关联、M09 创建/状态/日志/链接）在构造 2xx 响应前通过 `commit_or_compensate` 提交；提交失败必须回滚并返回错误，不得返回假成功。
- 只读接口可以沿用依赖退出时提交；M10 `generate` 使用独立 REPEATABLE READ 事务并由路由显式提交。
- 未列入上述清单的 M02/M03 单表写入仍由请求依赖退出时提交；它们不产生本轮 W3 范围内的跨模块副作用。
- 存储文件在提交失败时按请求补偿删除；提交成功后清空补偿登记。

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
| API-MAT-08 | GET `/materials/{mid}/claims` | 该材料提取产生的候选信息项：返回该材料关联的全部信息项（Item，不是 Claim）及当前 `confirm_status`，不区分提取轮次；`200 {items: Item[]}`，无候选时为空数组 | 归属 | F13 | 同上 | 已有 |
| **API-MAT-09** | POST `/materials/{mid}/links` | 建立引用。公开目标为 `property/communication/viewing_record/viewing_observation/issue`；`verification_task` 仅由 M08 trusted link 内部创建，公开请求返回 `404 OVERREACH`。目标须存在且与材料同计划 | 归属 | F21/F23 附件 | 阶段五 §3.4 | **补充** |
| **API-MAT-10** | DELETE `/materials/{mid}/links/{target_type}/{target_id}` | 解除引用（不改材料本体）。公开目标与 MAT-09 相同；`verification_task` trusted link 不由公开 API 解除，返回 `404 OVERREACH` | 归属 | 接口保留，本期页面无按钮 | 需求 §3.4 | **补充** |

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
| API-VIEW-06 | POST `/viewings/{vid}/organize` | 触发观察整理（手动）；Idempotency-Key 作用域为 viewing | 归属 | F21 | 同上 | 已有 |
| API-VIEW-07 | GET `/viewings/{vid}/claims` | 整理出的候选条目。默认当前轮；`disposition`/`job_id`/`include_history` 可选，历史轮只读 | 归属 | F21 | 同上 | 已有 |

### 2.7 沟通与条目（COMM／CLAIM）

| ID | 方法 路径 | 说明 | 权限 | 页面 | 来源 | 状态 |
|---|---|---|---|---|---|---|
| API-COMM-01 | GET `/properties/{pid}/communications` | 沟通列表（分页 page/size） | 归属 | F22/F23 | 阶段五 §4.7 | 已有 |
| API-COMM-02 | POST `/properties/{pid}/communications` | 新建沟通（自动入队提取） | 归属 | F22 | 同上 | 已有 |
| API-COMM-03 | GET `/communications/{cid}` | 详情（当前版本＋历史＋附件＋条目） | 归属 | F23 | 同上 | 已有 |
| API-COMM-04 | POST `/communications/{cid}/versions` | 修改/追加：生成新版本并自动入队提取。`201` 返回**新版本对象** `{id, version_no, content, created_at}`（OpenAPI `CommunicationVersion`；阶段五 §3.6 `appendOrEdit → 新 VersionDTO`），不是完整 `Communication` | 归属 | F23 | 同上 | 已有 |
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
| API-VER-02 | POST `/properties/{pid}/verifications` | 发起核对（`material_id`；合同文件上传为后续能力） | 归属 | F24 | 同上 + D-M08-9 | 已有 |
| API-VER-03 | GET `/verifications/{vid}` | 任务＋十项＋任务级未关联 Claim | 归属 | F25 | 同上 | 已有 |
| API-VER-04 | GET `/verification-items/{viid}` | 单项详情 | 归属 | F25 抽屉 | 同上 | 已有 |
| API-VER-05 | POST `/verification-items/{viid}/disposition` | 逐项处置 | 归属 | F25 | 同上 | 已有 |
| **API-VER-06** | POST `/verification-items/{viid}/archive-link` | 首次或更换档案项关联（D-M08-1 A+C） | 归属 | F25 | M08 技术设计 | **补充** |
| **API-VER-07** | DELETE `/verification-items/{viid}/archive-link` | 清除档案项关联 | 归属 | F25 | M08 技术设计 | **补充** |
| **API-VER-08** | POST `/verifications/{vid}/recheck` | 用户主动重核：关闭旧 task，创建新 task/快照/Job | 归属 | F25 | M08 方案 B | **补充** |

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
| API-ADM-01 | GET `/admin/overview` | 聚合计数。材料分 `pending` 与 `failed`（解析失败+提取失败），无正文；`pending` 只计 `parse_status='pending'`，不含 `stored` 图片；`pending/failed` 均排除 `deleted_at` 墓碑。查询失败整体 500，不返回部分统计或伪造 0 | admin | A01 | 阶段五 §4.11 + D-103/D-111 | 已有 |
| API-ADM-02 | POST `/admin/demo/reset` | 真实重置演示数据 | admin | A03/A04 | 阶段五 §4.11 | **不实现**（D-111：A03/A04 仅前端交互，无重置 API） |
| API-ADM-03 | GET `/admin/jobs` | 安全任务监控列表：`status/task_type/page/size`；固定 `created_at DESC, id DESC`；响应为 `AdminJobSummary`/`AdminJobPage`，不含 `payload`/`result_json`/`result_summary`/`last_error`/`error_message`/用户标识；无详情/取消/重试 | admin | A05 | 阶段五 §4.11 + D-111 | 已有 |
| API-ADM-04 | GET `/admin/users` | 用户管理 | admin | A02 | D-103 | **不实现** |
| API-ADM-05 | PATCH `/admin/users/{id}` | 启停用户 | admin | A02 | D-103 | **不实现** |
| **API-ADM-06** | GET `/admin/audit` | 审计日志 | admin | A06 | 阶段五 §3.12 有服务无路由 | **不实现**（D-103，转 v1.1） |

> **D-111（2026-12-04）**：ADM-02 不实现；A03/A04 仅保留前端页面与确认交互，不调用重置 API、不产生数据变更。ADM-03 使用独立 `AdminJobSummary`/`AdminJobPage`，不复用用户端 `Job` Schema；`error_summary` 由后端按 `error_code` 白名单映射，禁止透传原始异常；`target_type/target_id` 仅排障、不提供跳转；不返回任何用户标识。详见 `_review/M12_final_design_freeze.md`。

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
| `badges.difference` / `.recheck` / `.source_unavailable` | int | 是 | 徽标汇总。`difference` = 有 open difference 且非 excluded 的 item 数；`recheck` = recheck item 数；`source_unavailable` 当前按 **deleted assertion 行数** 统计（非 distinct item 数，已冻结为展示单位） |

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
| `current_version` / `versions` | `{id,version_no,content,created_at}[]` | 版本不可变。`POST /communications/{cid}/versions` 的 `201` 返回同一个版本对象 |
| `attachments` | `MaterialDTO[]` | |

### 3.10 `IssueDTO` / `VerificationDTO`
| 字段 | 类型 | 说明 |
|---|---|---|
| `Issue.id` / `property_id` | uuid | |
| `title` / `description` | string | |
| `status` | enum | `tracking`/`resolved`/`closed_unresolved` |
| `links` | `{target_type,target_id,label}[]` | 依据。`target_type` 含 `extracted_claim`，不是 `claim` |
| `logs` | `{id,content,created_at}[]` | |
| `VerificationTask.id` / `property_id` / `material_id` | uuid | `material_id` 对应 `contract_material_id` |
| `status` | enum | `processing`/`completed`/`closed`；completed 由 `completed_at`、closed 由 `closed_at` 派生，**不是** M11 Job 状态 |
| `closed_reason` | string/null | closed 时本期固定 `user_recheck`；其他状态为 null |
| `supersedes_task_id` | uuid/null | 新 task 单向指向被替代的旧 task；旧 task 为 null |
| `items` | `VerificationItemDTO[10]` | **固定十项**，按十项常量顺序 |
| `unlinked_claims` | `UnlinkedClaimDTO[]` | 任务级快照：D-100 中以 `communication_claim` 身份参与、但无精确十项 code 的 Claim；`archive` 身份由档案项承载。不复制到十项，不参与 `text_match`；无精确 code **不等于**语义不匹配 |
| `VerificationItem.item_code` | enum | 固定十值 |
| `found` / `excerpt` / `locator` | bool/string/object | `found=false` 时 `excerpt`、`locator` 为 null；`found=true` 时 `excerpt` 非空 |
| `archive_link_status` | enum | `linked`/`unlinked`；M08 独立关联状态，不等同于档案 `confirm_status` |
| `archive_item_id` | uuid/null | `unlinked` 时为 null |
| `archive_value` | string/null | **档案有效值的展示字符串，不是 `excerpt`**。`unlinked` 或 linked+pending/excluded 时为 null；recheck 用基线值；不替代来源原文 |
| `evidence` | `{role, claim_id?, excerpt?, label?}[]` | `role` 仅 `archive`/`communication_claim`。`archive` 仅在 linked+confirmed/recheck 出现，`excerpt` 为 null；`communication_claim` 仅精确 code 的 Claim，必须带单方陈述 label；**不产出 `excluded`** |
| `text_match` | enum/null | **`found=false` 优先 → null（即使 linked+pending/excluded）**；否则 unlinked → null；linked+pending/excluded 为 `undetermined`；linked+confirmed/recheck 为字面 `match`/`mismatch`；无可比较摘录时 `undetermined` |
| `disposition` / `disposition_note` / `manual_excerpt` | enum/string | 存储只有 `pending`/`accepted`/`modified`/`ignored`。动作 `manual` 写入摘录后状态为 `modified`；原始 `excerpt` 不被覆盖 |
| `display_hint` | string/null | 优先级：linked+pending/excluded →「档案信息待确认，无法对照」；`found=false` →「未检索到相关条款」；unlinked 且 `found=true` →「未关联档案信息」；否则 null |
| `UnlinkedClaimDTO` | object | `claim_id`、`claim_type`、`content`、`excerpt`、`target_item_code?`、`target_item_name?`、`condition_label?`、`source_kind`、`source_id`、`participation`、`label`、`reason`；`reason` 固定 `no_exact_verification_item_code` |

### 3.11 `ComparisonDTO` / `ResultDTO`
| 字段 | 类型 | 说明 |
|---|---|---|
| `ComparisonPlan.id` / `plan_id` / `name` | uuid/string | |
| `dimensions` | `{name,item_code?,note?,source,sort_order}[]` | `source` 为 `default`/`custom`；`sort_order` 从 1 连续，顺序即数组顺序；`item_code`/`note` 可空但键恒在 |
| `property_ids` | uuid[] | 参与房源，顺序即加入顺序（CMP-02 按请求顺序，CMP-05 追加末尾），也是结果矩阵的列顺序 |
| `Result.id` / `comparison_id` | uuid | |
| `created_at` | datetime | 快照生成时间 |
| `stale` | bool | **A3 派生**，读取时计算、不落库；判定见 §4.9.4 |
| `stale_reason` | string[] | `requirement_changed`/`item_changed`/`dimension_changed`，固定顺序，返回全部命中项；未过期为 `[]`，键恒在 |
| `columns` | `{property_id,property_name}[]` | 生成时的房源快照；不随房源改名或方案后续变化 |
| `rows` | `Row[]` | `{dimension, condition_label, cells:[{property_id, info_status, match_status, value, value_display, source_item_id, source_status, evidence_count}]}`；可空字段返回 `null`，不省略键 |
| `open_issue_count` | int | 生成时参与房源的未处理（tracking）问题总数；仅参考，变化不触发 stale |
| `ResultSummary`（CMP-08 列表项） | object | `{id, created_at, stale, stale_reason}`；不含 `columns/rows` |

**P-2 多条件/多值：** `Row.condition_label` 可空；同一维度按条件生成多行。ResultCell 不暴露 M04 原始 `confirm_status`，信息状态仍为五值。同一维度、同一条件命中多个非 excluded 信息项且无法确定唯一值时，cell 使用 `info_status=no_info`、`match_status=undetermined`，`value_display` 明确说明多候选/歧义，不任选一个；`condition_labels` 与全部候选值仅保存在快照内部，不新增公开 API 字段。只有恰好一个非 excluded 项时才允许正常展示并参与匹配。行按条件键划分；条件键用 M07 `normalize_text` 归一（去首尾空白、连续空白折叠为一个空格、casefold，**保留词语内部空格**），「含 物业费」与「含物业费」是两个条件键。不新增 Condition 实体，不用 `group_id` 跨房源对齐。

**P-1 默认维度：** CMP-02 创建方案时服务端写入 `rent_monthly`（租金）与 `deposit_amount`（押金）两项默认维度；`payment_terms` 是可选目录 code，不默认加入。

**P-3 不暴露 `confirm_status`：** ResultCell 不含 M04 原始 `confirm_status`，不新增第六个 `info_status`。M04 待复核（recheck）且有未决差异 → `difference`；无未决差异 → `pending`，`value_display` 为「待复核（参考值：…）」；两种情况 `match_status` 都是 `undetermined`。M04 的待复核与 M08 合同核验的重核无关。

**P-4 过期信号：** 已确认信息项的有效来源失效必须让相关结果过期；仅新增同值证据且来源状态不变则不过期。判定见 §4.9.4。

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

> Job 成功完成后 `error_code`/`error_message` 为 null；claim 重新领取或成功完成时清空上一次重试遗留的 `error_code`、`last_error`、`next_attempt_at` 与失效的 `finished_at`。失败中的 Job 保留当前失败信息。

### 3.13 `AdminJobSummary` / `AdminJobPage`（D-111）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | uuid | Job ID |
| `task_type` | string | 现有七种任务类型 |
| `status` | string | 现有六种 Job 状态 |
| `target_type` / `target_id` | string/uuid | 仅排障定位；不提供用户资料/材料/业务详情跳转 |
| `attempt` / `max_attempts` | int | 总执行次数语义 |
| `error_code` | string/null | 机器错误码；不返回 `last_error` |
| `error_summary` | string/null | 后端按 `error_code` 白名单映射的固定安全摘要；未知码为“任务失败” |
| `queued_at`/`started_at`/`finished_at` | datetime | +08:00 |
| `AdminJobPage` | `{items: AdminJobSummary[], page, size, total}` | `page` 默认 1；`size` 默认 20，上限 100 |

> 不返回 `payload`/`result_json`/`result_summary`/`last_error`/`error_message`/堆栈/模型原始响应/用户标识；不提供详情、取消、重试。
>
> `AdminJobPage.total` 与 `items` 是两次独立读（COUNT + page），并发写时允许 `total != len(items)`；这是监控展示语义，不提供强一致分页。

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
- Content-Type：`multipart/form-data`（`file`）或 `application/json`（`content_text`，可选 `original_filename` 作为展示名；缺省 `paste.txt`，最长 200）
- 202：`{material: MaterialDTO, job: JobDTO|null}`；不可解析类型 `job=null`
- 错误：`413 PAYLOAD_TOO_LARGE`、`415 UNSUPPORTED_FORMAT`，正文均为统一错误结构；`404 OVERREACH`
- 校验：材料写入**计划**；可解析文本材料自动入队 `extract_material`；图片只存不解析，返回 `parse_status=stored`、`job=null`、`parse_error=null`，不产生 AgentJob；对图片调用 API-MAT-07 返回 `409 STATE_ILLEGAL`

#### 4.6.1 API-MAT-07 `POST /materials/{mid}/extract`
- 前置：材料属于当前用户，且 `parse_status` 为 `parsed` 或 `extraction_failed`；`extraction_failed` 保留上一次成功的 `parsed_text`，成功后恢复 `parsed`。`parse_failed`/`pending`/`stored`（图片）返回 `409 STATE_ILLEGAL`。
- 同一材料已有 `queued`/`running` 的 `extract_material` Job → `409 STATE_ILLEGAL`；终态后可重新发起。服务端不会因同一材料再建第二个 active 提取 Job。
- Header `Idempotency-Key` 必填。同一 Key 且同一 material + 本次 property 参数 → `200 {job_id, replayed:true}`；同一 Key 用于其他 material 或 property → `422 VALIDATION_FAILED`（`details:[{field:"Idempotency-Key",issue:"mismatch"}]` 或 `property_id/mismatch`）。
- 首次受理 `202 {job_id, replayed:false}`；多房源材料未指定 `property_id` 时 422，指定值须为同计划 active property link。

### 4.7 API-MAT-05 `GET /materials/{mid}/impact`
- 200：`{material_id, links:[{target_type,target_id,label}], affected_items:{will_clear:int, will_keep:int}, will_clear_assertions:int}`
- required：`material_id`、`links`、`affected_items`、`will_clear_assertions`；`links` 无数据返回空数组，计数无数据返回 0。
- `label` 可空：property 目标可返回名称；其他目标可为 `null`，前端按 `target_type + target_id` 降级展示。不得由前端推断删除影响。
- 404：材料不存在或不属于当前用户返回 404（不暴露存在性）。
- 用途：F19 删除前告知“未确认候选值将被清除”；墓碑材料仍可查询，但 links/计数可能为空/0。
- 不在本接口返回逐项信息项/断言明细；F-08 若要求逐项明细，另行扩展，不与本契约最小字段捆绑。

### 4.8 API-VER-02 `POST /properties/{pid}/verifications`
- 认证：登录用户；`pid` 必须属于当前用户，否则 `404 OVERREACH`。CSRF：`X-CSRF-Token` 必填。
- Header：`Idempotency-Key` **必填**，长度 8–128；缺失或非法 → `422 VALIDATION_FAILED`。
- Body：**仅 JSON** `{material_id:uuid}`。本期不开放 `multipart/form-data` 合同文件上传（D-M08-9），OpenAPI 不列 `file`。
- 材料校验：必须属于当前用户、同计划、类型为 `text`/`pdf`/`word`、且已引用到该房源。材料已删除或不属于当前用户 → `404 OVERREACH`；跨计划、非合同类型、未引用 → `422 VALIDATION_FAILED`。
- 首次 `202`：`{verification_id, job_id, replayed:false}`；同一 `Idempotency-Key` 重复提交 `200` 且 `replayed:true`，返回同一任务与同一 Job，不产生第二次副作用。同一 Key 用于其他目标/参数 → `422 VALIDATION_FAILED`。
- **同事务**创建：1 个任务 + 10 个固定核验项 + 任务级 `unlinked_claims` 快照 + M04 `verification_task` 材料引用 + 1 个真实 M11 Job + 幂等锚点。任一步失败全部回滚。
- 十项初始值：`found=false`、`excerpt=null`、`locator=null`、`disposition=pending`。仅当档案中恰有一个 `item_code` 精确等于该核验项代码时自动 `linked`；零个或多个精确候选均为 `unlinked`，由用户通过 API-VER-06 显式选择。**不做名称/语义/模糊匹配**。
- `job_id` 是真实 M11 Job，受理时 `task_type=extract_contract_items`、`target_type=verification_task`，通常为 `queued`；即使 Agent 暂缓执行也不返回 `null`。M08 任务状态与 Job 状态相互独立：Job `succeeded` **不等于** M08 `completed`。
- 同材料已有未完成任务 → `409 STATE_ILLEGAL`（已存在任务及其 Job 保持不变）。
- `count!=10` 或十项 code 集合不等于固定十值 → `500 INTERNAL_ERROR`，事务回滚，不留下任务/核验项/Job/材料引用。
- 错误汇总：`404 OVERREACH`、`409 STATE_ILLEGAL`、`422 VALIDATION_FAILED`、`500 INTERNAL_ERROR`。

#### 4.8.1 API-VER-03 `GET /verifications/{vid}` / API-VER-04 `GET /verification-items/{viid}`
- 200：`VerificationTaskDTO` / `VerificationItemDTO`（字段见 §3.10）。任务详情固定返回 10 项；`unlinked_claims` 无数据时返回 `[]`，不返回 `null`。
- 读取只使用任务创建时的 M08 快照（档案值/状态、Claim 证据），不重新查询 M04/M07；后续 M04/M07 变化不改变既有任务。API-VER-06 关联/更换会更新该核验项自身的 M08 快照。
- `archive_value` 是档案有效值的展示字符串，**不是合同摘录 `excerpt`**；`evidence.archive.excerpt` 本期为 `null`，不得用 `archive_value` 冒充来源原文。
- `text_match`：`found=false` 优先为 `null`（即使 linked+pending/excluded）；否则 unlinked 为 `null`；linked 且档案 `pending`/`excluded` 时为 `undetermined`；linked 且档案 `confirmed`/`recheck` 时为字面 `match`/`mismatch`，无可比较摘录时为 `undetermined`。`match`/`mismatch` 只表示字面比较，不表示事实一致或合同有效。
- `display_hint` 按 §3.10 的固定优先级返回；前端不得自行改写正式文案。
- `status` 仅由 `completed_at` 派生，不把 M11 Job 的 `queued`/`running`/`succeeded`/`failed`/`needs_manual`/`cancelled` 映射为 M08 状态。
- 错误：`404 OVERREACH`（任务/核验项不存在或不属于当前用户）、`500 INTERNAL_ERROR`（十项数量或 code 集合异常）。

#### 4.8.2 API-VER-05 `POST /verification-items/{viid}/disposition`
- Body：`{action:"accept|modify|ignore|manual", excerpt?:string|null, note?:string|null}`；`action` 必填，其他字段可空。
- 存储映射：`accept`→`accepted`、`modify`→`modified`、`ignore`→`ignored`、`manual`→`modified`。`modify`/`manual` 写 `manual_excerpt`，原始 `excerpt` 不变；`manual_excerpt` 非空时作为字面比较的合同侧文本。
- `found=false` 时 `text_match=null`（优先于档案状态），提示「未检索到相关条款」；`unlinked` 时 `text_match=null`，提示「未关联档案信息」；linked 且档案 `pending`/`excluded` 时为 `undetermined`；linked 且档案 `confirmed`/`recheck` 时按有效摘录重算字面 `match`/`mismatch`。`found=false` 且 linked+pending/excluded 时，`text_match` 仍为 null，但 `display_hint` 按档案侧优先显示「档案信息待确认，无法对照」。
- 处置不改 `archive_item_id`、`archive_value` 快照或任务级 `unlinked_claims`。任务已完成/已关闭或核验项已处置 → `409 STATE_ILLEGAL`；未知 action → `422 VALIDATION_FAILED`。
- 处置后若十项全部非 `pending`，同事务自动置任务 `completed_at`；最后一项的响应仍是该 `VerificationItemDTO`，任务详情随后返回 `status=completed`。本期不提供独立“完成任务”路由。
- 错误：`404 OVERREACH`、`409 STATE_ILLEGAL`、`422 VALIDATION_FAILED`、`500 INTERNAL_ERROR`（十项数量/code 异常）。

#### 4.8.3 API-VER-06 `POST` / API-VER-07 `DELETE` `/verification-items/{viid}/archive-link`
- 认证：登录用户；归属链与 CSRF 同其他写接口。不要求 `Idempotency-Key`。
- `POST` Body：`{archive_item_id:uuid}`。目标档案项必须属于当前用户、与核验任务同房源；可为任意 `item_code`，不要求与十项 code 相同。不存在/跨用户/跨房源 → `404 OVERREACH`。
- 首次关联与更换使用同一 `POST`：写 `archive_link_status=linked`、`archive_item_id`、该档案项的 M08 快照，并重算 `archive_value`/`text_match`。同一目标重复提交幂等；不写 M04 表，不保留关联历史。
- `DELETE`：清空 `archive_link_status=unlinked`、`archive_item_id=null`、档案快照与 `text_match`；重复清除幂等。不写 M04 表，不保留历史。
- 两个动作都要求任务 `processing` 且核验项 `pending`，否则 `409 STATE_ILLEGAL`；任务已完成/已关闭或核验项已处置后不得改关联。
- 200：更新后的 `VerificationItemDTO`。`archive_value` 仍按 §3.10：unlinked 或 linked+pending/excluded 为 null；recheck 用基线值。
- 错误：`404 OVERREACH`、`409 STATE_ILLEGAL`、`422 VALIDATION_FAILED`（缺 `archive_item_id` 或字段非法）、`500 INTERNAL_ERROR`。

#### 4.8.4 API-VER-08 `POST /verifications/{vid}/recheck`
- 认证：登录用户；旧 task 必须属于当前用户。CSRF 必填；`Idempotency-Key` 必填。
- 旧 task 必须 `processing`（未 completed、未 closed），且其唯一合同 Job 为 `failed` 或 `cancelled`；queued/running/retry/succeeded 一律 `409 STATE_ILLEGAL`。Job 不存在或多个也不得重核（多个按内部异常处理）。
- 同一事务：关闭旧 task（`closed_at=now()`、`closed_reason=user_recheck`），创建新 task/十项/新快照/M04 trusted link/新 queued Job；新 task `supersedes_task_id=旧 task id`。旧 items/snapshots/Job 保留。
- 202：`{verification_id,job_id,replayed:false}`；同一重核 Key 重放 200，返回同一新 task/job。旧创建 Key 仍绑定旧 task，不得被解释为新重核。
- 旧 task closed 后只读：VER-05/06/07 均 409；VER-03/04 仍可读取历史。
- 错误：`404 OVERREACH`、`409 STATE_ILLEGAL`、`422 VALIDATION_FAILED`、`500 INTERNAL_ERROR`。

### 4.9 比较接口 API-CMP-01～09（含 A3 stale）

通用：登录用户；归属链 `user → plan → comparison → result`，不存在与不属于当前用户一律 `404 OVERREACH`。写接口（CMP-02/04/05/06/07）必须带 `X-CSRF-Token`，否则 `403 CSRF_INVALID`。校验失败为 `422 VALIDATION_FAILED`，`details:[{field,issue}]`；多余字段与类型非法由请求模型拒绝。CMP-01/CMP-08 不分页，返回全量。

#### 4.9.1 API-CMP-01～06 比较方案配置
- CMP-01 `GET /plans/{plan_id}/comparisons`：`{items: ComparisonPlan[]}`，按 `created_at DESC`。计划不存在或不属于当前用户 → `404 OVERREACH`。
- CMP-02 `POST /plans/{plan_id}/comparisons`：Body `{name:string(1–120), property_ids?:uuid[]}`，`201 ComparisonPlan`。
  - 服务端写入两项默认维度（P-1）：`租金/rent_monthly`、`押金/deposit_amount`，`source=default`，`sort_order` 为 1、2。
  - `name` 去首尾空白后不能为空（`name/required`）。`property_ids` 不得重复（`property_ids/duplicate`），且必须属于该计划；不存在、跨计划或属于他人都是 `property_ids/cross_plan`。
  - `property_ids` 是用户的显式选择：创建时不要求 ≥2 套，也不按房源状态过滤。
  - **`property_ids` 的请求顺序就是房源顺序，也是生成结果的列顺序。**
  - 无 `Idempotency-Key`；重复提交会创建新方案，前端需做按钮锁。
- CMP-03 `GET /comparisons/{cid}`：`ComparisonPlan`。
- CMP-04 `PATCH /comparisons/{cid}`：Body `{dimensions:[{name, item_code?, note?, source, sort_order}]}`，整体替换，`200 ComparisonPlan`。
  - 顺序**以数组为准**，服务端把 `sort_order` 归一为 1..n；请求里的 `sort_order` 必填且 ≥1，但不决定顺序。
  - `name` 去首尾空白后不能为空（`name/required`）且不得重复（`name/duplicate`）；`item_code` 最长 64。
  - `source=default` 时 `(name,item_code)` 必须等于两项默认维度之一，否则 `source/default_mismatch`；用户新增维度用 `source=custom`，`item_code` 可选。允许空数组（0 维度）。
  - 只有维度的 `name/item_code/note/source` 序列实际变化才写库，并更新 `comparison_plans.updated_at`（「维度已变化」的信号，见 §4.9.4）。原样重提不写、不更新时间；只有 `sort_order` 数值不同也不算变化。
- CMP-05 `POST /comparisons/{cid}/properties`：Body `{property_id:uuid}`，`200 ComparisonPlan`。
  - 房源不存在或不属于当前用户 → `404 OVERREACH`；属于其他计划 → `property_id/cross_plan`；已在方案中 → `property_id/duplicate`。
  - 新房源追加到末尾。不按房源状态过滤：「已放弃/已签约默认不进入新比较」由 F09 选择列表执行（M10 P0 设计结论），服务端接受显式加入。不更新 `comparison_plans.updated_at`。
- CMP-06 `DELETE /comparisons/{cid}/properties/{property_id}`：`204` 无正文。关联不存在（含重复 DELETE）→ `404 OVERREACH`。不更新 `comparison_plans.updated_at`。
- 并发：CMP-04/05/06 与 CMP-07 对同一方案共用一把事务级 advisory lock（等待上限 2s），再取方案行锁；等待超时 → `409 STATE_ILLEGAL`，重试即可。
- 不提供删除比较方案的接口；比较方案没有状态字段。

#### 4.9.2 API-CMP-07 `POST /comparisons/{cid}/generate`
- Header `Idempotency-Key` **必填**，去首尾空白后 8–128 字符；缺失或非法 → `422 VALIDATION_FAILED`（`details:[{field:"Idempotency-Key",issue:"required"|"invalid"}]`）。无 Body。
- 首次 `200`：`ResultDTO` 加顶层 `replayed:false`。同一 Key 再次请求 `200`，`replayed:true`，返回同一结果（`id` 相同），**输入已变化也不重算**；要得到新结果必须换新 Key。
- 幂等身份：`request_hash = sha256(用户 id, 比较方案 id)`，与 Key 一起落库。Key 的作用域是「用户 × Key」：同一 Key 只能用于同一用户的同一比较方案，用于其他比较方案 → `409 STATE_ILLEGAL`。
- 生成条件（只在首次生成时校验，重放不校验）：方案至少 2 套房源，否则 `422`（`property_ids/min_two`）。
- 读取范围：M02 生效需求（active）、M04 参与房源的非 excluded 信息项、M09 未处理问题数、M03 房源 id/名称/状态。M08 合同核验结果不参与比较。
- 事务：独立的 `REPEATABLE READ` 会话；先取方案的 advisory lock，再取方案行锁，然后读取全部输入并写入 `comparison_results`。由路由统一提交，任何失败整体回滚，不留下半条结果。
- 快照：`snapshot_version=1`，内容为 `version/requirements/dimensions/properties/rows/open_issue_count/input_state`；`input_fingerprint = sha256(canonical_json(input_state + dimensions))`。`stale_at/stale_reason` 两列本期不写。
- 不可变：结果生成后没有修改接口；换新 Key 生成是新增一行，旧结果内容不变。
- 错误汇总：`403 CSRF_INVALID`、`404 OVERREACH`、`409 STATE_ILLEGAL`、`422 VALIDATION_FAILED`、`500 INTERNAL_ERROR`（快照结构或上游数据不一致，事务回滚）。

`409 STATE_ILLEGAL` 有四种来源。响应码相同，只能靠 `message` 区分（文案以服务端为准）：

| # | 来源 | `message` | 调用方处理 |
|---|---|---|---|
| 1 | 锁等待超时：另一请求持有同一方案的锁超过 2s | 比较方案正在被其他请求修改，请稍后重试 | 稍后用同一个 Key 重试 |
| 2 | 同一 Key 已用于其他比较方案 | 幂等键已用于其他比较方案 | 换新 Key；原 Key 重试不会成功 |
| 3 | 同一 Key 的并发请求冲突：另一同 Key 请求先提交，本次事务读不到它、无法重放 | 比较结果正在生成，请使用同一幂等键重试 | 用同一个 Key 重试，得到 `replayed:true` |
| 4 | 比较配置写入与生成重叠：等待锁期间 CMP-04 已提交 | 比较方案正在被其他请求修改，请稍后重试 | 稍后用同一个 Key 重试 |

**调用方不应对所有 409 自动重试**：第 2 种必须换 Key，其余三种用同一个 Key 重试即可。本期不新增 `details.reason`。

#### 4.9.3 API-CMP-08 `GET /comparisons/{cid}/results` / API-CMP-09 `GET /results/{rid}`
- CMP-08：`{items:[{id, created_at, stale, stale_reason}]}`，按 `created_at DESC`；逐条计算 stale。
- CMP-09：`ResultDTO`。`columns/rows/open_issue_count` 来自生成时写入的快照，**永不因 stale 改变**；读取不重新查询 M04/M07/M08。
- 两个接口都只读，不写 `stale_at/stale_reason`。结果不存在或不属于当前用户 → `404 OVERREACH`。

#### 4.9.4 stale 判定（A3，读取时派生；P-4）
以 `result.created_at` 为基准，下表任一条件成立即 `stale=true`；`stale_reason` 按表中顺序返回全部命中的原因。

| `stale_reason` | 信号来源 | 命中条件 |
|---|---|---|
| `requirement_changed` | M02 生效需求 | 生效需求的 id 集合与快照不一致；或任一生效需求的 `updated_at` 晚于结果生成时间 |
| `item_changed` | M04 信息项 | 快照中任一**历史参与房源**的非 excluded 信息项数量与快照不一致；或这些信息项的最大 `updated_at` 晚于结果生成时间 |
| `dimension_changed` | 本方案维度配置 | `comparison_plans.updated_at` 晚于结果生成时间（仅 CMP-04 实际改变维度时更新） |

- 语义（P-4）：已确认信息项的有效来源被删除而失效 → 必须 stale；仅新增同值证据且 `source_status` 不变、有效值与状态不变 → 不 stale；新增证据改变了有效值、来源有效性或信息状态 → 必须 stale。差异开启/关闭由 M04 更新 `information_items.updated_at` 提供信号，M10 不做补偿。
- 不触发 stale：房源改名或改状态、方案的参与房源增减、未处理问题数变化、维度只改 `sort_order` 数值。历史快照保留当时的列名与列集合。

#### 4.9.5 单元格规则（P-2 / P-3）
- 行：每个维度至少一行。带 `item_code` 的维度按条件分行：无条件行在前，其余按条件键升序。条件键用 M07 `normalize_text` 归一（去首尾空白、连续空白折叠为一个空格、casefold，**保留词语内部空格**），「含 物业费」与「含物业费」是两个条件键。
- `info_status`（五值；不暴露 M04 `confirm_status`）：
  - 已确认且无未决差异 → `confirmed`；已确认且有未决差异 → `difference`
  - 待确认 → `pending`
  - M04 待复核（recheck）：有未决差异 → `difference`；无未决差异 → `pending`，`value_display` 为「待复核（参考值：…）」
  - 该房源在该条件下没有非 excluded 信息项 → `no_info`
  - `not_applicable` 保留，本期不产出
- 多候选（P-2）：同一维度、同一条件、同一房源下有多个非 excluded 信息项且无法确定唯一值时，只返回一个 cell：`info_status=no_info`、`match_status=undetermined`、`value=null`、`source_item_id=null`，`value_display` 为「同一条件下存在 N 个信息项，无法确定唯一来源」。全部候选值与来源只保存在快照内部，API 不返回，不任选其一。恰好一个信息项时才正常展示并参与匹配。
- `match_status`：只对 `confirmed` 的 cell 计算，且只看该维度对应的硬性需求（`item_code` 相同的需求；没有时退回「未填 `item_code` 且维度名相同」的需求）。数值比较支持 `>= <= > < =`（含 `gte/lte/gt/lt/eq` 别名，按 4 位小数比较），文本比较支持 `=`/`contains`；单位不一致、类型不一致或运算符不支持时无法判定。任一硬性需求不符 → `mismatch`；否则任一无法判定 → `undetermined`；全部符合 → `match`。
  - `difference`、待复核、多候选 cell 恒为 `undetermined`；待确认与无信息的 cell 在存在硬性需求时为 `undetermined`，否则为 `null`。
- `value`：仅 `confirmed` 时为有效值（number/string/boolean），其余为 `null`。`value_display` 是展示文案；来源为 `partial_deleted`/`unavailable` 时追加「（来源不可查证）」。
- `source_status`：`available`/`partial_deleted`/`unavailable`；`evidence_count`：来源陈述总数。
- 自定义维度未填 `item_code` 时，该行所有 cell 为 `no_info`，`value_display` 显示维度备注，没有备注时显示「—」。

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

#### 4.13.1 API-VIEW-06 `POST /viewings/{vid}/organize`
- Header `Idempotency-Key` 必填，长度 8–128；缺失/非法 → `422 VALIDATION_FAILED`。
- 首次受理 `202 {job_id, replayed:false}`；同一 Key 且同一 viewing → `200 {job_id, replayed:true}`。
- Key 作用域为 viewing：同一 Key 用于其他 viewing → `422 VALIDATION_FAILED`，`details:[{field:"Idempotency-Key",issue:"mismatch"}]`；不得返回另一条看房记录的 Job。
- 该接口只入队，不直接改写看房记录或观察；任务成功后的条目由 M07 写入。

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

`job_id` 是真实 M11 Job，受理时为 `queued`，不是占位值；M11 Job 状态与 M08 任务 `processing`/`completed` 分开读取，Job `succeeded` 不代表任务已完成。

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
  "rows":[{"dimension":{"name":"租金","item_code":"rent_monthly","note":null,"source":"default","sort_order":1},
    "condition_label":null,
    "cells":[
      {"property_id":"20000000-0000-4000-8000-000000000001","info_status":"confirmed","match_status":"match","value":4500,"value_display":"4500 元/月","source_item_id":"30000000-0000-4000-8000-000000000001","source_status":"available","evidence_count":2},
      {"property_id":"20000000-0000-4000-8000-000000000002","info_status":"difference","match_status":"undetermined","value":null,"value_display":"存在待处理差异","source_item_id":"30000000-0000-4000-8000-000000000021","source_status":"available","evidence_count":2}
    ]}],
  "open_issue_count":1
}
```

CMP-07 的响应在此基础上多一个顶层 `replayed`（首次 `false`，重放 `true`）。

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
| M08 快照读取 | 任务详情只读 `verification_tasks`/`verification_items` 的 M08 快照；`archive_value` 是档案值展示字符串，不等于 `excerpt`；`unlinked_claims` 存任务级快照 |
| M08 状态与 Job | M08 `status` 由 `completed_at`/`closed_at` 派生（processing/completed/closed）；M11 Job 六态独立，不做状态映射 |
| M08 数量异常 | 创建/读取/重核发现十项数量或 code 集合异常 → `500 INTERNAL_ERROR`，不是客户端 `422` |
| M08 关闭 | closed task 只读；旧 Job 迟到结果不得写入；新 task 通过 `supersedes_task_id` 单向关联 |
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
| C-4 | 阶段五 VER-02 写“`material_id` 或上传” | 本期按 D-M08-9 仅开放 `material_id`；`multipart/form-data` 合同上传为后续能力，OpenAPI 不列 `file` |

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
