/**
 * RentMate API 类型定义
 *
 * 唯一规范来源：API_OPENAPI_V1.yaml（仓库根目录）
 *   - OpenAPI 3.1.0，info.version "1.0.0"，契约 v1（2026-11-26，P0 已冻结）
 *   - 派生范围：components.schemas 全部 25 个 Schema + inline 嵌套对象的命名类型
 *   - 枚举中文文案见 ./enums.ts（依据 ENUM_DICTIONARY_V1）
 *
 * 维护规则：
 *   1. 本文件只依据 OpenAPI 派生，不得依据 mock fixtures 或页面需求增删字段；
 *      实现中若发现与契约有偏差，以契约为准并回写契约（docs/development/开发准备总览.md §1）。
 *   2. 契约（yaml）变更时重新派生本文件，并同步检查 ./enums.ts 与 mock 层。
 *   3. 派生规则：required → 必填；非 required → 可选（?:）；type:[T,"null"] → T|null；
 *      enum → 字面量联合；oneOf → 联合类型；allOf → 交叉类型；空 Schema {} → unknown；
 *      format(uuid/date-time/email) → string；integer/int64 → number。禁止 any。
 *
 * 命名映射：schema `Error` → `ApiError`（避免与 TS 全局 Error 冲突）；其余与 Schema 同名。
 *
 * 2026-12-06 对齐记录（origin/dev/backend a25543d，最新契约 77 operations）：
 *   - Material 增加 material_type；parse_status 增加 stored；
 *   - Claim 增加 created_at/current_round/target_item_code/target_item_name/agent_job_id；列表改为 ClaimPage；
 *   - dispose archive 改为显式 target_item_id/new_item + 类型化 value + 二次确认；
 *   - Issue.created_at 可选、logs.id 改为 int64；列表补充分页；
 *   - Verification 增加 archive_link_status/status=closed/recheck/archive-link/unlinked_claims；
 *   - Comparison 行增加 condition_label；Result 的 stale_reason/open_issue_count 必填；
 *   - Admin 增加 AdminJobSummary/AdminJobPage；演示数据重置已从契约移除（仅 Mock 开发工具保留）。
 * 本地 API_OPENAPI_V1.yaml 尚未合入这些契约更新；本文件不擅自修改共享契约。
 */

/** uuid 格式字符串（yaml 中 format: uuid） */
export type Uuid = string

/* ---------------------------------------------------------------------------
 * 枚举字面量联合（与 OpenAPI enum 一一对应；schemas 区共 36 处 enum 字段，
 * 其中 ResultCell.source_status 与 Item.source_status 同值集，复用同一类型）
 * ------------------------------------------------------------------------- */

/** 统一错误码（schema: Error.code；前端按 code 分支，展示用服务端 message） */
export type ErrorCode =
  | "AUTH_REQUIRED"
  | "AUTH_EXPIRED"
  | "REGISTRATION_DISABLED"
  | "CSRF_INVALID"
  | "OVERREACH"
  | "NOT_FOUND"
  | "VALIDATION_FAILED"
  | "VERSION_CONFLICT"
  | "STATE_ILLEGAL"
  | "IDEMPOTENT_REPLAY"
  | "JOB_FAILED"
  | "PAYLOAD_TOO_LARGE"
  | "UNSUPPORTED_FORMAT"
  | "INTERNAL_ERROR"

/** 用户角色（ENUM_DICTIONARY §1） */
export type UserRole = "user" | "admin"

/** 需求类型（ENUM_DICTIONARY §2） */
export type RequirementKind = "hard" | "preference"

/** 需求状态（ENUM_DICTIONARY §2；shelved → active 本期返回 409） */
export type RequirementStatus = "active" | "shelved" | "deleted"

/** 需求重要度：yaml 为 integer（minimum 1, maximum 3，yaml:149），字面量收窄依据 ENUM_DICTIONARY §2 */
export type RequirementImportance = 1 | 2 | 3

/** 房源状态（ENUM_DICTIONARY §3；四态只由用户修改） */
export type PropertyStatus = "to_learn" | "considering" | "abandoned" | "signed"

/** 材料来源（ENUM_DICTIONARY §4） */
export type MaterialOrigin = "upload" | "communication" | "viewing" | "contract" | "other"

/** 材料类型（OpenAPI Material.material_type；后端始终返回，旧客户端可不依赖） */
export type MaterialType = "text" | "pdf" | "word" | "image" | "other"

/** 材料解析状态（ENUM_DICTIONARY §4；技术状态与确认状态三层分离）
 *  stored＝图片等仅保存材料：不解析、不提取、无 AgentJob。 */
export type MaterialParseStatus =
  | "pending"
  | "parsed"
  | "parse_failed"
  | "extraction_failed"
  | "stored"

/** 信息项值类型（ENUM_DICTIONARY §5；由值列派生，不是库列） */
export type ItemValueType = "text" | "number" | "boolean" | "enum"

/** 信息项确认状态（ENUM_DICTIONARY §5；三维状态之一，不得合并） */
export type ItemConfirmStatus = "pending" | "confirmed" | "recheck" | "excluded"

/** 信息项来源聚合状态（ENUM_DICTIONARY §5；三维状态之一） */
export type ItemSourceStatus = "available" | "partial_deleted" | "unavailable"

/** 断言来源类型（ENUM_DICTIONARY §5；communication 的载体是沟通版本 id） */
export type AssertionSourceType = "material" | "communication" | "viewing_observation" | "manual"

/** 断言角色（ENUM_DICTIONARY §6；差异所含断言必填，信息项详情里的断言可省略） */
export type AssertionRole = "baseline" | "challenger" | "additional"

/** 断言来源可用状态（yaml:252；ENUM_DICTIONARY 未提供文案，见实施报告遗留问题） */
export type AssertionSourceStatus = "available" | "deleted"

/** 历史事件类型（yaml:263 共 12 值；ENUM_DICTIONARY 未提供文案，见实施报告遗留问题） */
export type HistoryEventType =
  | "created"
  | "confirmed"
  | "modified"
  | "recheck_entered"
  | "recheck_resolved"
  | "excluded"
  | "restored"
  | "difference_opened"
  | "difference_resolved"
  | "condition_split"
  | "source_deleted"
  | "source_revised"

/** 历史操作者（ENUM_DICTIONARY §5） */
export type HistoryActor = "user" | "system" | "agent"

/** 差异状态（ENUM_DICTIONARY §6；同一信息项至多一条 open） */
export type DifferenceStatus = "open" | "resolved"

/** 差异存储处置码（ENUM_DICTIONARY §6；open 时必须为空，含存疑；动作码不出现在此字段） */
export type DifferenceResolutionType = "keep_baseline" | "adopt_new" | "split_conditions"

/** 条目类型（ENUM_DICTIONARY §8） */
export type ClaimType = "condition" | "commitment" | "open_question"

/** 条目处置（ENUM_DICTIONARY §8；六值） */
export type ClaimDisposition =
  | "pending"
  | "archived"
  | "issue_created"
  | "issue_linked"
  | "kept"
  | "ignored"

/** 条目来源类别（ENUM_DICTIONARY §8） */
export type ClaimSourceKind = "communication" | "viewing_observation"

/** 看房清单项来源（ENUM_DICTIONARY §8；pending_item 与 difference_item 同属第三类） */
export type ChecklistItemSourceType =
  | "requirement"
  | "confirmed_item"
  | "pending_item"
  | "difference_item"

/** 沟通渠道（ENUM_DICTIONARY §8；yaml 中枚举数组含 null） */
export type CommunicationChannel = "wechat" | "phone" | "offline" | "other"

/** 问题状态（ENUM_DICTIONARY §9；关闭 ≠ 解决，resolved → closed_unresolved 返回 409） */
export type IssueStatus = "tracking" | "resolved" | "closed_unresolved"

/** 问题依据目标类型（ENUM_DICTIONARY §9；存储码是 extracted_claim，不是 claim） */
export type IssueLinkTargetType =
  | "information_item"
  | "material"
  | "viewing_record"
  | "extracted_claim"
  | "verification_item"

/** 合同核对固定十项代码（ENUM_DICTIONARY §10；固定十项，不得追加） */
export type VerificationItemCode =
  | "rent"
  | "deposit"
  | "payment_cycle"
  | "other_fees"
  | "lease_term"
  | "handover"
  | "repair"
  | "usage_limit"
  | "early_exit"
  | "deposit_refund"

/** 核对字面比对结果（ENUM_DICTIONARY §10；found=false 时必须为 null） */
export type VerificationTextMatch = "match" | "mismatch" | "undetermined"

/** 核对处置存储码（ENUM_DICTIONARY §10；动作 manual 写入摘录后存储为 modified） */
export type VerificationDisposition = "pending" | "accepted" | "modified" | "ignored"

/** 核对证据角色（最新契约只保留两个参与角色；excluded 不再返回） */
export type VerificationEvidenceRole = "archive" | "communication_claim"

/** 核对任务状态（最新契约新增 closed：用户重核替代旧任务） */
export type VerificationTaskStatus = "processing" | "completed" | "closed"

/** 比较维度来源（ENUM_DICTIONARY §11） */
export type ComparisonDimensionSource = "default" | "custom"

/** 比较信息状态（ENUM_DICTIONARY §11；五值保留，本期不主动产出 not_applicable） */
export type ComparisonInfoStatus = "confirmed" | "pending" | "no_info" | "difference" | "not_applicable"

/** 比较匹配状态（ENUM_DICTIONARY §11；仅在存在对应需求时返回） */
export type ComparisonMatchStatus = "match" | "mismatch" | "undetermined"

/** 过期原因（yaml:510；ENUM_DICTIONARY 未提供文案，见实施报告遗留问题） */
export type StaleReason = "requirement_changed" | "item_changed" | "dimension_changed"

/** Agent 任务类型（ENUM_DICTIONARY §12；summarize_comparison/suggest_issues 为 P1 暂缓） */
export type JobTaskType =
  | "extract_material"
  | "extract_commitments"
  | "organize_observation"
  | "extract_contract_items"
  | "summarize_comparison"
  | "cleanup_material_file"
  | "suggest_issues"

/** Agent 任务状态（ENUM_DICTIONARY §12；succeeded 仅表示候选已落库，不代表已确认） */
export type JobStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "needs_manual"
  | "cancelled"

/* ---------------------------------------------------------------------------
 * 通用结构
 * ------------------------------------------------------------------------- */

/** 统一错误响应包络（schema: Error；依据 ERROR_CODE_V1，前端按 code 分支不解析 message） */
export interface ApiError {
  code: ErrorCode
  message: string
  /** 空 Schema {} → unknown；字段级错误或补充上下文，结构按接口区分 */
  details?: unknown
  request_id: string
}

/** 分页元信息（列表响应通用） */
export interface PageMeta {
  page: number
  size: number
  total: number
}

/* ---------------------------------------------------------------------------
 * 身份
 * ------------------------------------------------------------------------- */

/** 当前用户（schema: User） */
export interface User {
  id: Uuid
  email: string
  display_name: string
  role: UserRole
  created_at: string
}

/* ---------------------------------------------------------------------------
 * 计划与需求
 * ------------------------------------------------------------------------- */

/** 租房计划（schema: Plan；名称 1–80 字） */
export interface Plan {
  id: Uuid
  name: string
  city?: string | null
  area?: string | null
  note?: string | null
  is_demo: boolean
  /** 派生计数，仅统计 active 需求 */
  requirement_count: number
  /** 派生计数 */
  property_count: number
  created_at: string
  updated_at: string
}

/** 需求（schema: Requirement；对应阶段四 constraint_type/description/value_num 列名映射） */
export interface Requirement {
  id: Uuid
  plan_id: Uuid
  name: string
  content?: string | null
  kind: RequirementKind
  /** 1–32 字（yaml: minLength 1, maxLength 32） */
  dimension: string
  unit?: string | null
  /** 不设枚举；无法解释时比较匹配为 undetermined */
  operator?: string | null
  value_number?: number | null
  value_text?: string | null
  /** 开放目录，未知代码不拒收，不自动匹配核对十项 */
  item_code?: string | null
  importance?: RequirementImportance | null
  status: RequirementStatus
  created_at: string
  updated_at: string
}

/* ---------------------------------------------------------------------------
 * 房源与档案
 * ------------------------------------------------------------------------- */

/** 房源（schema: Property） */
export interface Property {
  id: Uuid
  plan_id: Uuid
  name: string
  source_channel?: string | null
  source_url?: string | null
  status: PropertyStatus
  /** 派生计数 */
  material_count: number
  pending_item_count: number
  open_issue_count: number
}

/** 档案四分区计数（schema: PropertyOverview.sections） */
export interface PropertyOverviewSections {
  pending: number
  confirmed: number
  recheck: number
  excluded: number
}

/** 档案徽标汇总（schema: PropertyOverview.badges） */
export interface PropertyOverviewBadges {
  difference: number
  recheck: number
  source_unavailable: number
}

/** 档案总览（schema: PropertyOverview；独立聚合结构，不继承 Property） */
export interface PropertyOverview {
  property_id: Uuid
  sections: PropertyOverviewSections
  badges: PropertyOverviewBadges
}

/* ---------------------------------------------------------------------------
 * 材料与信息项
 * ------------------------------------------------------------------------- */

/** 材料（schema: Material；材料属计划 plan_id，上传路径挂 properties 仅鉴权便捷） */
export interface Material {
  id: Uuid
  plan_id: Uuid
  origin: MaterialOrigin
  /** 后端始终返回；旧客户端可不依赖（OpenAPI 未列入 required） */
  material_type?: MaterialType
  /** 仅展示用名称，非落盘键 */
  original_filename: string
  mime_type: string
  /** ≤ 20MB */
  byte_size: number
  parse_status: MaterialParseStatus
  /** stored 时为 null */
  parse_error?: string | null
  /** 墓碑标记；is_deleted=true 后原文返回 404 */
  is_deleted: boolean
  /** 最近一次提取任务；oneOf [Job, null] */
  latest_job?: Job | null
  created_at: string
}

/** 材料引用目标六类型（ENUM_DICTIONARY §4 material_link.target_type） */
export type MaterialLinkTargetType =
  | "property"
  | "communication"
  | "viewing_record"
  | "viewing_observation"
  | "verification_task"
  | "issue"

/** 材料引用（API-MAT-05 impact.links 内联结构；无独立 GET links DTO） */
export interface MaterialLink {
  target_type: MaterialLinkTargetType
  target_id: Uuid
  label?: string | null
}

/** 删除影响预览（API-MAT-05；契约内联结构） */
export interface MaterialImpact {
  material_id: Uuid
  links: MaterialLink[]
  affected_items: { will_clear: number; will_keep: number }
  will_clear_assertions: number
}

/** 上传／粘贴材料响应（API-MAT-02 202：{material, job}） */
export interface MaterialUploadResult {
  material: Material
  job: Job | null
}

/** 建立材料引用请求体（API-MAT-09） */
export interface MaterialLinkCreateInput {
  target_type: MaterialLinkTargetType
  target_id: Uuid
}

/** 核对任务列表项（API-VER-02 GET；最新契约含 closed 与替代链） */
export interface VerificationTaskSummary {
  id: Uuid
  material_id: Uuid
  status: VerificationTaskStatus
  closed_reason?: "user_recheck" | null
  supersedes_task_id?: Uuid | null
}

/** 原文定位（Assertion.locator / VerificationItem.locator 共用形状；对象可空，字段均可空） */
export interface Locator {
  page?: number | null
  char_start?: number | null
  char_end?: number | null
}

/** 信息项（schema: Item；三维状态 confirm_status/has_open_difference/source_status 分别暴露） */
export interface Item {
  id: Uuid
  property_id: Uuid
  /** 开放目录，未知代码原样返回，不匹配到核对十项 */
  item_code?: string | null
  name: string
  /** 自由字符串，不是 item_code */
  category: string
  /** 非空，不设五值闭集 */
  nature: string
  value_type: ItemValueType
  value_text?: string | null
  value_number?: number | null
  value_unit?: string | null
  value_bool?: boolean | null
  /** 多条件兄弟项的适用条件 */
  condition_label?: string | null
  /** 事项组 */
  group_id?: Uuid | null
  confirm_status: ItemConfirmStatus
  /** 派生字段，非存储 */
  has_open_difference: boolean
  source_status: ItemSourceStatus
  /** 基线四字段仅 confirmed/recheck 有值 */
  baseline_value_text?: string | null
  baseline_value_number?: number | null
  baseline_value_bool?: boolean | null
  baseline_value_unit?: string | null
  assertion_count: number
  /** 乐观锁 */
  version: number
  updated_at: string
}

/** 断言（schema: Assertion；来源摘录） */
export interface Assertion {
  id: Uuid
  item_id: Uuid
  source_type: AssertionSourceType
  /** 载体 id；沟通时为版本 id；manual 为空 */
  carrier_id?: Uuid | null
  role?: AssertionRole
  /** 原文摘录；来源已删除时为 null */
  excerpt?: string | null
  locator?: Locator | null
  source_status: AssertionSourceStatus
  /** 是否当前基线来源 */
  is_baseline: boolean
}

/** 待复核值快照（GET /items/{iid} 内联 recheck_context.baseline） */
export interface RecheckValueSnapshot {
  value_text?: string | null
  value_number?: number | null
  value_bool?: boolean | null
  value_unit?: string | null
}

/** 待复核摘录快照（GET /items/{iid} 内联 recheck_context.before/after） */
export interface RecheckExcerptSnapshot extends RecheckValueSnapshot {
  excerpt?: string | null
}

/** 待复核上下文（仅 confirm_status=recheck 的详情返回） */
export interface RecheckContext {
  baseline: RecheckValueSnapshot
  source: { source_type: AssertionSourceType; carrier_id?: Uuid | null }
  before: RecheckExcerptSnapshot
  after: RecheckExcerptSnapshot
}

/** 信息项详情响应（GET /items/{iid} 的 Item + assertions + recheck_context） */
export interface ItemDetail extends Item {
  assertions?: Assertion[]
  recheck_context?: RecheckContext | null
}

/** POST /items/{iid}/confirm 的 value 字段（契约只开放文本/数值/单位） */
export interface ItemValueInput {
  value_text?: string | null
  value_number?: number | null
  value_unit?: string | null
}

/**
 * POST /properties/{pid}/items 手动录入请求体（契约 ITEM-02）
 *
 * 契约必填 name/category/nature/value_type；值只开放 value_text/value_number/value_unit，
 * 不声明 value_bool：boolean/enum 也以文本录入。item_code 为可选开放目录字段。
 */
export interface ManualItemCreateInput {
  name: string
  category: string
  nature: string
  value_type: ItemValueType
  item_code?: string | null
  value_text?: string | null
  value_number?: number | null
  value_unit?: string | null
  condition_label?: string | null
}

/** POST /items/{iid}/recheck 的 payload 值字段（OpenAPI 已定义，含 boolean） */
export interface RecheckValueInput {
  value_text?: string | null
  value_number?: number | null
  value_bool?: boolean | null
  value_unit?: string | null
}

/** POST /items/{iid}/recheck 的 split 单侧内容；name 仅兄弟项使用 */
export interface RecheckSplitSideInput extends RecheckValueInput {
  condition_label: string
  name?: string | null
}

/** POST /items/{iid}/recheck 的 split payload（原项 + 兄弟项） */
export interface RecheckSplitPayload {
  original: RecheckSplitSideInput
  sibling: RecheckSplitSideInput
}

/* ---------------------------------------------------------------------------
 * 历史
 * ------------------------------------------------------------------------- */

/** 历史值快照（History.before_value / after_value 共用形状；对象可空） */
export interface HistoryValueSnapshot {
  excerpt?: string | null
  value_text?: string | null
  value_number?: number | null
  value_bool?: boolean | null
  value_unit?: string | null
}

/** 信息项变更历史（schema: History；id 为 bigserial 整数，不是 UUID） */
export interface History {
  /** int64 整数（yaml: format int64） */
  id: number
  item_id: Uuid
  event_type: HistoryEventType
  before_value?: HistoryValueSnapshot | null
  after_value?: HistoryValueSnapshot | null
  actor: HistoryActor
  created_at: string
}

/* ---------------------------------------------------------------------------
 * 差异
 * ------------------------------------------------------------------------- */

/** 差异断言：allOf [Assertion, { required: [role] }]（yaml:296-299）→ 交叉类型，role 必填 */
export type DifferenceAssertion = Assertion & { role: AssertionRole }

/** 差异（schema: Difference） */
export interface Difference {
  id: Uuid
  item_id: Uuid
  status: DifferenceStatus
  /** 存储码；open 时为 null。动作码不出现在此字段 */
  resolution_type?: DifferenceResolutionType | null
  resolution_note?: string | null
  /** 每条必须带 role（allOf 约束） */
  assertions: DifferenceAssertion[]
  opened_at: string
  resolved_at?: string | null
}

/* ---------------------------------------------------------------------------
 * 提取条目（看房/沟通共用）
 * ------------------------------------------------------------------------- */

/** 沟通/看房提取条目（schema: Claim；created_at/current_round 为最新契约字段） */
export interface Claim {
  id: Uuid
  property_id: Uuid
  claim_type: ClaimType
  content?: string
  /** 原文摘录 */
  excerpt?: string | null
  /** 用户修改后保留原文的标记 */
  content_modified?: boolean
  disposition: ClaimDisposition
  source_kind?: ClaimSourceKind
  /** communication → 沟通版本 id；viewing_observation → 观察 id */
  source_id?: Uuid
  /** 处置后回指 */
  resulting_item_id?: Uuid | null
  resulting_issue_id?: Uuid | null
  available_for_verification: boolean
  /** Agent 对齐提示，不是已关联事项 */
  target_item_code?: string | null
  target_item_name?: string | null
  condition_label?: string | null
  /** 产生该 Claim 的提取轮次；历史轮只读 */
  agent_job_id?: Uuid | null
  created_at: string
  /** 是否为来源当前轮；只有当前轮可处置 */
  current_round: boolean
}

/** 提取条目分页响应（默认当前轮；历史需显式请求） */
export interface ClaimPage {
  items: Claim[]
  total: number
  current_job_id?: Uuid | null
}

/** POST /claims/{clid}/dispose 的五档动作（OpenAPI API-CLAIM-01） */
export type ClaimDisposeAction = "archive" | "create_issue" | "link_issue" | "keep" | "ignore"

/** 入档时的明确最终值：text/number/bool 三选一，content 不作为兜底 */
export interface ArchiveValueInput {
  value_text?: string | null
  value_number?: number | null
  value_bool?: boolean | null
  value_unit?: string | null
}

/** 入档新建信息项时由用户显式选择的元数据 */
export interface ArchiveNewItemInput {
  item_code?: string | null
  name: string
  category: string
  nature: string
  value_type: ItemValueType
  unit?: string | null
  condition_label?: string | null
  group_id?: Uuid | null
}

/** 入档分支请求体（archive 必须且只能指定 target_item_id 或 new_item 之一） */
export interface ClaimArchiveDisposeInput {
  action: "archive"
  content?: string | null
  target_item_id?: Uuid | null
  new_item?: ArchiveNewItemInput | null
  value: ArchiveValueInput
  expected_item_version?: number | null
  confirm_replace?: boolean
}

/** 非入档分支请求体 */
export interface ClaimOtherDisposeInput {
  action: "create_issue" | "link_issue" | "keep" | "ignore"
  content?: string | null
  value?: unknown
  issue_id?: Uuid | null
}

/** POST /claims/{clid}/dispose 请求体（action 判别联合） */
export type ClaimDisposeInput = ClaimArchiveDisposeInput | ClaimOtherDisposeInput

/* ---------------------------------------------------------------------------
 * 看房与沟通
 * ------------------------------------------------------------------------- */

/** 看房清单项（schema: ChecklistItem） */
export interface ChecklistItem {
  id: Uuid
  text: string
  source_type: ChecklistItemSourceType
  /** 来源引用：requirement → 需求 id；其余三类 → 信息项 id */
  source_ref?: Uuid | null
  checked: boolean
  note?: string | null
  order: number
}

/** 看房观察（schema: Viewing.observations.items；只增不改） */
export interface ViewingObservation {
  id: Uuid
  content: string
  created_at: string
}

/** 看房记录（schema: Viewing；MD §3.9 漏列的 remark 以 yaml:344 为准） */
export interface Viewing {
  id: Uuid
  property_id: Uuid
  viewed_at: string
  remark?: string | null
  checklist: ChecklistItem[]
  observations?: ViewingObservation[]
}

/** 沟通版本（schema: Communication.current_version / versions.items 共用形状；版本不可变） */
export interface CommunicationVersion {
  id: Uuid
  version_no: number
  content: string
  created_at: string
}

/** 沟通记录（schema: Communication） */
export interface Communication {
  id: Uuid
  property_id: Uuid
  occurred_at: string
  counterparty?: string | null
  channel?: CommunicationChannel | null
  current_version: CommunicationVersion
  /** yaml 中 versions.items 未标 required，形状与 current_version 一致，按同一类型派生（见实施报告） */
  versions?: CommunicationVersion[]
  attachments?: Material[]
}

/** POST /properties/{pid}/communications 请求体（附件为已上传材料的 id 引用） */
export interface CommunicationCreateInput {
  occurred_at: string
  content: string
  counterparty?: string | null
  channel?: CommunicationChannel | null
  attachment_material_ids?: Uuid[]
}

/** POST /communications/{cid}/versions 请求体（生成不可变新版本） */
export interface CommunicationVersionInput {
  content: string
}

/* ---------------------------------------------------------------------------
 * 问题
 * ------------------------------------------------------------------------- */

/** 问题依据（schema: Issue.links.items；yaml 未标 required，按非 required 派生） */
export interface IssueLink {
  target_type?: IssueLinkTargetType
  target_id?: Uuid
  label?: string | null
}

/** 问题处理日志（schema: Issue.logs.items；id 为 bigserial 整数，不是 UUID） */
export interface IssueLog {
  id?: number
  content?: string
  created_at?: string
}

/** 问题（schema: Issue；required: id/property_id/title/status；created_at 契约未标 required） */
export interface Issue {
  id: Uuid
  property_id: Uuid
  title: string
  description?: string | null
  status: IssueStatus
  /** 后端当前不返回；缺失时页面不伪造时间 */
  created_at?: string
  links?: IssueLink[]
  logs?: IssueLog[]
}

/* ---------------------------------------------------------------------------
 * 合同核对
 * ------------------------------------------------------------------------- */

/** 核对证据条目（schema: VerificationItem.evidence.items） */
export interface VerificationEvidence {
  role?: VerificationEvidenceRole
  claim_id?: Uuid | null
  excerpt?: string | null
  label?: string | null
}

/** M08 独立档案关联状态，不等同于档案 confirm_status */
export type VerificationArchiveLinkStatus = "linked" | "unlinked"

/** 核对单项（schema: VerificationItem） */
export interface VerificationItem {
  id: Uuid
  /** 固定十项代码 */
  item_code: VerificationItemCode
  /** false 为合法结果（N3） */
  found: boolean
  excerpt?: string | null
  locator?: Locator | null
  /** M08 独立档案关联状态 */
  archive_link_status: VerificationArchiveLinkStatus
  /** found=false 时为 null */
  text_match?: VerificationTextMatch | null
  /** 档案有效值展示字符串（unlinked 或 linked+pending/excluded 为 null） */
  archive_value?: string | null
  archive_item_id?: Uuid | null
  evidence: VerificationEvidence[]
  disposition: VerificationDisposition
  disposition_note?: string | null
  /** 动作 manual 写入手填摘录后，存储状态为 modified */
  manual_excerpt?: string | null
  /** 服务端给出的展示提示；不由前端推断 */
  display_hint?: string | null
}

/** 任务级未关联 Claim 快照（D-100 communication_claim 身份） */
export interface UnlinkedClaim {
  claim_id: Uuid
  claim_type: string
  content: string
  excerpt: string
  target_item_code?: string | null
  target_item_name?: string | null
  condition_label?: string | null
  source_kind: ClaimSourceKind
  source_id: Uuid
  participation: string
  label: string
  reason: string
}

/** 核对任务（schema: VerificationTask；items 固定十项） */
export interface VerificationTask {
  id: Uuid
  property_id: Uuid
  material_id: Uuid
  status: VerificationTaskStatus
  closed_reason?: "user_recheck" | null
  supersedes_task_id?: Uuid | null
  items: VerificationItem[]
  unlinked_claims: UnlinkedClaim[]
}

/** POST /properties/{pid}/verifications 请求体（最新契约只接受已有材料） */
export interface VerificationCreateInput {
  material_id: Uuid
}

/** POST /properties/{pid}/verifications 与 /verifications/{vid}/recheck 响应 */
export interface VerificationCreateResult {
  verification_id: Uuid
  job_id: Uuid
  replayed: boolean
}

/** POST /verification-items/{viid}/disposition 请求体 */
export interface VerificationDispositionInput {
  action: "accept" | "modify" | "ignore" | "manual"
  excerpt?: string | null
  note?: string | null
}

/** POST /verification-items/{viid}/archive-link 请求体 */
export interface VerificationArchiveLinkInput {
  archive_item_id: Uuid
}

/* ---------------------------------------------------------------------------
 * 比较
 * ------------------------------------------------------------------------- */

/** 比较维度（schema: ComparisonDimension；sort_order 从 1 连续） */
export interface ComparisonDimension {
  name: string
  item_code?: string | null
  note?: string | null
  source: ComparisonDimensionSource
  /** minimum 1 */
  sort_order: number
}

/** 比较方案（schema: ComparisonPlan） */
export interface ComparisonPlan {
  id: Uuid
  plan_id: Uuid
  name: string
  dimensions: ComparisonDimension[]
  /** 参与房源 */
  property_ids: Uuid[]
}

/** 比较结果单元格（schema: ResultCell） */
export interface ResultCell {
  property_id: Uuid
  info_status: ComparisonInfoStatus
  /** 仅在存在对应需求时返回；found 场景外的空值由服务端给 null */
  match_status?: ComparisonMatchStatus | null
  /** 空 Schema {} → unknown；数值/文本按维度定义 */
  value?: unknown
  value_display: string
  source_item_id?: Uuid | null
  source_status: ItemSourceStatus
  evidence_count: number
}

/** 比较结果列（schema: Result.columns.items；yaml 未标 required，按非 required 派生） */
export interface ResultColumn {
  property_id?: Uuid
  property_name?: string
}

/** 比较结果行（schema: Result.rows.items；P-2 同维度可按条件多行） */
export interface ResultRow {
  dimension: ComparisonDimension
  condition_label?: string | null
  cells: ResultCell[]
}

/** 比较结果快照（schema: Result；快照字段永不因 stale 改变） */
export interface Result {
  id: Uuid
  comparison_id: Uuid
  /** 快照生成时间 */
  created_at: string
  /** A3：读取时按输入 updated_at 派生，不落库；前端只渲染不计算 */
  stale: boolean
  stale_reason: StaleReason[]
  columns: ResultColumn[]
  rows: ResultRow[]
  /** 未处理问题数（仅参考） */
  open_issue_count: number
}

/** CMP-07 生成快照响应（Result + replayed） */
export interface GeneratedResult extends Result {
  replayed: boolean
}

/** CMP-08 结果列表项（最新契约含 stale_reason） */
export interface ResultSummary {
  id: Uuid
  created_at: string
  stale: boolean
  stale_reason: StaleReason[]
}

/* ---------------------------------------------------------------------------
 * Agent 任务与后台
 * ------------------------------------------------------------------------- */

/** Agent 任务（schema: Job；required 仅 5 字段，其余可空或可选） */
export interface Job {
  id: Uuid
  task_type: JobTaskType
  status: JobStatus
  /** 总执行次数语义（≤3） */
  attempt: number
  max_attempts: number
  target_type?: string
  target_id?: Uuid
  error_code?: string | null
  error_message?: string | null
  /** 空 Schema {} → unknown；如 {created:3, rejected:1} */
  result_summary?: unknown
  /** 幂等重放标记 */
  replayed?: boolean
  queued_at?: string
  started_at?: string | null
  finished_at?: string | null
  /** P3.2-A：当前用户是否已显式授权调用外部模型（仅 queued/running 相关） */
  authorized?: boolean
  /** P3.2-A：授权对应的本机 AI 配置代次；配置/密钥变化后旧授权不可自动消费 */
  authorization_generation?: string | null
}

/** P3.2-A 本机智能识别运行状态（GET /ai/status，安全状态摘要，不含密钥） */
export type AiRuntimeState =
  | "ineligible"
  | "unconfigured"
  | "config_error"
  | "disabled"
  | "unauthorized"
  | "worker_unavailable"
  | "ready"

export interface AiWorkerStatus {
  running: boolean
  status: string
  heartbeat_at: string | null
  mode: string | null
  ai_state: string | null
}

export interface AiBoundUser {
  display_name: string
  email: string
}

export interface AiStatus {
  configured: boolean
  enabled: boolean
  provider: string
  model: string
  key_configured: boolean
  installation_id: string | null
  bound: boolean
  bound_to_current_user: boolean
  bound_user: AiBoundUser | null
  state: AiRuntimeState
  config_generation: string | null
  max_calls_per_job: number
  timeout_seconds: number
  max_context_chars: number
  worker: AiWorkerStatus
}

export interface JobAuthorizationResult {
  job_id: Uuid
  task_type: JobTaskType
  authorized: boolean
  replayed: boolean
  authorized_at: string
}

export interface AiBindingCode {
  code: string
  expires_at: string
}

/** 后台材料计数（schema: AdminOverview.materials；failed = parse_failed + extraction_failed） */
export interface AdminMaterialCounts {
  pending: number
  failed: number
}

/** 后台任务计数（schema: AdminOverview.jobs；yaml 未标 required，四键均可选，前端容忍缺键） */
export interface AdminJobCounts {
  queued?: number
  running?: number
  failed?: number
  needs_manual?: number
}

/** 后台概览（schema: AdminOverview；聚合计数，不含正文） */
export interface AdminOverview {
  plans: number
  properties: number
  materials: AdminMaterialCounts
  jobs: AdminJobCounts
}

/** 后台任务安全摘要（schema: AdminJobSummary；不暴露 result_summary/error_message） */
export interface AdminJobSummary {
  id: Uuid
  task_type: JobTaskType
  status: JobStatus
  target_type: string
  target_id: Uuid
  attempt: number
  max_attempts: number
  error_code?: string | null
  error_summary?: string | null
  queued_at: string
  started_at?: string | null
  finished_at?: string | null
}

/** GET /admin/jobs 分页响应（schema: AdminJobPage） */
export interface AdminJobPage {
  items: AdminJobSummary[]
  page: number
  size: number
  total: number
}
