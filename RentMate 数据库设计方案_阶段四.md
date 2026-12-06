# RentMate 数据库设计方案（阶段四）

**文档性质**：阶段四数据库设计定稿稿；不修改阶段一至阶段三已验收文档，不生成 SQLAlchemy 模型、Alembic 迁移或数据库脚本。
**编写日期**：2026-11-20；**定稿修订**：2026-11-21（落实五项必须修复与补充报告——materials 唯一 `storage_key`＋`cleanup_material_file` 清理任务；断言/差异复合约束；幂等键三键化；双角色列级权限 §8.5）。
**依据**：总纲 V1.2（D-93～D-102、D-100 资格边界）、产品设计 V1.2、需求分析 V1.2、阶段一《领域模型设计说明（收敛稿）》、阶段二《系统总体架构设计方案》、阶段三《核心业务流程与 Agent 设计方案》。
**范围**：PostgreSQL 逻辑/物理结构、约束、索引、事务边界、生命周期与迁移策略；不设计 API、不写 ORM/SQL 代码。

---

## 1. 设计依据与总体方案

### 1.1 技术基线（已确认，不重新选型）

- PostgreSQL 16/17（18 为候选，按驱动/云厂商兼容性定）；SQLAlchemy 2.0；Alembic；FastAPI；模块化单体；`app/ports` 定义 `LlmPort`；`agent_jobs` 表＋独立 Worker；任务租约/重试/幂等；五层校验。
- 数据库只负责**持久化与可判定的完整性**；业务状态迁移、用户确认、Agent 候选校验由应用服务与领域状态机负责。

### 1.2 设计原则

1. 领域对象不逐一映射为表：1:1 且无独立生命周期的子对象合并；多对多/多来源用关联表；快照/任务载荷用 JSONB。
2. 默认 `RESTRICT` 外键；仅对“纯属主拥有的子行”使用 `CASCADE`；不默认软删除。
3. 状态枚举用 `varchar + CHECK`（避免 PostgreSQL 原生 enum 的迁移刚性）；稳定小集合（十项、任务类型、状态）在 CHECK 中固化。
4. 主键统一 `uuid`（`gen_random_uuid()`）；时间统一 `timestamptz`；金额/面积用 `numeric(14,4)`；哈希用 `char(64)`。
5. 关键不变量尽量下沉为 `UNIQUE`/`CHECK`/部分唯一索引；跨表规则与用户权限由应用服务＋事务保证。
6. JSONB 仅用于**不可变快照、任务载荷、可变定位元数据**；关联关系、状态、可查询字段一律关系化。
7. 不建 `item_catalog` 全局字典表；信息项代码、十项代码为应用常量，DB 以 `varchar` + `CHECK`（十项）/应用校验（目录）约束。
8. 不建 `requirement_history`：需求变化历史由 `comparison_results.snapshot` 承载（阶段一结论）；如后续要求独立历史，再评估。
9. 材料替换（B′）未确认：P0 不建 `material_versions`；表结构保留扩展点说明。
10. C6 映射未确认：比较结果保存原始值与状态徽标，映射在应用层读取时完成；`snapshot_version` 支持演进。

### 1.3 表规模与模块归属

| 模块 | 表 | 数量 |
|---|---|---|
| identity | users、user_sessions、audit_logs | 3 |
| planning | rental_plans、requirements | 2 |
| property | properties | 1 |
| archive | materials、material_links、information_items、source_assertions、information_history、difference_records、difference_record_assertions | 7 |
| viewing | viewing_records、viewing_observations | 2 |
| communication | communication_records、communication_versions、extracted_claims | 3 |
| issue | issues、issue_links、issue_logs | 3 |
| verification | verification_tasks、verification_items | 2 |
| comparison | comparison_plans、comparison_plan_properties、comparison_dimensions、comparison_results、comparison_summaries | 5 |
| agent | agent_jobs | 1 |
| **合计** |  | **29**（另加 Alembic 的 `alembic_version`） |

---

## 2. 领域对象映射

### 2.1 映射总表

| 领域对象 | 数据库承载 | 映射方式 |
|---|---|---|
| User | `users` | 1:1 |
| RentalPlan | `rental_plans` | 1:1 |
| Requirement | `requirements` | 1:1；删除为 `status='deleted'` 软删除 |
| Property | `properties` | 1:1 |
| Material | `materials` | 1:1；删除为墓碑（`deleted_at`＋内容清空），行保留 |
| MaterialLink | `material_links` | 1:N 关联实体；多态目标 |
| InformationItem | `information_items` | 1:1；多条件为兄弟行＋`group_id`/`condition_label` |
| SourceAssertion | `source_assertions` | 1:N；四类来源用三个可空 FK＋类型 CHECK |
| InformationHistory | `information_history` | 追加表；只 INSERT |
| DifferenceRecord | `difference_records`＋`difference_record_assertions` | 主表＋断言关联表（支持多来源并入） |
| ExtractedClaim | `extracted_claims` | 1:1；处置五态；入档后回指信息项/断言 |
| ViewingChecklist | **合并**进 `viewing_records.checklist`（JSONB） | 1:1、无独立生命周期、不跨记录查询 |
| ViewingRecord | `viewing_records` | 1:1 |
| ViewingObservation | `viewing_observations` | 1:N；不可变 |
| CommunicationRecord | `communication_records` | 1:1；`current_version_no` 避免循环 FK |
| CommunicationVersion | `communication_versions` | 1:N；不可变 |
| VerificationTask | `verification_tasks` | 1:1 |
| VerificationItem | `verification_items` | 1:10；逐项证据快照 JSONB |
| Issue | `issues`＋`issue_links` | 主表＋多态依据关联 |
| IssueLog | `issue_logs` | 追加表 |
| ComparisonPlan | `comparison_plans`＋`comparison_plan_properties` | 主表＋参与房源关联 |
| ComparisonDimension | `comparison_dimensions` | 1:N；方案级配置行 |
| ComparisonResult | `comparison_results` | 1:N；不可变快照 JSONB＋`stale_at` |
| ComparisonSummary | `comparison_summaries` | 1:N 独立附属记录（阶段三 DEC 后引入） |
| AgentJob | `agent_jobs` | 技术表；六状态＋租约/重试/幂等 |
| UserSession / AuditLog | `user_sessions` / `audit_logs` | 技术支撑表 |

### 2.2 关键映射方案比较

| 选择 | 方案 A | 方案 B | 推荐 | 理由/代价 |
|---|---|---|---|---|
| 材料多对象引用 | 多态 `material_links`（target_type+target_id） | 每个目标一张 link 表（property/communication/…） | **A** | 少 5 张表、引用统一；代价：无目标 FK，应用校验＋巡检。若孤儿引用成为实际问题，再评估 B |
| 看房清单 | 合并为 `viewing_records.checklist` JSONB | 独立 `viewing_checklist_items` 表 | **A** | 1:1、无独立生命周期、不跨记录查询；代价：清单内字段不可 SQL 查询（P0 不需要） |
| 需求历史 | 比较结果快照 `snapshot.requirements` | 独立 `requirement_history` 表 | **A（P0）** | 避免同一需求双写；代价：非比较场景无法独立回看需求历史（当前无此需求） |
| 多条件信息 | 兄弟 `information_items`＋`group_id`/`condition_label` | `item_conditions` 子表 | **A** | 阶段一 D-102 已定；各项独立状态机；代价：同组识别靠属性 |
| 差异来源 | `difference_record_assertions` 关联表 | `difference_records.challenger_ids` 数组/JSONB | **A** | 唯一约束、按断言反查、来源完整；代价：多一张表 |
| 材料版本 | P0 不建版本表 | `material_versions`＋断言指向版本 | **B（待 B′）** | B′ 未确认；P0 不支持替换，先不引入；若采纳再迁移 |

### 2.3 不独立持久化的对象及理由

- **ItemCondition**：不建表。多条件＝同事项兄弟信息项；`information_items.group_id`＋`condition_label` 表达；各项独立状态机（阶段一 D-102）。
- **ItemCatalog**：不建表。信息项代码/十项代码为应用常量；避免为 P0 引入全局字典实体与维护界面。DB 无法对开放目录做 CHECK，由应用校验；十项用 CHECK 固化。
- **RequirementHistory**：不建表。需求快照存于 `comparison_results.snapshot.requirements`；需求表保留 `updated_at`/`deleted_at`。独立历史属后续（阶段一 §11 C4）。
- **MaterialVersion**：不建表。B′ 未确认；P0 不支持材料替换。若后续采纳，新增 `material_versions`＋`source_assertions.material_version_id`，不改现有表语义。
- **ViewingChecklist**：合并进 `viewing_records.checklist` JSONB；1:1、不独立查询、随记录不可覆盖。
- **AgentJob**：虽为技术对象，但必须持久化（阶段二 §6.5）；不进入业务事实源。

---

## 3. 数据库表结构

> 约定：所有表 `id uuid PRIMARY KEY DEFAULT gen_random_uuid()`；`created_at timestamptz NOT NULL DEFAULT now()`；可更新表带 `updated_at timestamptz NOT NULL DEFAULT now()`（应用层更新）。下表只列业务字段与关键审计字段；“空”列 Y/N。

### 3.0 存储方式选择

| 数据形态 | 采用方式 | 理由与代价 |
|---|---|---|
| 状态/枚举（确认状态、处置、任务状态等） | `varchar(n)`＋`CHECK` | 迁移灵活、可读；代价：新增值需改 CHECK 迁移，故只固化稳定集合 |
| 关系/多对多（链接、差异来源、维度、参与房源） | 关系表＋FK/UNIQUE | 完整性、可查询；代价：表数量增加 |
| 不可变快照/任务载荷/定位元数据 | `jsonb` | 结构可变、一次读写；代价：DB 不校验内部 schema，需 `snapshot_version`＋应用校验 |
| 数组（如多个断言 ID） | **不用数组** | 用关联表；可加唯一约束、可反查、可索引 |
| 金额/面积 | `numeric(14,4)`＋`unit` | 精度可控；避免浮点 |
| 时间 | `timestamptz` | 统一 UTC 存储，展示层本地化 |
| 主键 | `uuid`（`gen_random_uuid()`） | 不可猜测、便于 API；代价：随机写入碎片，P0 量小可接受（可选 UUIDv7） |
| 邮箱大小写不敏感 | `lower(email)` 唯一索引 | 避免 `citext` 扩展依赖 |

### 3.1 identity

#### 3.1.1 `users`
用途：账户、认证、角色。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| email | varchar(320) | N | — | 登录邮箱；大小写不敏感唯一 |
| password_hash | varchar(255) | N | — | Argon2 |
| display_name | varchar(80) | N | — | 显示名 |
| role | varchar(16) | N | 'user' | `user`/`admin` |
| status | varchar(16) | N | 'active' | `active`/`disabled` |
| session_version | int | N | 0 | 递增使该用户旧会话失效（A2） |
| last_login_at | timestamptz | Y | — | — |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：`UNIQUE INDEX ux_users_email_lower ON users(lower(email))`；`CHECK role IN (...)`、`CHECK status IN (...)`；`INDEX (role,status)`。

#### 3.1.2 `user_sessions`
用途：**服务端会话（A2 单会话令牌，2026-11-26）**——存会话令牌哈希、支撑退出、改密失效与闲置/绝对过期；不再承载 JWT 刷新令牌。`refresh_token_hash` 列在单令牌模型下即"会话令牌 SHA-256"，**列名保留不改，无 DDL 变更**。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| user_id | uuid | N | — | FK users，ON DELETE CASCADE |
| refresh_token_hash | char(64) | N | — | SHA-256，唯一；**A2 起即"会话令牌哈希"（列名保留）** |
| session_version | int | N | 0 | 与 users.session_version 对应 |
| user_agent | varchar(300) | Y | — | — |
| ip_hash | char(64) | Y | — | 不存明文 IP |
| created_at | timestamptz | N | now() | — |
| expires_at | timestamptz | N | — | 刷新令牌到期 |
| revoked_at | timestamptz | Y | — | 撤销时间 |
| last_seen_at | timestamptz | Y | — | — |

约束/索引：`UNIQUE(refresh_token_hash)`；`INDEX (user_id, expires_at)`；部分索引 `(expires_at) WHERE revoked_at IS NULL`。

#### 3.1.3 `audit_logs`
用途：登录、删除、演示重置、导出等敏感操作审计。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | bigserial | N | — | PK |
| user_id | uuid | Y | — | FK users，ON DELETE SET NULL |
| action | varchar(64) | N | — | 如 `material.delete` |
| target_type | varchar(32) | Y | — | 资源类型 |
| target_id | uuid | Y | — | 资源 ID |
| metadata | jsonb | N | '{}' | 不含敏感原文 |
| ip_hash | char(64) | Y | — | — |
| created_at | timestamptz | N | now() | — |

约束/索引：只 INSERT；`INDEX (user_id, created_at DESC)`、`INDEX (created_at DESC)`。

### 3.2 planning

#### 3.2.1 `rental_plans`
用途：一次租房任务；需求/房源/材料的归属根。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| user_id | uuid | N | — | FK users，ON DELETE RESTRICT |
| name | varchar(120) | N | — | — |
| target_city | varchar(80) | Y | — | — |
| target_area | varchar(120) | Y | — | — |
| expected_start_date | date | Y | — | — |
| expected_end_date | date | Y | — | — |
| note | text | Y | — | — |
| is_demo | boolean | N | false | 演示数据标记 |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：`INDEX (user_id, created_at DESC)`；部分索引 `(user_id) WHERE is_demo = true`。计划生命周期（暂停/归档）未确认，暂不建状态列。

#### 3.2.2 `requirements`
用途：计划下的硬性条件/偏好；可暂搁、软删除。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| plan_id | uuid | N | — | FK rental_plans，RESTRICT |
| name | varchar(120) | N | — | — |
| dimension | varchar(32) | N | — | 预算/位置/通勤等 |
| description | text | Y | — | 自然语言补充 |
| constraint_type | varchar(16) | N | — | `hard`/`preference` |
| importance | smallint | Y | — | 1–3 |
| status | varchar(16) | N | 'active' | `active`/`shelved`/`deleted` |
| item_code | varchar(64) | Y | — | 关联目录代码（可选） |
| operator | varchar(8) | Y | — | `>=`/`<=`/`=`/`in`/`contains` |
| value_num | numeric(14,4) | Y | — | — |
| value_text | text | Y | — | — |
| unit | varchar(16) | Y | — | — |
| deleted_at | timestamptz | Y | — | 与 status 联动 |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：`CHECK constraint_type IN (...)`；`CHECK importance BETWEEN 1 AND 3`；`CHECK status IN (...)`；`CHECK ((status='deleted') = (deleted_at IS NOT NULL))`；`INDEX (plan_id,status)`、`(plan_id,dimension)`。

### 3.3 property

#### 3.3.1 `properties`
用途：候选房源；只承担识别与归属，业务事实在信息项。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| plan_id | uuid | N | — | FK rental_plans，RESTRICT |
| name | varchar(120) | N | — | 用户命名 |
| source_link | text | Y | — | 原链接 |
| source_channel | varchar(80) | Y | — | 平台/中介 |
| status | varchar(16) | N | 'to_learn' | `to_learn`/`considering`/`abandoned`/`signed` |
| note | text | Y | — | — |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：`CHECK status IN (...)`；`INDEX (plan_id,status)`、`(plan_id,created_at DESC)`。状态仅用户修改，无自动转换。

### 3.4 archive

#### 3.4.1 `materials`
用途：计划级原始材料；单份存储、多对象引用；删除为墓碑。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| plan_id | uuid | N | — | FK rental_plans，RESTRICT |
| title | varchar(200) | N | — | — |
| material_type | varchar(16) | N | — | `text`/`pdf`/`word`/`image`/`other` |
| origin | varchar(24) | N | — | `upload`/`communication`/`viewing`/`contract`/`other` |
| content_text | text | Y | — | 文本材料 |
| parsed_text | text | Y | — | 解析缓存（可清空） |
| storage_key | varchar(500) | Y | — | 文件对象键（可清空） |
| mime_type | varchar(120) | Y | — | — |
| byte_size | bigint | Y | — | ≥0 |
| checksum_sha256 | char(64) | Y | — | 去重/校验 |
| parse_status | varchar(32) | N | 'pending' | `pending`/`parsed`/`parse_failed`/`extraction_failed`/`stored`；`stored`=图片等仅保存、不解析、不提取 |
| parse_error | text | Y | — | — |
| uploaded_by | uuid | N | — | FK users，RESTRICT |
| deleted_at | timestamptz | Y | — | 墓碑时间 |
| content_deleted_at | timestamptz | Y | — | 内容清除时间 |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：
- `CHECK material_type IN (...)`、`origin IN (...)`、`parse_status IN (...)`。
- 未删除时至少有一种内容：`CHECK (deleted_at IS NOT NULL OR content_text IS NOT NULL OR storage_key IS NOT NULL)`。
- 删除后内容为空：`CHECK (deleted_at IS NULL OR (content_text IS NULL AND parsed_text IS NULL AND storage_key IS NULL))`。
- `INDEX (plan_id,created_at DESC)`、`(plan_id,parse_status)`、`(checksum_sha256)`。
- `UNIQUE(storage_key) WHERE storage_key IS NOT NULL`：P0 一材料一文件（`storage_key=uploads/{uuid}`），不做物理文件去重，防止删除时误删共享文件。
- **删除语义（DB 与文件分离）**：同一 DB 事务内——读取并固化 `storage_key`；置 `deleted_at`、`content_deleted_at`；清空 `content_text/parsed_text/storage_key`；`material_links` 全部活跃引用置 `unlinked_at=now()`；`source_assertions` 置 `source_status='deleted'`、`excerpt=NULL`；最后入队 `cleanup_material_file`（`enqueue_key=hash('cleanup_material_file',material_id,deleted_at)`，`payload={material_id,storage_key}`）；候选记录/元数据保留（D5/D-97）。**物理文件删除在事务提交后由 Worker 执行**，执行前再次只读校验目标仍为墓碑；文件不存在视为成功；失败按任务重试，最终 needs_manual 并记录 terminal 日志。目标检查按任务类型分支：清理任务允许目标已墓碑（阶段二 §6.5.8）。B′ 若采纳，加 `material_versions`，本表不动。

#### 3.4.2 `material_links`
用途：材料与业务对象的独立引用；解除≠删除。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| material_id | uuid | N | — | FK materials，RESTRICT |
| target_type | varchar(24) | N | — | `property`/`communication`/`viewing_record`/`viewing_observation`/`verification_task`/`issue` |
| target_id | uuid | N | — | 多态目标 |
| linked_by | uuid | N | — | FK users |
| linked_at | timestamptz | N | now() | — |
| unlinked_at | timestamptz | Y | — | 非空=已解除 |
| note | text | Y | — | — |

约束/索引：`CHECK target_type IN (...)`；部分唯一 `UNIQUE (material_id,target_type,target_id) WHERE unlinked_at IS NULL`；`INDEX (target_type,target_id,unlinked_at)`、`(material_id,unlinked_at)`。
**多态代价**：无 DB 级目标 FK；由应用在链接时校验目标存在且属同一计划；目标删除/记录删除时，应用服务将对应 link 置 `unlinked_at`；定期完整性巡检。备选方案（每目标一张 link 表）会多 5 张表，P0 不采用。

#### 3.4.3 `information_items`
用途：统一承载候选与正式信息；三维状态；多条件兄弟项。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| item_code | varchar(64) | Y | — | 目录代码；自定义为空 |
| name | varchar(120) | N | — | — |
| category | varchar(32) | N | — | 7 类之一 |
| nature | varchar(32) | N | — | 5 性质之一 |
| unit | varchar(16) | Y | — | — |
| condition_label | varchar(200) | Y | — | 适用条件（多条件） |
| group_id | uuid | Y | — | 事项组标识（属性，非对象） |
| value_text | text | Y | — | 当前展示值 |
| value_num | numeric(14,4) | Y | — | — |
| value_bool | boolean | Y | — | — |
| baseline_value_text | text | Y | — | 最后确认基线 |
| baseline_value_num | numeric(14,4) | Y | — | — |
| baseline_value_bool | boolean | Y | — | — |
| baseline_assertion_id | uuid | Y | — | FK source_assertions，DEFERRABLE |
| confirm_status | varchar(16) | N | 'pending' | `pending`/`confirmed`/`recheck`/`excluded` |
| status_before_exclusion | varchar(16) | Y | — | `pending`/`confirmed` |
| confirmed_at | timestamptz | Y | — | — |
| excluded_at | timestamptz | Y | — | — |
| version | int | N | 1 | 乐观锁 |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：
- `CHECK confirm_status IN (...)`；`CHECK status_before_exclusion IN (...)`。
- `CHECK confirm_status <> 'pending' OR baseline_assertion_id IS NULL`。
- `CHECK confirm_status NOT IN ('confirmed','recheck') OR baseline_assertion_id IS NOT NULL`。
- `CHECK confirm_status <> 'excluded' OR status_before_exclusion IS NOT NULL`。
- **基线断言归属（复合 FK）**：`source_assertions` 增加 `UNIQUE(id,item_id)`；本表增加 `FOREIGN KEY (baseline_assertion_id,id) REFERENCES source_assertions(id,item_id) DEFERRABLE INITIALLY DEFERRED`——保证基线断言属于本信息项。
- `CHECK group_id IS NULL OR condition_label IS NOT NULL`。
- 值类型互斥：`CHECK num_nonnulls(value_text,value_num,value_bool) <= 1`；基线同理。
- `INDEX (property_id,confirm_status)`、`(property_id,category)`、`(property_id,group_id)`、`(property_id,item_code)`。
- **差异状态不落列**：由 `difference_records` 未决记录派生；避免与确认状态混淆（阶段一 D-94）。`excluded` 时差异休眠由查询过滤，不改状态。

#### 3.4.4 `source_assertions`
用途：某来源对某信息项的独立陈述；来源证据与版本指向。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| item_id | uuid | N | — | FK information_items，RESTRICT |
| source_type | varchar(24) | N | — | `material`/`communication`/`viewing_observation`/`manual` |
| material_id | uuid | Y | — | FK materials，RESTRICT |
| communication_version_id | uuid | Y | — | FK communication_versions，RESTRICT |
| viewing_observation_id | uuid | Y | — | FK viewing_observations，RESTRICT |
| excerpt | text | Y | — | 原文摘录；删除时清空 |
| locator | jsonb | Y | — | 页/段/字符区间 |
| content_text | text | Y | — | 结构化值 |
| content_num | numeric(14,4) | Y | — | — |
| content_bool | boolean | Y | — | — |
| unit | varchar(16) | Y | — | — |
| condition_label | varchar(200) | Y | — | — |
| source_status | varchar(16) | N | 'available' | `available`/`deleted` |
| asserted_at | timestamptz | N | now() | 提取/录入时点 |
| asserted_by | uuid | N | — | FK users |
| agent_job_id | uuid | Y | — | FK agent_jobs，ON DELETE SET NULL |
| origin_claim_id | uuid | Y | — | FK extracted_claims，DEFERRABLE |
| revision_of | uuid | Y | — | 同源旧断言，自 FK |
| superseded_by | uuid | Y | — | 被新版本取代，自 FK |
| dedupe_key | varchar(200) | Y | — | 候选幂等键，唯一 |
| created_at | timestamptz | N | now() | — |

约束/索引：
- 来源载体 CHECK（四选一，manual 三者皆空）：
  `(material AND material_id NOT NULL AND 其余 NULL) OR (communication AND version_id NOT NULL …) OR (viewing_observation AND observation_id NOT NULL …) OR (manual AND 三者皆 NULL)`。
- `CHECK source_type='manual' OR source_status='deleted' OR excerpt IS NOT NULL`。
- `CHECK num_nonnulls(content_text,content_num,content_bool) <= 1`。
- `CHECK revision_of IS DISTINCT FROM id AND superseded_by IS DISTINCT FROM id`。
- `UNIQUE(dedupe_key)`（部分为空）——**来源证据键**：`hash(property_id,item_code,source_type,carrier_ref,normalized_content,locator)`，不含 job_id；断言写入统一 `INSERT … ON CONFLICT (dedupe_key) DO NOTHING`，跨 job 相同内容复用既有断言。
- `UNIQUE(id,item_id)`（供基线/差异复合 FK 引用）；`UNIQUE(origin_claim_id) WHERE origin_claim_id IS NOT NULL`（一条提取条目只生成一条入档断言）。
- `INDEX (item_id,source_status)`、`(material_id)`、`(communication_version_id)`、`(viewing_observation_id)`、`(agent_job_id)`、`(superseded_by)`。
- **来源版本**：沟通断言必须指向 `communication_version_id`，禁止指向可变记录；材料删除→`source_status='deleted'` 且摘录清空；手工来源无载体、恒可用（INV-20）。

#### 3.4.5 `information_history`
用途：信息项内容/状态变化统一日志（G5-08）；追加不改。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | bigserial | N | — | PK |
| item_id | uuid | N | — | FK information_items，RESTRICT |
| event_type | varchar(32) | N | — | created/confirmed/modified/recheck_entered/recheck_resolved/excluded/restored/difference_opened/difference_resolved/condition_split/source_deleted/source_revised |
| actor_user_id | uuid | Y | — | FK users，SET NULL |
| actor_type | varchar(16) | N | — | `user`/`system`/`agent` |
| before_value | jsonb | Y | — | — |
| after_value | jsonb | Y | — | — |
| before_status | varchar(16) | Y | — | — |
| after_status | varchar(16) | Y | — | — |
| related_assertion_id | uuid | Y | — | FK source_assertions，SET NULL |
| related_difference_id | uuid | Y | — | FK difference_records，SET NULL |
| reason | text | Y | — | — |
| created_at | timestamptz | N | now() | — |

约束/索引：`CHECK event_type IN (...)`；`CHECK actor_type IN (...)`；只 INSERT；`INDEX (item_id,created_at DESC)`。

#### 3.4.6 `difference_records`
用途：一次差异事件；**每个信息项最多一个未决差异**。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| item_id | uuid | N | — | FK information_items，RESTRICT |
| status | varchar(16) | N | 'open' | `open`/`resolved` |
| opened_at | timestamptz | N | now() | — |
| resolved_at | timestamptz | Y | — | — |
| resolved_by | uuid | Y | — | FK users，SET NULL |
| resolution_type | varchar(24) | Y | — | `keep_baseline`/`adopt_new`/`split_conditions` |
| resolution_note | text | Y | — | 用户解释 |
| originating_job_id | uuid | Y | — | FK agent_jobs，SET NULL |
| created_at | timestamptz | N | now() | — |

约束/索引：
- `CHECK status IN (...)`、`resolution_type IN (...)`。
- `CHECK ((status='open' AND resolved_at IS NULL AND resolution_type IS NULL) OR (status='resolved' AND resolved_at IS NOT NULL AND resolution_type IS NOT NULL))`。
- **部分唯一索引** `UNIQUE (item_id) WHERE status='open'`：从数据库层保证 S4-A“已有未决差异则并入、不重复创建”。
- `UNIQUE(id,item_id)`（供差异来源复合 FK 引用）。
- `INDEX (item_id,status)`。

#### 3.4.7 `difference_record_assertions`
用途：差异记录与断言的关联；支持多个新来源并入同一差异。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | bigserial | N | — | PK |
| difference_id | uuid | N | — | FK difference_records，ON DELETE CASCADE |
| item_id | uuid | N | — | 与所属信息项一致（双复合 FK 校验） |
| assertion_id | uuid | N | — | FK source_assertions，RESTRICT |
| role | varchar(16) | N | — | `baseline`/`challenger`/`additional` |
| added_at | timestamptz | N | now() | — |

约束/索引：`CHECK role IN (...)`；`UNIQUE(difference_id,assertion_id)`；`INDEX (assertion_id)`。
**复合 FK（保证差异与断言属于同一信息项）**：`(difference_id,item_id)→difference_records(id,item_id)`（配合 `difference_records UNIQUE(id,item_id)`）；`(assertion_id,item_id)→source_assertions(id,item_id)`（配合 `source_assertions UNIQUE(id,item_id)`）。

### 3.5 viewing

#### 3.5.1 `viewing_records`
用途：一次独立看房；清单合并存储；多次互不覆盖。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| viewed_at | timestamptz | N | — | — |
| remark | text | Y | — | 看房备注；自由文本，不拆分地点/参与人员/总体说明 |
| checklist | jsonb | N | '[]' | 清单项数组：id/text/source_type/source_ref/checked/note/order |
| checklist_generated_at | timestamptz | Y | — | 生成时点 |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：`CHECK jsonb_typeof(checklist)='array'`；`INDEX (property_id,viewed_at DESC)`。

#### 3.5.2 `viewing_observations`
用途：现场观察原文；不可变；图片经 `material_links` 关联。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| viewing_record_id | uuid | N | — | FK viewing_records，ON DELETE CASCADE |
| content | text | N | — | 原文 |
| observed_at | timestamptz | N | — | — |
| created_at | timestamptz | N | now() | — |

约束/索引：`INDEX (viewing_record_id,observed_at)`；应用层禁止 UPDATE/DELETE（随记录删除除外）。

### 3.6 communication

#### 3.6.1 `communication_records`
用途：一次沟通；原文在版本表；`current_version_no` 避免循环 FK。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| occurred_at | timestamptz | N | — | — |
| counterparty | varchar(120) | Y | — | 沟通对象，自由文本 |
| channel | varchar(16) | Y | — | `wechat`/`phone`/`offline`/`other` |
| current_version_no | int | N | 1 | 当前版本号 |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：`CHECK (channel IS NULL OR channel IN (...))`；`INDEX (property_id,occurred_at DESC)`。

#### 3.6.2 `communication_versions`
用途：沟通历史版本；不可变；断言指向提取时版本。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| record_id | uuid | N | — | FK communication_records，ON DELETE CASCADE |
| version_no | int | N | — | ≥1 |
| content | text | N | — | 原文 |
| change_type | varchar(16) | N | — | `create`/`append`/`edit` |
| change_summary | text | Y | — | — |
| created_by | uuid | N | — | FK users |
| created_at | timestamptz | N | now() | — |

约束/索引：`UNIQUE(record_id,version_no)`；`CHECK version_no >= 1`；`CHECK change_type IN (...)`；`INDEX (record_id,created_at DESC)`。

#### 3.6.3 `extracted_claims`
用途：沟通/观察的分诊提取条目；处置五态；入档回指信息项/断言。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| source_type | varchar(24) | N | — | `communication`/`viewing_observation` |
| communication_version_id | uuid | Y | — | FK communication_versions，RESTRICT |
| viewing_observation_id | uuid | Y | — | FK viewing_observations，RESTRICT |
| claim_type | varchar(16) | N | — | `condition`/`commitment`/`open_question` |
| content | text | N | — | 提取内容 |
| original_content | text | Y | — | 用户修改前内容 |
| excerpt | text | N | — | 原文摘录 |
| locator | jsonb | Y | — | — |
| confidence | numeric(4,3) | Y | — | 0–1，仅参考 |
| uncertainty_note | text | Y | — | — |
| disposition | varchar(16) | N | 'pending' | `pending`/`archived`/`issue_created`/`issue_linked`/`kept`/`ignored` |
| resulting_item_id | uuid | Y | — | FK information_items，DEFERRABLE |
| resulting_assertion_id | uuid | Y | — | FK source_assertions，DEFERRABLE |
| resulting_issue_id | uuid | Y | — | FK issues，DEFERRABLE |
| disposed_by | uuid | Y | — | FK users，SET NULL |
| disposed_at | timestamptz | Y | — | — |
| agent_job_id | uuid | Y | — | FK agent_jobs，SET NULL |
| content_hash | char(64) | N | — | 去重 |
| dedupe_key | varchar(200) | Y | — | 任务级幂等，唯一 |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：
- 来源 CHECK：communication→version_id 非空、observation 为空；viewing→observation_id 非空、version 为空。
- `CHECK claim_type IN (...)`、`CHECK disposition IN (...)`。
- 处置引用 CHECK：
  - `archived` ⇒ `resulting_item_id`/`resulting_assertion_id` 非空，`resulting_issue_id` 空；
  - `issue_created`/`issue_linked` ⇒ `resulting_issue_id` 非空，item/assertion 空；
  - `pending`/`kept`/`ignored` ⇒ 三者皆空。
- `CHECK disposition='pending' OR (disposed_by IS NOT NULL AND disposed_at IS NOT NULL)`。
- 部分唯一（**限定同轮**）：`UNIQUE(agent_job_id,content_hash) WHERE communication_version_id IS NOT NULL`；`UNIQUE(agent_job_id,content_hash) WHERE viewing_observation_id IS NOT NULL`——同一轮内同内容不重复；**跨轮每轮独立保留条目（方案 A）**，不做跨轮唯一。
- `dedupe_key` 为 job 内条目对齐键（无全局唯一）；跨轮重复内容由断言全局去重（`source_assertions.dedupe_key`）承担。
- `INDEX (property_id,disposition)`、`(agent_job_id)`；`extracted_claims.dedupe_key` 无全局唯一（方案 A）。
- **不建 `contract_eligible` 列**：合同核对资格由 `disposition`＋`claim_type` 在应用层派生（D-100：入档=档案身份；仅保留且 commitment=单方陈述；问题/忽略/待处置/已排除不参与）。避免重复存储与规则漂移。
- **方案 A（每轮保留条目）**：主动重新提取创建新 job 与新一轮条目（`agent_job_id` 指向本轮），`disposition` 由用户重新处置；来源断言经 `dedupe_key` 全局去重复用，不重复创建；已忽略/已处置旧条目保持不变。

### 3.7 issue

#### 3.7.1 `issues`
用途：待跟踪问题；三态；关闭≠解决。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| title | varchar(200) | N | — | — |
| description | text | Y | — | — |
| status | varchar(24) | N | 'tracking' | `tracking`/`resolved`/`closed_unresolved` |
| origin | varchar(24) | N | — | `manual`/`viewing`/`verification`/`claim` |
| created_by | uuid | N | — | FK users |
| resolved_at | timestamptz | Y | — | — |
| closed_at | timestamptz | Y | — | — |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：
- `CHECK status IN (...)`、`origin IN (...)`。
- `CHECK ((status='resolved') = (resolved_at IS NOT NULL))`；`CHECK ((status='closed_unresolved') = (closed_at IS NOT NULL))`；`tracking` 两者皆空。
- `INDEX (property_id,status)`、`(property_id,created_at DESC)`。

#### 3.7.2 `issue_links`
用途：问题与依据对象的多态关联。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | bigserial | N | — | PK |
| issue_id | uuid | N | — | FK issues，ON DELETE CASCADE |
| target_type | varchar(24) | N | — | `information_item`/`material`/`viewing_record`/`extracted_claim`/`verification_item` |
| target_id | uuid | N | — | 多态目标 |
| linked_at | timestamptz | N | now() | — |

约束/索引：`CHECK target_type IN (...)`；`UNIQUE(issue_id,target_type,target_id)`；`INDEX (target_type,target_id)`。目标存在性与归属由应用校验；目标删除/演示重置时由应用删除对应 link；无 DB 目标 FK，需定期巡检孤儿引用。

#### 3.7.3 `issue_logs`
用途：问题处理过程追加记录。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | bigserial | N | — | PK |
| issue_id | uuid | N | — | FK issues，ON DELETE CASCADE |
| content | text | N | — | — |
| actor_user_id | uuid | Y | — | FK users，SET NULL |
| created_at | timestamptz | N | now() | — |

约束/索引：只 INSERT；`INDEX (issue_id,created_at)`。

### 3.8 verification

#### 3.8.1 `verification_tasks`
用途：一次固定十项核对任务；任务态由 `completed_at`＋AgentJob 派生，不新增业务状态枚举。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| contract_material_id | uuid | N | — | FK materials，RESTRICT |
| created_by | uuid | N | — | FK users |
| completed_at | timestamptz | Y | — | 十项均处置后置位 |
| created_at | timestamptz | N | now() | — |

约束/索引：`INDEX (property_id,created_at DESC)`。

#### 3.8.2 `verification_items`
用途：十项逐项结果、证据快照与处置。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| task_id | uuid | N | — | FK verification_tasks，ON DELETE CASCADE |
| item_code | varchar(32) | N | — | 固定十项代码 |
| found | boolean | N | — | 是否检索到 |
| excerpt | text | Y | — | 合同摘录 |
| locator | jsonb | Y | — | — |
| archive_item_id | uuid | Y | — | FK information_items，SET NULL |
| archive_value_snapshot | jsonb | Y | — | 生成时档案值/状态 |
| claim_snapshot | jsonb | N | '[]' | 参与对照的沟通条目（id/身份/excerpt） |
| snapshot_version | smallint | N | 1 | 证据快照结构版本 |
| text_match | varchar(16) | Y | — | `match`/`mismatch`/`undetermined` |
| disposition | varchar(16) | N | 'pending' | `pending`/`accepted`/`modified`/`ignored` |
| manual_excerpt | text | Y | — | 用户手动补充 |
| disposition_note | text | Y | — | — |
| disposed_by | uuid | Y | — | FK users，SET NULL |
| disposed_at | timestamptz | Y | — | — |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：
- `CHECK item_code IN (十项代码)`；`CHECK text_match IN (...)`、`CHECK disposition IN (...)`。
- `CHECK found = false OR excerpt IS NOT NULL`（未检索到允许无摘录，N3）。
- `CHECK disposition='pending' OR (disposed_by IS NOT NULL AND disposed_at IS NOT NULL)`。
- `UNIQUE(task_id,item_code)`：每任务恰十行，防止重复。
- `INDEX (archive_item_id)`。
- **证据快照**：`archive_value_snapshot`/`claim_snapshot` 保存生成时证据，后续档案/条目变化不回溯改写；`snapshot_version` 可加（见 §9）。

### 3.9 comparison

#### 3.9.1 `comparison_plans`
| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| plan_id | uuid | N | — | FK rental_plans，RESTRICT |
| name | varchar(120) | N | — | — |
| created_by | uuid | N | — | FK users |
| created_at / updated_at | timestamptz | N | now() | — |

约束/索引：`INDEX (plan_id,created_at DESC)`。

#### 3.9.2 `comparison_plan_properties`
| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| comparison_plan_id | uuid | N | — | FK comparison_plans，CASCADE |
| property_id | uuid | N | — | FK properties，RESTRICT |
| added_at | timestamptz | N | now() | — |

约束/索引：`PRIMARY KEY (comparison_plan_id,property_id)`；`INDEX (property_id)`。应用层校验同一 `plan_id`。

#### 3.9.3 `comparison_dimensions`
| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| comparison_plan_id | uuid | N | — | FK comparison_plans，CASCADE |
| name | varchar(120) | N | — | — |
| item_code | varchar(64) | Y | — | 可选关联信息项 |
| note | text | Y | — | 纯说明文字 |
| source | varchar(16) | N | — | `default`/`custom` |
| sort_order | int | N | — | ≥0 |
| created_at | timestamptz | N | now() | — |

约束/索引：`CHECK source IN (...)`；`CHECK sort_order >= 0`；`INDEX (comparison_plan_id,sort_order)`。

#### 3.9.4 `comparison_results`
用途：一次比较的不可变快照；摘要独立。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| comparison_plan_id | uuid | N | — | FK comparison_plans，CASCADE |
| created_by | uuid | N | — | FK users |
| input_fingerprint | char(64) | N | — | 输入指纹（需求/档案/问题版本） |
| snapshot | jsonb | N | — | 维度/需求/单元格/状态徽标/未处理问题 |
| snapshot_version | smallint | N | 1 | 快照结构版本 |
| stale_at | timestamptz | Y | — | 可能过期标记 |
| stale_reason | text | Y | — | — |
| created_at | timestamptz | N | now() | — |

约束/索引：`CHECK jsonb_typeof(snapshot)='object'`；`INDEX (comparison_plan_id,created_at DESC)`。
**不可变**：`snapshot`/`created_at`/`input_fingerprint` 不允许 UPDATE；仅 `stale_at`/`stale_reason` 可更新（可由触发器限制）。

#### 3.9.5 `comparison_summaries`
用途：比较摘要的独立附属记录；重新生成新增，不覆盖。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| result_id | uuid | N | — | FK comparison_results，CASCADE |
| agent_job_id | uuid | Y | — | FK agent_jobs，SET NULL |
| summary_text | text | N | — | — |
| model | varchar(80) | Y | — | — |
| prompt_version | varchar(32) | Y | — | — |
| created_at | timestamptz | N | now() | — |

约束/索引：`INDEX (result_id,created_at DESC)`。展示取最新一条；历史保留。

### 3.10 agent

#### 3.10.1 `agent_jobs`
用途：异步提取/摘要任务；六状态＋租约/重试/幂等。

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| user_id | uuid | N | — | FK users，RESTRICT |
| plan_id | uuid | Y | — | FK rental_plans，SET NULL |
| task_type | varchar(32) | N | — | 六类任务 |
| target_type | varchar(24) | N | — | 目标类型 |
| target_id | uuid | N | — | 目标 ID |
| status | varchar(16) | N | 'queued' | 六状态 |
| attempt | int | N | 0 | ≥0 |
| max_attempts | int | N | 3 | ≥1 |
| next_attempt_at | timestamptz | Y | — | 退避重试 |
| lease_expires_at | timestamptz | Y | — | 租约 |
| worker_id | varchar(64) | Y | — | 领取者 |
| last_error | text | Y | — | 当前失败信息；成功 claim/complete 清空上一次重试遗留值 |
| error_code | varchar(32) | Y | — | 可重试分类/当前失败码；成功后清空 |
| payload | jsonb | N | — | 只读上下文引用/参数 |
| result_json | jsonb | Y | — | 任务产物（非业务事实源） |
| enqueue_key | varchar(200) | N | — | 建任务幂等键；`UNIQUE(user_id,enqueue_key)`；自动=hash(task_type,target_type,target_id)，手动=客户端 Idempotency-Key |
| prompt_version | varchar(32) | Y | — | — |
| model | varchar(80) | Y | — | — |
| tokens_in / tokens_out | int | Y | — | — |
| latency_ms | int | Y | — | — |
| started_at | timestamptz | Y | — | — |
| finished_at | timestamptz | Y | — | — |
| created_at | timestamptz | N | now() | — |

约束/索引：
- `CHECK task_type IN (...)`、`target_type IN (...)`、`status IN (...)`。
- 任务/目标匹配 CHECK（如 `extract_material`→`material`、`extract_commitments`→`communication_version`、`organize_observation`→`viewing_record`、`extract_contract_items`→`verification_task`、`summarize_comparison`→`comparison_result`、`suggest_issues`→`property`、`cleanup_material_file`→`material`）。
- `CHECK attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts`。
- `CHECK status <> 'running' OR (worker_id IS NOT NULL AND lease_expires_at IS NOT NULL)`。
- `CHECK status NOT IN ('succeeded','failed','cancelled') OR finished_at IS NOT NULL`。
- `UNIQUE(user_id,enqueue_key)`。
- 部分索引：`(status,next_attempt_at) WHERE status='queued'`；`(status,lease_expires_at) WHERE status='running'`；`INDEX (user_id,created_at DESC)`、`(target_type,target_id)`。实现迁移 `0017_extract_job_active` 另建部分唯一索引 `ux_agent_jobs_extract_target_active(target_type,target_id) WHERE task_type='extract_material' AND status IN ('queued','running')`，保证同材料最多一个 active 提取任务。
- `target_id` 为多态目标，无 DB 级 FK；应用层校验目标存在且属当前用户/计划，并定期巡检孤儿任务。**目标检查按任务类型分支**：提取类要求目标活跃；`cleanup_material_file` 要求目标已墓碑（阶段二 §6.5.8）。
- `cleanup_material_file` 的 `payload` 固化 `{material_id, storage_key}`（材料删除事务先取 key、置墓碑/清列/解链，最后在同一事务入队）；Worker 在物理删除前再次只读校验 material 仍为墓碑，失效任务不删除文件；文件不存在视为成功；失败重试至 needs_manual 并记录可观测日志。

---

## 4. 核心关系与约束

### 4.1 归属链

```
users 1─* rental_plans 1─* properties 1─* information_items 1─* source_assertions
                    │                │
                    ├─* requirements│
                    ├─* materials ──* material_links（→ property/communication/viewing/verification/issue）
                    └─* comparison_plans ─* comparison_results ─* comparison_summaries
properties 1─* viewing_records 1─* viewing_observations
properties 1─* communication_records 1─* communication_versions
properties 1─* extracted_claims
properties 1─* verification_tasks 1─* verification_items
properties 1─* issues 1─* issue_links / issue_logs
```

所有查询的租户归属经 `rental_plans.user_id` 校验；仓储查询必须带 `user_id`/`plan_id` 条件（阶段二 §9.4）。不在每张表冗余 `user_id`，避免漂移；资源级授权由应用服务沿归属链校验。

### 4.2 关键不变量与 DB 约束

| 不变量 | 实现 |
|---|---|
| 每个信息项最多一个未决差异（S4-A） | `UNIQUE(item_id) WHERE status='open'`；并发插入冲突→捕获后并入现有记录 |
| 同一材料同一目标只保留一个活跃引用 | `UNIQUE(material_id,target_type,target_id) WHERE unlinked_at IS NULL` |
| 断言来源类型与载体一致 | `CHECK` 四选一；沟通必须指向版本 |
| 入档条目与断言/信息项一一对应 | `extracted_claims` 处置 CHECK＋`source_assertions.origin_claim_id`（DEFERRABLE）＋`UNIQUE(origin_claim_id)`（可选） |
| 待确认无基线、待复核必有基线 | `information_items` CHECK |
| 已排除保留排除前状态 | `status_before_exclusion` CHECK |
| 十项恰好十行 | `UNIQUE(task_id,item_code)`＋`CHECK item_code IN (...)` |
| 比较快照不可变 | 应用层禁止 UPDATE `snapshot`；触发器/权限加固 |
| 任务状态与业务状态分离 | `agent_jobs` 独立表；业务表不含 job 状态 |
| 任务幂等 | `agent_jobs.enqueue_key` 唯一；断言/条目 `dedupe_key` 唯一 |
| 用户确认唯一入档 | 无 Agent 写正式表的 FK 路径；确认由应用状态机执行（DB 无法表达“谁可写”，由权限/服务保证） |

### 4.3 受控冗余说明（避免“同一事实重复存储”的误判）

| 冗余 | 为什么保留 | 如何防止不一致 |
|---|---|---|
| `information_items.value_*` 与 `source_assertions.content_*` | 信息项保存**经用户确认/采纳后的当前值/基线**（读模型，供档案/比较快速读取）；断言保存**来源原始陈述**（不可变）。二者语义不同（结论 vs 证据） | 仅由同一事务内的确认/入档状态机同时写入；信息项值可由 `baseline_assertion_id` 重建；禁止独立编辑 |
| `extracted_claims.content/original_content` 与入档后的 `source_assertions` | 条目保留**提取记录与用户修改前内容**；断言保存**最终入档内容**；经 `origin_claim_id` 关联 | 入档在同一事务创建断言并回写条目；原始摘录与修改痕迹保留（INV-19） |
| `verification_items.archive_value_snapshot/claim_snapshot` | 保存**生成核对时的证据快照**，后续档案/条目变化不回溯改写 | 快照不可变；`snapshot_version`；需要最新值可重新发起核对 |
| `comparison_results.snapshot` | 保存**一次比较的不可变快照**（维度/需求/单元格/状态） | 只 INSERT；仅 `stale_at` 可更新；重跑新增结果 |

结论：上述冗余均为“证据/快照 vs 当前结论”的受控分离，不是同一事实的双写；每类都有明确的写入事务与不可变边界。

### 4.4 核心 ER（简化，仅主链）

```mermaid
erDiagram
  users ||--o{ rental_plans : owns
  rental_plans ||--o{ requirements : has
  rental_plans ||--o{ properties : has
  rental_plans ||--o{ materials : has
  properties ||--o{ information_items : has
  information_items ||--o{ source_assertions : has
  information_items ||--o{ difference_records : has
  difference_records ||--o{ difference_record_assertions : links
  source_assertions ||--o{ difference_record_assertions : links
  properties ||--o{ viewing_records : has
  viewing_records ||--o{ viewing_observations : has
  properties ||--o{ communication_records : has
  communication_records ||--o{ communication_versions : has
  communication_versions ||--o{ extracted_claims : yields
  extracted_claims ||--o| information_items : archives_to
  extracted_claims ||--o| source_assertions : becomes
  properties ||--o{ issues : has
  properties ||--o{ verification_tasks : has
  verification_tasks ||--o{ verification_items : has
  rental_plans ||--o{ comparison_plans : has
  comparison_plans ||--o{ comparison_results : produces
  comparison_results ||--o{ comparison_summaries : has
  agent_jobs ||--o{ extracted_claims : produces
```

---

## 5. 数据生命周期与删除策略

| 对象/表 | 策略 | 说明 |
|---|---|---|
| users | RESTRICT | 账户删除未纳入 P0；禁用用 `status` |
| rental_plans | RESTRICT | 计划删除未纳入 P0；演示重置由服务按依赖顺序删除 |
| requirements | 软删除 | `status='deleted'`＋`deleted_at`；保留记录供快照追溯 |
| properties | 无删除 | 四态；删除能力未纳入 P0 |
| materials | **墓碑＋清理任务** | DB 事务置墓碑/清列/解链/断言 deleted/入队清理任务；物理文件由 Worker 提交后删除 |
| material_links | 解除引用 | `unlinked_at`；不删除材料；历史保留 |
| information_items | 无删除 | 排除是状态；不物理删除 |
| source_assertions | 不删除 | 材料删除→`source_status='deleted'`、摘录清空；记录保留 |
| information_history | 追加 | 不 UPDATE/DELETE |
| difference_records | 不删除 | 已解决保留；未决唯一 |
| difference_record_assertions | CASCADE | 随差异记录删除（仅演示重置/计划删除路径） |
| viewing_records | 无删除 | 多次独立；P0 无删除 |
| viewing_observations | CASCADE | 随记录（仅演示重置） |
| communication_records | 无删除 | P0 无删除 |
| communication_versions | CASCADE | 随记录；不可变 |
| extracted_claims | 不删除 | 处置终态留痕 |
| issues / issue_links / issue_logs | 无删除 / CASCADE / CASCADE | 问题不删除；子行随问题（仅演示重置） |
| verification_tasks | 无删除 | 结果保留 |
| verification_items | CASCADE | 随任务 |
| comparison_plans | 无删除 | 子行 CASCADE（仅演示重置） |
| comparison_results | 不删除 | 快照不可变；`stale_at` 可更新 |
| comparison_summaries | CASCADE | 随结果；历史摘要保留 |
| agent_jobs | 保留 30 天后硬删 | 业务表引用 `ON DELETE SET NULL`；不阻塞清理 |
| user_sessions / audit_logs | 过期/保留策略 | 会话撤销后保留 30 天；审计保留 180 天（可配置） |

**演示重置删除顺序**（一个事务，按依赖从叶到根）：`comparison_summaries → comparison_results → comparison_dimensions → comparison_plan_properties → comparison_plans → verification_items → verification_tasks → issue_logs → issue_links → issues → extracted_claims → source_assertions（需先清 difference_record_assertions）→ difference_record_assertions → difference_records → information_history → source_assertions → information_items → viewing_observations → viewing_records → communication_versions → communication_records → material_links → materials → requirements → properties → agent_jobs（target 关联）→ rental_plans`。实际实现以“先删除引用方、再删除被引用方”为准；演示数据量小，顺序删除可接受。**不使用全局 CASCADE**，避免误删真实数据。

---

## 6. 索引与查询设计

### 6.1 主要查询场景

| 场景 | 查询 | 依赖索引 |
|---|---|---|
| 个人空间计划列表 | `rental_plans WHERE user_id=? ORDER BY created_at DESC` | `(user_id,created_at DESC)` |
| 计划需求列表 | `requirements WHERE plan_id=? AND status=?` | `(plan_id,status)` |
| 房源列表 | `properties WHERE plan_id=? AND status=?` | `(plan_id,status)` |
| 材料列表/解析状态 | `materials WHERE plan_id=? ORDER BY created_at DESC` | `(plan_id,created_at DESC)`、`(plan_id,parse_status)` |
| 档案候选区 | `information_items WHERE property_id=? AND confirm_status='pending'` | `(property_id,confirm_status)` |
| 按类别看档案 | `... WHERE property_id=? AND category=?` | `(property_id,category)` |
| 信息项来源 | `source_assertions WHERE item_id=? AND source_status=?` | `(item_id,source_status)` |
| 待处理差异 | `difference_records WHERE item_id=? AND status='open'` | 部分唯一 `(item_id) WHERE status='open'` |
| 看房记录 | `viewing_records WHERE property_id=? ORDER BY viewed_at DESC` | `(property_id,viewed_at DESC)` |
| 沟通版本 | `communication_versions WHERE record_id=? ORDER BY version_no DESC` | `UNIQUE(record_id,version_no)` |
| 待处置条目 | `extracted_claims WHERE property_id=? AND disposition='pending'` | `(property_id,disposition)` |
| 问题列表 | `issues WHERE property_id=? AND status=?` | `(property_id,status)` |
| 十项结果 | `verification_items WHERE task_id=?` | `UNIQUE(task_id,item_code)` |
| 比较结果 | `comparison_results WHERE comparison_plan_id=? ORDER BY created_at DESC` | `(comparison_plan_id,created_at DESC)` |
| 摘要最新 | `comparison_summaries WHERE result_id=? ORDER BY created_at DESC LIMIT 1` | `(result_id,created_at DESC)` |
| 任务领取 | `agent_jobs WHERE status='queued' AND (next_attempt_at IS NULL OR next_attempt_at<=now()) ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED` | 部分 `(status,next_attempt_at) WHERE status='queued'` |
| 租约回收 | `... status='running' AND lease_expires_at<now()` | 部分 `(status,lease_expires_at) WHERE status='running'` |

### 6.2 部分索引与唯一索引（关键）

- `UNIQUE (item_id) WHERE status='open'` on `difference_records`——S4-A 合并规则。
- `UNIQUE (material_id,target_type,target_id) WHERE unlinked_at IS NULL` on `material_links`。
- `UNIQUE(agent_job_id,content_hash) WHERE communication_version_id IS NOT NULL`；`UNIQUE(agent_job_id,content_hash) WHERE viewing_observation_id IS NOT NULL` on `extracted_claims`（限定同轮；跨轮每轮独立保留——方案 A）。
- `UNIQUE(dedupe_key)` on `source_assertions`（来源证据键，跨 job 去重）；`extracted_claims.dedupe_key` 仅作 job 内对齐键，无全局唯一。
- `UNIQUE(user_id,enqueue_key)` on `agent_jobs`；`UNIQUE(storage_key) WHERE storage_key IS NOT NULL` on `materials`。
- `UNIQUE(id,item_id)` on `information_items`/`difference_records`（复合 FK 基准）。
- `UNIQUE(task_id,item_code)`、`UNIQUE(record_id,version_no)`、`UNIQUE(difference_id,assertion_id)`。

### 6.3 索引取舍

- 不为每个字段建索引；只覆盖上表查询与外键连接。
- 不建 JSONB GIN 索引：`snapshot`/`payload`/`checklist` 不做内容检索，只按主键读取；需要时再评估。
- `lower(email)` 唯一索引避免 `citext` 扩展。
- UUID 主键随机性可能造成插入碎片；P0 数据量小，可接受；如需优化，应用生成 UUIDv7（时间有序）再写入。

---

## 7. 事务与并发控制

### 7.1 AgentJob 领取、租约与重试

```text
BEGIN;
UPDATE agent_jobs
SET status='running', worker_id=:w,
    lease_expires_at=now()+interval '5 minutes',
    attempt=attempt+1, started_at=now()
WHERE id=(
  SELECT id FROM agent_jobs
  WHERE (status='queued' AND (next_attempt_at IS NULL OR next_attempt_at<=now()))
     OR (status='running' AND lease_expires_at<now() AND attempt < max_attempts)
  ORDER BY created_at
  FOR UPDATE SKIP LOCKED LIMIT 1
)
RETURNING *;
COMMIT;
```

- **先回收再领取**：Worker 每轮先执行 `reap_expired()`，将 `status='running' AND lease_expires_at<now() AND attempt>=max_attempts` 置 `failed`；领取 SQL 不再选中这些行（`attempt < max_attempts`），避免把已耗尽尝试的任务再执行一次。
- 租约 5 分钟；处理超 2 分钟每 60 秒续租（`WHERE id=? AND worker_id=?`）。
- 置回 `queued`（可重试）时清空 `worker_id`/`lease_expires_at`；置 `failed`/`needs_manual`/`cancelled` 时同样清空租约字段。
- 最大**总执行次数** 3 次（含首次）；`attempt`＝已开始的执行次数（1..3）；重试退避 30s、60s；第 3 次执行失败即终止。120s 仅当 `max_attempts >= 4` 时使用，P0 不使用。
- 业务写入前校验 `worker_id`/`lease_expires_at`，防止被回收后的旧 Worker 双写。
- **结果一致性**：候选/断言/条目写入＋`agent_jobs.status='succeeded'`＋`finished_at` 在同一事务；LLM 调用在事务外。
- **幂等**：`enqueue_key` 唯一防重复建任务；断言/条目写入 `ON CONFLICT (dedupe_key) DO NOTHING`；`content_hash` 部分唯一防同轮重复。
- **清理任务分支**：`cleanup_material_file` 的目标检查允许已墓碑材料；物理文件删除在 DB 提交后执行；文件不存在视为成功；失败重试至 needs_manual（§3.4.1）。

### 7.2 业务事务边界

| 用例 | 事务内容 | 隔离/锁 |
|---|---|---|
| 确认/修改后确认 | 锁信息项（`FOR UPDATE` 或 `version` 乐观锁）→校验状态机→更新 item/基线→插 History | READ COMMITTED；乐观锁 |
| 排除/恢复 | 同上；恢复回 `status_before_exclusion`；差异派生 | 同上 |
| 新冲突 | 查未决差异→无则插 Difference＋链接双方断言；有则插链接（捕获唯一冲突后重查并入） | READ COMMITTED；部分唯一索引兜底 |
| 解决差异 | 锁 Difference→更新 item/基线/条件→插 History→更新 Difference | READ COMMITTED |
| 条目入档 | 锁 Claim→建/关联 item＋断言→回写 Claim 三引用→插 History | READ COMMITTED；DEFERRABLE FK |
| 条目转问题 | 锁 Claim→建 Issue＋link→回写 Claim | READ COMMITTED |
| 生成比较 | `REPEATABLE READ` 读取需求/档案/问题→插 Result（快照） | 一致快照 |
| 生成摘要 | 读取 Result→插 Summary | READ COMMITTED |
| 十项处置 | 锁 VerificationItem→更新处置 | READ COMMITTED |
| 演示重置 | 按 §5 顺序删除 | 单事务；失败回滚 |
| 材料删除 | 墓碑＋清列＋解链＋断言 deleted＋入队清理任务（同事务） | READ COMMITTED；物理文件删除在提交后由清理任务执行 |

关键写路由（M01/M04/M05/M06/M07/M08/M09）由请求级 Session 承载，路由在构造 2xx 响应前调用 `commit_or_compensate`；提交失败回滚并执行存储补偿，不返回假成功。M08 创建/重核的十项快照使用 M04 单查询 items 与 EXISTS link，不把请求事务改为 REPEATABLE READ；仍按 READ COMMITTED 的语句时点读取。M10 `generate` 使用独立 REPEATABLE READ 会话。

### 7.3 并发与竞态

- 信息项用户操作：`version` 乐观锁；冲突返回 409，前端刷新。
- 同一信息项并发开差异：部分唯一索引 `(item_id) WHERE status='open'`；第二个事务捕获 `unique_violation` 后查询现有记录并插入 `difference_record_assertions`（S4-A“并入”）。
- 同一材料并发删除：`materials.deleted_at` 条件更新（`WHERE deleted_at IS NULL`），幂等。
- 同一任务重复领取：`FOR UPDATE SKIP LOCKED`＋状态条件；重复执行由 `enqueue_key`/候选 `dedupe_key` 兜底。
- 比较结果写入：快照只 INSERT；过期标记用 `stale_at` 条件更新，不碰 `snapshot`。
- 软删除/墓碑：业务实体（材料、需求）不提供物理删除；`verification_items.archive_item_id/disposed_by` 与 `extracted_claims.disposed_by` 的 `SET NULL` 与 CHECK 冲突，直接硬删除会被数据库拒绝。生产 Service/Repository/路由中没有用户/计划/房源/信息项/Claim/核对实体的硬删除路径；未来清理必须走显式解链/软删流程。

### 7.4 追加/不可变保护

- `information_history`、`issue_logs`、`communication_versions`：应用角色仅 `INSERT/SELECT`；或 `BEFORE UPDATE OR DELETE` 触发器抛异常。
- `comparison_results`：仅允许更新 `stale_at/stale_reason`；`snapshot/created_at/input_fingerprint` 由触发器保护。
- `audit_logs`：仅 INSERT；应用角色无 UPDATE/DELETE。

---

## 8. 初始化与迁移策略

### 8.1 模型组织

- `app/db/base.py`：`DeclarativeBase`＋`MetaData(naming_convention=...)`（统一约束/索引命名）。
- 每模块 `app/modules/<module>/models.py` 定义本模块表；跨模块 FK 以字符串表名引用，避免 import 循环。
- 枚举常量：`app/domain/constants.py`（信息项目录、十项代码、状态值）；DB 不建 enum 类型，CHECK 使用常量清单生成。
- 共享类型：`UUID`、`TIMESTAMPTZ`、`JSONB`、`Numeric(14,4)` 在 `app/db/types.py` 统一。

### 8.2 Alembic

- `alembic/`：`env.py` 读取 `DATABASE_URL_MIGRATOR`（迁移/owner 角色）；`target_metadata` 汇总各模块 metadata。
- 初始迁移 `0001_sprint0_base` 建立基础表，29 张业务表由 `0001–0017` 单链增量创建（0016 role grants、0017 active extract 部分唯一索引）。
- 开发：`alembic revision --autogenerate` 后人工审查（尤其部分索引、CHECK、DEFERRABLE FK，autogenerate 可能不完整）。
- 部署：`alembic upgrade head` 先于 api/worker 启动；失败即停，不回滚已提交迁移（按版本修复）。
- 禁止生产 `create_all()`；测试可用迁移建库。

### 8.3 初始数据与种子

- 无全局字典表；十项/目录代码在代码常量中，迁移不插入。
- 演示数据：`scripts/seed_demo.py` 创建 `is_demo=true` 的计划及房源、材料、冲突、看房、问题、承诺、合同；重置按 §5 顺序删除该用户演示计划。
- 管理员账号：部署时通过 CLI/环境变量创建，不写入迁移。
- 测试：每个测试会话 `alembic upgrade head`；用例内事务回滚；固定 fixture 生成用户/计划/房源。

### 8.4 环境与备份

- `DATABASE_URL`、连接池 `pool_size=5`、`pool_pre_ping=true`、`statement_timeout` 可配置。
- 生产每日 `pg_dump`，保留 7 天；迁移前额外备份；恢复演练一次。
- 测试/生产同 PostgreSQL 大版本；SQLite 仅可用于极轻量单测，但不验证 JSONB/部分索引/`SKIP LOCKED`，不推荐。

### 8.5 数据库角色与不可变保护（双角色）

- **`migrator`**：执行 Alembic 迁移；表 owner。
- **`app`**：运行期角色；按表最小 DML。**必须与 owner/migrator 分离**——表 owner 天然绕过权限，若 `app` 即 owner，列级保护完全失效。

授权规则（先 REVOKE 后 GRANT，示例）：

```sql
REVOKE UPDATE, DELETE ON comparison_results FROM app;
GRANT SELECT, INSERT ON comparison_results TO app;
GRANT UPDATE (stale_at, stale_reason) ON comparison_results TO app;
```

PostgreSQL 支持列级 `GRANT UPDATE(col,...)`：未列出的列不可更新，全列 UPDATE 语句整体失败。SQLAlchemy 的 unit-of-work 按脏字段生成 SET 列表，兼容列级权限；禁止全列 UPDATE 写法。

| 表 | `app` 可 UPDATE 的列 | 追加/只读 |
|---|---|---|
| `comparison_results` | `stale_at, stale_reason` | 其余不可变 |
| `verification_items` | `found, excerpt, locator, archive_item_id, archive_link_status, archive_value_snapshot, text_match, disposition, manual_excerpt, disposition_note, disposed_by, disposed_at, updated_at` | 证据快照列（`claim_snapshot`、`snapshot_version`、`item_code`）不可变 |
| `source_assertions` | `source_status, excerpt, superseded_by` | 陈述内容/载体/时点不可变 |
| `information_history` | 无 UPDATE（仅 SELECT/INSERT） | 追加 |
| `issue_logs` | 无 UPDATE（仅 SELECT/INSERT） | 追加 |
| `comparison_summaries` | 无 UPDATE（仅 SELECT/INSERT） | 追加 |
| `communication_versions` | 无 UPDATE（仅 SELECT/INSERT） | 追加 |
| `viewing_observations` | 无 UPDATE（仅 SELECT/INSERT） | 追加 |
| `materials` | `parse_status, parse_error, deleted_at, content_deleted_at`＋删除事务清空列 | 墓碑后内容不可复活 |

- **级联删除/演示重置**：列级 UPDATE 权限不影响 DELETE；追加表的 DELETE 由 `migrator`/`admin` 角色执行，演示重置以受控脚本运行。
- **W1/D-4 例外（2026-12-06 负责人批准）**：已验收 M10 的 CMP-04/CMP-06 会对配置行执行硬删除，`app` 仅额外拥有 `comparison_dimensions`、`comparison_plan_properties` 两张表的 DELETE；其余业务表仍无 DELETE。
- **W1/D-5 补齐（2026-12-06 负责人批准）**：`verification_items` 的实际 UPDATE 列增加 `found, excerpt, locator, archive_link_status, archive_value_snapshot, updated_at`，否则 M08 Agent 回调/处置/关联在 app 角色下无法写入；证据快照列仍不可变。
- 集成测试：尝试 UPDATE 不可变列/DELETE 追加表应失败；M10 两张配置表的 DELETE 是唯一例外。

---

## 9. 风险与待决策事项

### 9.1 风险

| 风险 | 影响 | 应对 |
|---|---|---|
| 29 表对 3 人团队偏多 | 开发/迁移成本 | 按模块 owner 分工；先建 archive/communication/comparison 主链，再补支撑表；迁移按模块拆分 |
| 多态外键（material_links/issue_links）无 DB 目标 FK | 可能产生孤儿引用 | 应用层校验＋定期完整性巡检；如问题严重，改每目标一张 link 表（成本+5 表） |
| JSONB 快照结构演进 | 旧结果读取失败 | `snapshot_version`＋读取时校验/迁移；快照只增不改 |
| 追加表被误更新 | 历史失真 | 权限/触发器保护；代码审查 |
| 演示重置漏删表 | 重置失败/残留 | 固定删除顺序＋集成测试；失败回滚 |
| 用户隔离仅应用层 | 越权风险 | 仓储统一 `user_id/plan_id` 过滤＋越权测试；后续可评估 RLS |
| UUID 随机主键碎片 | 写入性能 | P0 量小可接受；可选 UUIDv7 |
| 材料替换 B′ 未定 | 未来加版本表 | 不改现有表；新增 `material_versions`＋`source_assertions.material_version_id` |
| C6 映射未定 | 比较展示待定 | 快照存原始值与状态徽标；映射在应用层，`snapshot_version` 兜底 |
| 需求历史未建表 | 独立追溯缺失 | 快照已覆盖 P0；如后续要求，新增 `requirement_history` |

### 9.2 待项目组决策（仅既有事项）

1. **B′ 材料替换 P0/P1**：决定是否新增 `material_versions`；当前 P0 不建，表结构已留扩展说明。
2. **C6 比较状态映射**：决定比较单元格的展示映射；数据库只存原始值与状态徽标，不受影响。

> 其余（表数量、UUID、JSONB 范围、软删除、索引、迁移）属建模/技术建议，已在本稿确定，不需要逐项表决。

### 9.3 暂缓/后续

- `requirement_history` 独立表（若业务确认需要）。
- 字段级隐私擦除、计划/账户删除的数据生命周期。
- RLS/行级安全（P0 用应用层归属校验）。
- `material_versions`（B′ 采纳后）。
- `agent_job_events` 细粒度任务审计（P1，当前 `last_error`＋日志足够）。
- `comparison_results.snapshot` 的 JSON Schema 版本迁移工具（P1）。
