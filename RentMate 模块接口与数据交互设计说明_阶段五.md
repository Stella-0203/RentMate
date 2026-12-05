# RentMate 模块接口与数据交互设计说明（阶段五）

**文档性质**：阶段五设计建议稿，供项目组审查；不修改阶段一至四已验收文档；不写代码、不生成迁移。
**日期**：2026-11-22。
**依据**：阶段一领域模型（23 对象、INV-01～20）、阶段二架构（模块化单体、§6.5 任务队列、§7.4 五层校验、§8.5 双角色）、阶段三流程（S1–S9、DEC-1 方案 B、三键幂等）、阶段四数据库设计（29 表）。

**约定**：
- 内部接口：模块 `application` 层公开的应用服务方法（概念签名），DTO 为纯数据结构。
- 前端 API：FastAPI 路由 `/api/v1`，仅做认证、校验、路由、错误映射；业务规则全部下沉应用服务/领域层。
- 所有资源型接口服务端沿 `user→plan→resource` 归属链校验（阶段二 §9.4），不信任请求中的 `user_id`。

---

## 1. 设计依据与范围

继承：领域模型 23 对象与 INV-01～20；架构 12 业务模块＋shared、`LlmPort` 端口、AgentJob 六状态、三键幂等（enqueue/dedupe/content_hash）、五层校验 L1–L5、清理任务分支；流程 S1–S9 与 DEC-1 方案 B；数据库 29 表。

范围：模块间服务接口、前后端 API、端到端数据流、异步任务交互、联调与原型衔接。不含：ORM 实现、SQL、页面视觉。

---

## 2. 模块职责与依赖（核实）

### 2.1 依赖方向（允许的调用，仅经公开应用服务/查询接口）

| 调用方 ↓ 被调方 | identity | planning | property | archive | viewing | communication | extraction | verification | issue | comparison | agent |
|---|---|---|---|---|---|---|---|---|---|---|---|
| planning | ✓(owner) | | | | | | | | | | |
| property | ✓(owner) | ✓ | | | | | | | | | |
| archive | | | ✓(归属) | | | | | | | | |
| viewing | | | ✓(归属) | | | | | | | | |
| communication | | | ✓(归属) | | | | | | | | |
| extraction | | | | ✓(建项/断言/读) | ✓(读来源) | ✓(读来源) | | | ✓(建问题) | | |
| verification | | | ✓(归属) | ✓(读有效值) | | | ✓(读已审核条目) | | | | |
| comparison | ✓ | ✓(需求快照) | ✓(房源归属/读) | ✓(读有效值) | | | | | ✓(未处理问题) | | |
| issue | | | ✓(归属) | | | | ✓(读条目) | | | | |
| agent | | | | | | | | | | | |
| admin | ✓ | ✓ | ✓ | ✓ | | | | | | | ✓(监控) |

规则重申：只调用对方**公开应用服务/Query**，禁止 import 对方 ORM/仓储；`agent` 不被业务模块依赖（业务经 `LlmPort` 端口）；循环依赖为零（依赖图与阶段二 §5.2 一致）。

### 2.2 层职责矩阵

| 职责 | API 层 | 应用服务 | 领域层 | 基础设施/Agent |
|---|---|---|---|---|
| 认证、参数校验、路由、错误映射 | ✓ | | | |
| 用例编排、事务边界、跨模块调用 | ✓(组织) | ✓ | | |
| 状态机、不变量、资格派生、差异裁决规则 | | ✓(调用) | ✓ | |
| 来源证据校验（L2）、目录校验（L3） | | ✓ | ✓(规则) | |
| 候选生成（L1 模型输出） | | | | ✓(Pydantic AI) |
| 持久化、文件、任务队列 | | ✓(调用) | | ✓(Repository/Storage/Queue) |

---

## 3. 内部模块服务接口

> 签名为概念级（方法＋关键入参/出参 DTO＋错误＋事务）。`tx` 列表示该方法是事务边界（一个用例一个事务）。

### 3.1 identity
| 接口 | 签名（概念） | 事务 | 异常 |
|---|---|---|---|
| AuthService.register | (email, password, name) → UserDTO | tx | 邮箱重复 |
| AuthService.login | (email, password) → TokenPair＋SessionDTO | tx | 凭证错误 |
| AuthService.logout / changePassword | (session) / (old,new) | tx | 会话失效；不提供 `refresh`（A2 单会话令牌） |
| IdentityQuery.currentUser | (token) → CurrentUser{user_id, role, session_version} | 只读 | 令牌过期/撤销 |
| Ownership.requirePlan | (user_id, plan_id) → PlanDTO | 只读 | 404 越权 |

### 3.2 planning
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| PlanService.create/update/get/list | 标准用例 | tx | `list(user_id)`；演示标记过滤 |
| RequirementService.add/update/shelve/delete | (plan_id, …) | tx | delete=软删除；shelve 不参与新比较/清单；PATCH 可写结构化字段见 API 契约 §4.12（D-108） |
| RequirementQuery.forChecklist / forComparison | (property_id / plan_id) → 需求视图 | 只读 | 供 viewing/comparison 读取 |

### 3.3 property
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| PropertyService.create/updateStatus/update | (plan_id,…) / (id,status) | tx | 四态仅用户改 |
| PropertyQuery.list/get/withCounts | (plan_id) / (id) | 只读 | counts：材料/候选/问题数 |

### 3.4 archive（核心）
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| MaterialService.upload | (property_id, file/text, meta) → MaterialDTO | tx | 存 StoragePort；自动建立指向该 property_id 的 property 引用（D-107）；文本材料自动入队 extract_material（enqueue_key=hash(task,target,target_id)） |
| MaterialService.get / list / content | → MaterialDTO（含 parse_status） | 只读 | content 走鉴权下载 |
| MaterialService.delete | (material_id) | tx | **墓碑＋解链＋断言 deleted＋入队 cleanup_material_file**（§阶段四 §3.4.1）；幂等 |
| MaterialLinkService.link / unlink | (material_id, target_type, target_id) | tx | 校验目标存在且同计划 |
| ArchiveCommand.createManualItem | (property_id, item…) → ItemDTO(待确认) | tx | 手动录入 |
| ArchiveCommand.confirm | (item_id, value?, disposition) → ItemDTO | tx | 状态机：待确认→已确认；写基线/History |
| ArchiveCommand.modifyConfirm | (item_id, value) → ItemDTO | tx | 修改后确认；条目保留原始摘录 |
| ArchiveCommand.exclude / restore | (item_id) → ItemDTO | tx | 排除记录排除前状态；恢复回退 |
| ArchiveCommand.resolveRecheck | (item_id, outcome: keep/adopt/split/uncertain, payload) → ItemDTO[] | tx | 待复核四出口；split 建兄弟项 |
| DifferenceService.resolve | (difference_id, outcome, note) | tx | 四选一裁决；写处理记录 |
| ItemQuery.listByProperty | (property_id, confirm_status?, category?) → ItemDTO＋徽标 | 只读 | 差异标志由未决记录派生 |
| ItemQuery.history | (item_id) → HistoryDTO[] | 只读 | 追加日志 |
| ItemQuery.effectiveValues | (property_ids) → 有效值视图 | 只读 | 供 comparison/verification（已确认＋无差异为主，徽标标注） |

### 3.5 viewing
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| ViewingService.create | (property_id, viewed_at, …, checklist?) → ViewingDTO | tx | 清单缺省由服务生成（待确认项＋差异项＋硬性需求），可编辑 |
| ViewingService.updateChecklist / addObservation | (viewing_id, …) | tx | 清单整份替换（D-109）；记录不可覆盖；观察只增 |
| ViewingService.requestOrganize | (viewing_id) → job_id | tx＋入队 | 手动触发；enqueue_key=Idempotency-Key 或 hash(task,record_id,updated_at) |

### 3.6 communication
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| CommunicationService.create | (property_id, occurred_at, content, attachments?) → RecordDTO | tx | 新建 v1；附件经 MaterialLink |
| CommunicationService.appendOrEdit | (record_id, content) → 新 VersionDTO | tx | 新版本；**自动入队 extract_commitments** |
| CommunicationQuery.get / listVersions | (record_id) | 只读 | 附件在详情统一展示 |

### 3.7 extraction（核心）
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| ClaimService.persistFromJob | (job, candidates[]) → ClaimDTO[] | tx | L1–L3 校验后落库；`ON CONFLICT (dedupe_key) DO NOTHING`；返回新增/复用计数 |
| ClaimService.dispose | (claim_id, action, payload) → ClaimDTO | tx | action=archive→调 ArchiveCommand（建/关联 item＋断言，origin_claim 链）；create_issue/link_issue→调 IssueService；keep/ignore→终态 |
| ClaimQuery.listBySource / byProperty | (record_id/viewing_id / property_id, disposition?) | 只读 | 处置语境展示 |
| ClaimAligner.align | (candidates, 已有值视图) → 对齐结果 | 只读 | §6.2 三级裁决 |

### 3.8 verification
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| VerificationService.createTask | (property_id, contract_material_id) → TaskDTO | tx | **同事务初始化 10 行**（count 校验）；自动入队 extract_contract_items |
| VerificationItemService.dispose | (item_id, action: accept/modify/ignore/manual, payload) → ItemDTO | tx | 逐项处置持久；全部非 pending→completed_at |
| VerificationQuery.task / item | (task_id) | 只读 | 含档案值/条目快照＋最新徽标 |

### 3.9 issue
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| IssueService.create / updateStatus / addLog / addLink | (property_id,…)/(issue_id,status)/(issue_id,content)/(issue_id,target) | tx | 三态；关闭≠解决；来源 origin 记录 |
| IssueQuery.openByProperty | (property_id) → IssueDTO[] | 只读 | 供 comparison/verification |

### 3.10 comparison
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| ComparisonService.createPlan / updateDimensions / addProperty / removeProperty | (plan_id,…)/(comparison_id,…) | tx | 维度默认＋自定义；校验房源同计划 |
| ComparisonService.generate | (comparison_id) → ResultDTO | tx（REPEATABLE READ 读） | 快照：需求/维度/单元格/徽标/未处理问题；`input_fingerprint` |
| ComparisonService.requestSummary | (result_id) → job_id | tx＋入队 | 按需异步（DEC-1） |
| ComparisonService.markStale | (comparison_id 域内 results) | tx | 由 planning/archive 状态变更事件触发（应用层调用） |
| ComparisonQuery.results / result | (comparison_id)/(result_id) | 只读 | 展示映射（C6）在应用层 |

### 3.11 agent
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| JobService.enqueue | (task_type, target_type, target_id, user_id, enqueue_key, payload) → JobDTO | tx | 唯一冲突→返回既有 job（replayed=true） |
| JobService.claim | (worker_id) → Job | tx | `FOR UPDATE SKIP LOCKED`＋租约；cleanup 分支 |
| JobService.complete / fail / retryBackoff / reapExpired | … | tx | complete 与业务写入同事务（由调用方编排） |
| AgentPipeline.run | (job) → Result | — | 按 task_type 分支：组装 AgentContext→LlmPort→L1→回调模块 L2/L3→持久化回调 |
| AgentGateway（LlmPort 实现） | (AgentContext) → AgentResult | — | Pydantic AI；无工具；prompt_version/model 记录 |

### 3.12 admin
| 接口 | 签名 | 事务 | 说明 |
|---|---|---|---|
| DemoService.seed / reset | (user_id) | tx（顺序删除） | `is_demo=true` 范围；migrator 权限执行 DELETE |
| AdminQuery.overview / jobs / users / audit | 聚合 | 只读 | 不看用户材料内容 |

> **D-111（2026-12-04）：** 本阶段不启用 `DemoService.seed/reset`，不执行真实重置；`AdminQuery.overview/jobs` 按 M12 冻结稿实现，`users/audit` 仍不实现。设计保留，不删除。

---

## 4. 前后端 API 设计

### 4.1 通用约定

- 前缀 `/api/v1`；认证 HttpOnly Cookie（`POST /auth/login` 置发）；手动触发类请求要求 `Idempotency-Key` 头；写请求要求 `X-CSRF-Token`。
- 响应包络：成功＝资源/列表本体；错误＝`{code, message, details?, request_id}`。
- 统一错误码：`AUTH_REQUIRED(401)`、`AUTH_EXPIRED(401)`、`CSRF_INVALID(403)`、`OVERREACH(404)`、`NOT_FOUND(404)`、`VALIDATION_FAILED(422,details)`、`VERSION_CONFLICT(409)`、`IDEMPOTENT_REPLAY(200, replayed=true)`、`STATE_ILLEGAL(409)`、`JOB_FAILED(200+job 状态)`、`PAYLOAD_TOO_LARGE(413)`、`UNSUPPORTED_FORMAT(415)`。
- 列表分页：`?page/size`（默认 size=20，上限 100）＋`total`。
- 移动端：同一路径，`Accept` 无差异；重载荷（比较矩阵、十项表）由前端按断点选择渲染；上传走 `multipart/form-data`；任务状态轮询 `GET /jobs/{id}`（建议 2–3s 间隔，指数退避）。

### 4.2 认证

| 方法/路径 | 说明 | 请求 | 响应/错误 |
|---|---|---|---|
| POST /auth/register | 注册 | {email,password,display_name} | UserDTO / 422 |
| POST /auth/login | 登录 | {email,password} | UserDTO＋Set-Cookie / 401 |
| POST /auth/logout | 退出 | — | 204（撤销会话） |
| ~~POST /auth/refresh~~ | **本期不实现**（A2 单会话令牌，无刷新令牌轮换）；保留行号以便追溯，调用方不得依赖 | — | — |
| GET /auth/me | 当前用户 | — | UserDTO |

> **注册接口口径（D-105，2026-11-26）**：`POST /auth/register` 在 Alpha 阶段对外可用。字段沿用 `{email, password, display_name}`（以 `email` 作为账号标识，不新增用户名字段、不改 `users` 表）；校验必填、email 格式、密码最小长度、`email` 唯一（冲突→422）；密码以 Argon2 哈希存储，任何日志不得记录明文；注册成功即创建独立用户与私有数据空间（`rental_plans.user_id` 归属链）。由环境变量 `ALLOW_REGISTER` 控制开关，默认开启；关闭时注册端点返回不可用，登录与会话不受影响。不纳入邮箱验证、短信验证与密码找回。

### 4.3 计划与需求

| 方法/路径 | 说明 |
|---|---|
| GET /plans | 当前用户计划列表（含演示标记） |
| POST /plans | 创建（可空需求） |
| GET/PATCH /plans/{plan_id} | 详情/更新 |
| GET/POST /plans/{plan_id}/requirements | 需求列表/新增 |
| PATCH/DELETE /requirements/{rid} | 更新/软删除（DELETE 即软删） |

### 4.4 房源与材料

| 方法/路径 | 说明 |
|---|---|
| GET/POST /plans/{plan_id}/properties | 房源列表（含状态/计数）/创建 |
| GET/PATCH /properties/{pid} | 详情/更新（含 status 四态） |
| GET/POST /properties/{pid}/materials | 材料列表/上传（multipart；文本材料可 JSON 提交 content_text） |
| GET /materials/{mid} | 材料详情（parse_status、任务状态摘要） |
| GET /materials/{mid}/content | 鉴权原文/文件下载 |
| DELETE /materials/{mid} | 墓碑删除（提示影响由 GET /materials/{mid}/impact 预查） |
| POST /materials/{mid}/extract | 手动重新提取（Idempotency-Key 必填）→ 202 {job_id, replayed} |
| GET /materials/{mid}/claims | 该材料提取产生的候选信息项（Item，含 confirm_status，不区分轮次；2026-12-05 按契约 MAT-08 更正，原表述与 D-93 的材料候选语义不符） |

### 4.5 档案与信息项

| 方法/路径 | 说明 |
|---|---|
| GET /properties/{pid}/items | 档案分区（?confirm_status=&category=）；每项含徽标（差异/待复核/来源失效）与来源摘要 |
| POST /properties/{pid}/items | 手动录入（待确认） |
| GET /items/{iid} | 详情：值/基线/状态/条件/组/来源列表 |
| POST /items/{iid}/confirm | {value}（或修改后值） |
| POST /items/{iid}/exclude；POST /items/{iid}/restore | 排除/恢复 |
| GET /items/{iid}/history；GET /items/{iid}/differences | 历史/差异列表 |
| POST /differences/{did}/resolve | {outcome: keep/adopt/split/uncertain, note?, conditions?[]} |
| POST /items/{iid}/recheck | 待复核处置（D-104）：`{outcome: keep/adopt/split/uncertain, payload?}`；keep 保留原值 / adopt 采纳新值并更新基线 / split 建兄弟项 / uncertain 保持待复核并开差异。处置前保持待复核，写 `recheck_resolved` 历史 |
| GET /properties/{pid}/overview | 档案总览（分区＋徽标汇总，供房源详情首页） |

### 4.6 看房

| 方法/路径 | 说明 |
|---|---|
| GET/POST /properties/{pid}/viewings | 列表/发起（返回生成清单） |
| GET/PATCH /viewings/{vid} | 详情/更新清单与备注 |
| POST /viewings/{vid}/observations | 追加文字观察（图片经 materials 上传后 link） |
| POST /viewings/{vid}/organize | 触发整理（Idempotency-Key）→202 |
| GET /viewings/{vid}/claims | 本轮候选条目 |

### 4.7 沟通与条目处置

| 方法/路径 | 说明 |
|---|---|
| GET/POST /properties/{pid}/communications | 列表/创建（content 必填，attachments 可选 material_ids） |
| GET /communications/{cid} | 详情：当前版本＋历史版本＋附件＋条目 |
| POST /communications/{cid}/versions | 修改/追加（生成新版本；自动入队提取） |
| GET /communications/{cid}/claims | 条目列表（disposition 过滤） |
| POST /claims/{clid}/dispose | {action, value?, issue_id?}；archive/create_issue/link_issue/keep/ignore |

### 4.8 问题

| 方法/路径 | 说明 |
|---|---|
| GET/POST /properties/{pid}/issues | 列表（status 过滤）/创建 |
| GET/PATCH /issues/{iid} | 详情/状态（PATCH {status}） |
| POST /issues/{iid}/logs；POST /issues/{iid}/links | 追加日志/依据 |

### 4.9 合同核对

| 方法/路径 | 说明 |
|---|---|
| GET/POST /properties/{pid}/verifications | 任务列表/发起（multipart 合同或 {material_id}）→202 |
| GET /verifications/{vid} | 任务＋十项逐项（含资格分档参与条目、单方陈述标注、徽标） |
| GET /verification-items/{viid} | 逐项详情 |
| POST /verification-items/{viid}/disposition | {action: accept/modify/ignore/manual, excerpt?, note?} |

### 4.10 比较

| 方法/路径 | 说明 |
|---|---|
| GET/POST /plans/{plan_id}/comparisons | 方案列表/创建 |
| GET/PATCH /comparisons/{cid} | 方案＋维度；PATCH 维度数组整体替换（{dimensions:[{name,item_code?,note?,source,sort_order}]}） |
| POST/DELETE /comparisons/{cid}/properties | {property_id}；POST 校验同计划 |
| POST /comparisons/{cid}/generate | 生成结果（同步返回 ResultDTO） |
| GET /comparisons/{cid}/results；GET /results/{rid} | 结果列表/详情（快照＋摘要＋stale） |
| POST /results/{rid}/summarize | 触发摘要（Idempotency-Key）→202 |

### 4.11 任务与后台

| 方法/路径 | 说明 |
|---|---|
| GET /jobs/{job_id} | {status,attempt,error_code?,result_summary?,replayed?}；前端轮询 |
| GET /jobs?target_type=&target_id= | 目标相关任务列表 |
| POST /admin/demo/reset；GET /admin/overview；GET /admin/jobs；GET /admin/users；PATCH /admin/users/{id} | admin 角色；聚合/元数据，不含用户材料内容 |

> **后台接口实现范围（D-103，2026-11-26）**：Alpha 阶段实现 `GET /admin/overview`（A01）、`POST /admin/demo/reset`（A03＋A04 确认）、`GET /admin/jobs`（A05）三个入口。`GET /admin/users`、`PATCH /admin/users/{id}`（A02）与审计查询**保留设计但不实现**，不得删除。审计查询目前仅有服务层 `AdminQuery.audit`（§3.12），**尚无 HTTP 路由**，随 A06 一并转 v1.1；本轮不新增该路由。

> **M12 范围收敛（D-111，2026-12-04）**：本阶段实际实现 `GET /admin/overview`（A01）与 `GET /admin/jobs`（A05，安全任务摘要）；**不实现 `POST /admin/demo/reset`**，A03/A04 仅保留前端页面与确认交互；`GET /admin/users`、`PATCH /admin/users/{id}`、`GET /admin/audit` 仍不实现。D-111 保留 D-103/D-110 原文，不覆盖旧决策；详见 `_review/M12_final_design_freeze.md`。

---

## 5. 核心业务数据交互（端到端）

### 5.1 链路 A：材料→提取→确认→档案（S2/S3/S4）

```text
[上传] POST /materials (multipart)
  └ archive.upload: materials INSERT + (parse) + agent_jobs(extract_material, enqueue_key=hash(task,material))
  ← 202 {material, job_id}
[轮询] GET /jobs/{id} → running…succeeded
[读取] GET /properties/{pid}/items?confirm_status=pending
  └ 每条：值＋excerpt＋locator＋徽标（conflict/pending 差异由未决记录派生）
[处置] POST /items/{id}/confirm {value}
  └ 状态机: pending→confirmed；基线/History；若 relation=conflict → difference_records(open)＋关联双方断言
[差异] GET /items/{id}/differences → POST /differences/{did}/resolve {outcome}
  └ keep: 关闭差异；adopt: 基线更新；split: 新建兄弟项(group_id)；uncertain: 保持 open
```

要点：job 事务（候选＋job=succeeded）与确认事务（基线＋History）**分离**；冲突判定三级（程序→模型建议→并列展示）。

### 5.2 链路 A 尾：比较（S8）

```text
POST /comparisons/{cid}/generate
  └ REPEATABLE READ 读: 需求快照 + effectiveValues(参与房源) + 未处理问题
  └ 对齐到维度 → 单元格(值/徽标/来源引用) → INSERT comparison_results(snapshot, fingerprint)
  ← ResultDTO；POST /results/{rid}/summarize → 202 → ComparisonSummary(独立记录)
[过期] 读取时派生（A3，2026-11-26）：`GET /results/{rid}` 读取参与该次比较的输入对象——需求快照对应的 `requirements.updated_at`、参与房源的有效信息项 `information_items.updated_at`、`comparison_dimensions` 的更新时间——与 `comparison_results.created_at` 比较，派生 `stale=true/false` 返回。**快照不可变、不新增字段、不做数据库迁移**；既有 `stale_at`/`stale_reason` 列停止写入但保留不删。
```

### 5.3 链路 B：沟通→承诺→核对（S6/S9）

```text
[沟通] POST /communications {content}
  └ records INSERT + versions(v1) + agent_jobs(extract_commitments)
[处置] GET /communications/{cid}/claims → POST /claims/{id}/dispose
  └ archive: item(已确认)+assertion(origin_claim) | issue: Issue+link | keep | ignore
[核对] POST /verifications (multipart 合同或 material_id)
  └ tasks INSERT + items×10(同事务) + agent_jobs(extract_contract_items)
[读取] GET /verifications/{vid}
  └ 逐项: 合同摘录 + 档案有效值/徽标 + 资格分档条目(D-100: 入档=档案身份；仅保留且 commitment=单方陈述；其余不参与) + 字面结论
[处置] POST /verification-items/{id}/dispose
```

### 5.4 看房（S5）与问题（S7）

```text
POST /viewings → GET/PATCH 清单 → POST /observations → POST /viewings/{vid}/organize
  └ claims(来源=viewing_observation) → dispose: archive/issue/keep
POST /issues {title,links?} → PATCH status → POST /issues/{id}/logs
```

### 5.5 AgentJob ↔ 业务对象关联

| job | 成功写入 | 前端可见 |
|---|---|---|
| extract_material | 待确认 information_items＋source_assertions(material) | 材料/候选区 |
| extract_commitments | 待处置 extracted_claims(communication) | 沟通详情 |
| organize_observation | 待处置 extracted_claims(viewing) | 看房详情 |
| extract_contract_items | 待处置 verification_items×10 | 核对页 |
| summarize_comparison | comparison_summaries | 结果页摘要区 |
| cleanup_material_file | 无业务写入 | — |

**边界重申**：job 事务只写候选；确认/入档/裁决是独立同步事务（L4→L5）；`GET /jobs/{id}` 只反映执行状态，业务结果一律通过业务资源端点读取。

---

## 6. 异步任务与 Agent 交互（完整链）

```text
[创建] 应用服务: 校验目标→INSERT agent_jobs(enqueue_key) [唯一冲突→返回既有]
[轮询] GET /jobs/{id} → queued/running/…
[领取] Worker: UPDATE … SKIP LOCKED（queued 到期 / running 过期且 attempt<max）
[执行] AgentPipeline.run(job):
   分支 task_type:
     extract_material → archive.buildContext → LlmPort → L1 → EvidenceValidator(L2) → archive L3/持久化回调
     extract_commitments / organize_observation → extraction 同构（来源=版本/观察）
     extract_contract_items → verification 十项回调
     summarize_comparison → comparison 回调（失败不阻塞表格）
     cleanup_material_file → 删文件（幂等；目标须已墓碑）
[完成] 应用服务回调持久化 + job=succeeded（同一事务）
[失败] 可重试→queued+backoff(30/60)；不可重试→failed/needs_manual；达 max→failed
[清理分支] 目标检查：须已墓碑；文件缺失=成功；payload.storage_key 权威
```

Worker 与业务边界：Worker 只调度＋调用应用服务回调；不直写业务表。AgentGateway 只实现 `LlmPort`，不依赖 DB。

**Sprint 1 约束（2026-11-28）**：上面的方法名即为内部接口冻结文本，不另建第二套签名。核对只调用 `ItemQuery.effectiveValues` 与资格派生，不调用 `ArchiveCommand` 写入。材料上传的同步解析、`parse_failed` 与 `extraction_failed` 的区分见开发任务说明 §10.5。`ComparisonService.markStale` 不再作为实现入口；过期仍按本节上文 A3 在读取时派生。

---

## 7. 前后端协作与联调

- **契约先行**：FastAPI 生成 OpenAPI；前端 `openapi-typescript` 生成类型；接口变更走同一 PR（后端改路由＋前端重新生成）。
- **Mock（A4，2026-11-26）**：前端通过**统一 API Client**（`src/api/client.ts`）＋`VITE_USE_MOCK` 开关切换 Mock 与真实 API；Mock 数据来自 `mock/fixtures/*.json`，**不使用 MSW 或 Service Worker**。页面组件不得感知当前处于哪种模式；Mock 响应的数据结构必须与真实 API 完全一致（同一 Schema 生成）；生产构建强制关闭 Mock（`VITE_USE_MOCK` 默认 `false`，CI 校验生产包中不出现 Mock 分支）。联调期亦可指向后端 `/api/v1` 演示账号＋种子数据（演示数据即"活 Mock"）。
- **优先端到端闭环**：
  1. 登录→建计划→传材料→提取→确认→比较（W1–W2）；
  2. 沟通→承诺处置→合同核对（W3）；
  3. 看房→观察→入档/问题（W3）。
- **联调节奏**：每模块 owner 提供 `docker compose up` 可运行实例；跨模块 DTO 变更需 review；缺陷按 request_id 定位日志。
- **移动端**：断点渲染同一 API；拍照上传 `multipart`；任务轮询指数退避；比较/十项在窄屏用卡片/分组渲染。

---

## 8. 原型页面清单与数据需求（Demo 衔接）

### 8.1 前台页面（**现行口径 27 页**，见《页面清单与页面关系分析》§2；下表保留初版接口映射供对照）

| # | 页面 | 核心操作 | 主要 API | 数据需求 |
|---|---|---|---|---|
| 1 | 登录/注册 | 登录 | /auth/* | 用户 |
| 2 | 个人空间（计划列表） | 建/进计划 | /plans | 计划＋计数 |
| 3 | 计划详情 | 需求/房源/比较入口 | /plans/{id}, /requirements | 需求集合 |
| 4 | 需求编辑 | 增改/暂搁 | /requirements | 需求字段 |
| 5 | 房源列表 | 添加/状态 | /properties | 房源＋计数 |
| 6 | 房源详情（Tab 容器） | 六区入口 | /properties/{id}/overview | 汇总徽标 |
| 7 | 材料列表＋上传 | 上传/删除/提取 | /materials, /extract, DELETE | 材料＋任务态 |
| 8 | 候选确认 | 确认/修改/排除 | /items, /items/{id}/confirm | 候选＋摘录＋徽标 |
| 9 | 差异处理 | 四选一 | /differences/{id}/resolve | 双方说法＋出处 |
| 10 | 信息历史 | 追溯 | /items/{id}/history | 历史＋来源链 |
| 11 | 看房列表＋发起 | 发起/清单 | /viewings | 清单 |
| 12 | 看房记录（移动优先） | 观察/拍照/整理 | /viewings/{id}, /observations, /organize | 观察＋条目 |
| 13 | 沟通列表＋新建 | 原文/附件 | /communications | 记录＋版本 |
| 14 | 沟通详情 | 条目处置 | /communications/{id}/claims, /claims/{id}/dispose | 条目＋版本＋资格 |
| 15 | 问题列表＋详情 | 状态/日志 | /issues | 问题＋日志 |
| 16 | 比较方案配置 | 维度/房源 | /comparisons, /dimensions, /properties | 维度＋房源 |
| 17 | 比较结果（桌面矩阵/移动卡片） | 生成/摘要/过期 | /generate, /results/{rid} | 快照＋徽标＋摘要 |
| 18 | 合同核对发起 | 上传合同 | /verifications | 任务 |
| 19 | 十项核对 | 逐项处置 | /verifications/{vid}, /verification-items/{id}/disposition | 十项＋资格条目＋徽标 |
| 20 | 任务中心（全局提示） | 轮询 | /jobs | 任务状态 |

### 8.2 运营后台（**现行口径 6 页 A01–A06**；Alpha 实现 A01/A03/A04/A05，见 D-103）

概览（聚合）/用户管理/演示数据重置/Agent 任务监控（job 列表＋错误）/审计日志。API：`/admin/*`。

### 8.3 原型核心交互流程（建议可点击链路）

1. 上传材料→任务轮询→候选确认（含一处冲突→差异四选一）→比较生成；
2. 看房：清单→观察→整理→三选一；
3. 沟通：新建→承诺条目→处置（含“仅保留”）→十项核对→逐项处置；
4. 后台：重置演示→任务监控。

页面间数据传递：以 property_id/plan_id 为主键导航；来源追溯（徽标→断言→原文）用统一抽屉组件呈现。

---

## 9. 风险、与既有设计的差异、待决策

- **冲突**：未发现与阶段一至四的实质冲突。两处实现约定（非冲突）：①`verification_items.archive_item_id` 归属由应用校验；②`comparison_plan_properties` 跨计划由应用校验——与阶段四一致。
- **待决策**：无新增。B′（材料替换）、C6（比较映射）维持既有待确认；API 已留扩展点（materials 版本化、比较映射应用层）。
- **建议（自行确定）**：摘要按需异步；核对发起两步式（先传材料后建任务）；`/properties/{pid}/overview` 聚合端点减少移动端请求数。
- **暂缓**：WebSocket/SSE 推送（P0 轮询）、批量导出、邮箱验证与密码找回（注册本身已由 D-105 确认为 Alpha 范围）。

---

## 10. 验收自检

| 标准 | 结论 |
|---|---|
| 模块调用无循环、边界一致 | §2.1 矩阵与阶段二依赖图一致 |
| 接口不做每表 CRUD | 按用例聚合（如 dispose 一口覆盖五处置） |
| 资源级授权落 API | §4.1/§2 归属链；404 越权 |
| L4/L5 与 job 分离 | §3.7 dispose 与 §3.11 Pipeline 分离；§5.5 边界表 |
| 追溯/确认/历史规则贯彻 | §5.1/§5.3 全链含 origin_claim/徽标/History |
| 异步链完整（含清理） | §6 全链＋cleanup 分支 |
| 原型衔接 | §8 页面清单＋交互链＋API 映射 |
| 适合 3–4 周 | 端点约 45 个、闭环优先级明确 |
