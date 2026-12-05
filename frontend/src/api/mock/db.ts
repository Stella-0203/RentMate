/**
 * Mock 内存数据库（D1-S2-2）
 *
 * 职责：把 mock/fixtures 的只读基线深拷贝进内存，提供类型化的集合操作与重置入口。
 * 边界：不做请求分发（S2-3 routes）、不做 API Client、不做 Store；不写磁盘——
 *       原始 fixture 在模块加载时被深冻结，进程内任何写路径都无法污染基线。
 *
 * 数据口径：
 *   - 业务类型来自 src/types/api.ts（OpenAPI 为唯一规范来源）；
 *   - 详情扩展与响应内联结构（ItemDetail/RecheckContext/MaterialImpact/MockErrorSample）
 *     依据 API_CONTRACT_V1 §3.6/§4.4/§4.7/§5.3 与 ERROR_CODE_V1 §1 派生；
 *   - fixture 中的枚举字段被 resolveJsonModule 推断为 string，asDto 断言仅收窄枚举，
 *     不新增、不改写任何数据（fixture 已在 D1-S2 前置审计中逐字段核对为 A 类）；
 *   - B1：materials_list 与 communications_list 对同一材料 id 记录了不同 origin，
 *     以 materials_list 为 canonical，冲突与证据记录进 conflicts/conflictingAttachments；
 *   - B3：悬空引用（verification archive_item_id …010/011/013/014、claims 的
 *     resulting_issue_id 等）按原样存储，初始化不做关联解析，绝不因此失败。
 */

import type {
  AdminOverview,
  ApiError,
  Assertion,
  Claim,
  Communication,
  ComparisonPlan,
  Difference,
  ErrorCode,
  History,
  ItemConfirmStatus,
  ItemDetail,
  ItemValueInput,
  Issue,
  Job,
  Material,
  MaterialImpact as ApiMaterialImpact,
  MaterialLinkTargetType as ApiMaterialLinkTargetType,
  Plan,
  Property,
  PropertyOverview,
  Requirement,
  Result,
  Uuid,
  User,
  VerificationTask,
  Viewing,
} from "../../types/api"

import authMeFixture from "../../../../mock/fixtures/auth_me.json"
import adminOverviewFixture from "../../../../mock/fixtures/admin_overview.json"
import claimsListFixture from "../../../../mock/fixtures/claims_list.json"
import communicationsListFixture from "../../../../mock/fixtures/communications_list.json"
import comparisonResultFixture from "../../../../mock/fixtures/comparison_result.json"
import differencesListFixture from "../../../../mock/fixtures/differences_list.json"
import errorsFixture from "../../../../mock/fixtures/errors.json"
import itemAssertionsFixture from "../../../../mock/fixtures/item_assertions.json"
import itemRecheckFixture from "../../../../mock/fixtures/item_recheck.json"
import itemsMixedFixture from "../../../../mock/fixtures/items_mixed.json"
import issuesListFixture from "../../../../mock/fixtures/issues_list.json"
import jobsFixture from "../../../../mock/fixtures/jobs.json"
import materialLinksFixture from "../../../../mock/fixtures/material_links.json"
import materialsListFixture from "../../../../mock/fixtures/materials_list.json"
import planDetailFixture from "../../../../mock/fixtures/plan_detail.json"
import plansListFixture from "../../../../mock/fixtures/plans_list.json"
import propertiesListFixture from "../../../../mock/fixtures/properties_list.json"
import propertyOverviewFixture from "../../../../mock/fixtures/property_overview.json"
import requirementsListFixture from "../../../../mock/fixtures/requirements_list.json"
import verificationTaskFixture from "../../../../mock/fixtures/verification_task.json"
import viewingsListFixture from "../../../../mock/fixtures/viewings_list.json"

/* ---------------------------------------------------------------------------
 * 本地类型（契约内联结构 / 诊断结构，不属于 OpenAPI components.schemas）
 * ------------------------------------------------------------------------- */

/** 材料引用目标六类型（ENUM_DICTIONARY §4 material_link.target_type） */
export type MaterialLinkTargetType = ApiMaterialLinkTargetType

/** fixture 的 Mock-only 差异候选值；_candidate_value 会被 asDto 剥离，不进入 DTO */
type DifferenceFixture = Difference & { _candidate_value?: ItemValueInput }

/** 材料引用记录（Mock 内部；OpenAPI 的目标六类型，无独立查询 DTO） */
export interface MaterialLinkRecord {
  material_id: Uuid
  target_type: MaterialLinkTargetType
  target_id: Uuid
  label?: string | null
  created_at: string
}

/** 删除影响预览（API_CONTRACT_V1 §4.7；OpenAPI 为内联响应结构） */
export type MaterialImpact = ApiMaterialImpact

/** 错误样例（errors.json；包络依据 ERROR_CODE_V1 §1） */
export interface MockErrorSample {
  http: number
  code: ErrorCode
  body: ApiError
}

/** 跨 fixture 数据冲突记录（B1 诊断用；非业务字段，不进任何 API 响应） */
export interface MockDataConflict {
  kind: "material-origin" | "duplicate-id-field-mismatch"
  id: string
  detail: string
}

/** 内存数据库：集合与 fixture 一一对应，字段保持原样，不新增契约外业务字段 */
export interface MockDb {
  user: User
  plans: Plan[]
  requirements: Requirement[]
  properties: Property[]
  propertyOverviews: PropertyOverview[]
  items: ItemDetail[]
  /** 信息项变更历史（只增；本批写入，供后续 F15 使用） */
  itemHistory: History[]
  /** 排除前状态（Mock 内部字段，不进入任何 API 响应） */
  itemPreviousStatus: Record<Uuid, ItemConfirmStatus>
  differences: Difference[]
  /** F14 adopt 所需的候选结构化值（Mock-only，不进入 DifferenceDTO） */
  differenceCandidateValues: Record<Uuid, ItemValueInput>
  materials: Material[]
  /** 材料引用关系（Mock 内部；不直接作为 DTO 返回） */
  materialLinks: MaterialLinkRecord[]
  /** 粘贴文本材料的 Mock 原文（不进入 Material DTO） */
  materialContents: Record<Uuid, string>
  jobs: Job[]
  viewings: Viewing[]
  communications: Communication[]
  claims: Claim[]
  issues: Issue[]
  /** 比较方案（Mock 从既有快照反推 + 本阶段新增可写方案；结果快照仍独立存储） */
  comparisonPlans: ComparisonPlan[]
  comparisonResults: Result[]
  verificationTasks: VerificationTask[]
  adminOverview: AdminOverview
  errorSamples: MockErrorSample[]
  /** 跨 fixture 冲突诊断（B1 等） */
  conflicts: MockDataConflict[]
  /** B1 冲突证据：communications 附件中与 canonical 冲突的原始记录 */
  conflictingAttachments: Material[]
}

/* ---------------------------------------------------------------------------
 * 工具函数（不使用 any）
 * ------------------------------------------------------------------------- */

/**
 * 深拷贝并剥离 fixture 的 "_" 前缀元数据键。
 * manifest 约定："_scenario 仅供人读，客户端应忽略未知键"——内存库不保留这类键，
 * 否则既会泄漏进 Mock 响应，也会让同 id 记录的跨 fixture 比对误报冲突。
 */
function asDto<T>(value: unknown): T {
  const clone = structuredClone(value) as T
  stripPrivateKeys(clone)
  return clone
}

function stripPrivateKeys(value: unknown): void {
  if (Array.isArray(value)) {
    for (const item of value) {
      stripPrivateKeys(item)
    }
    return
  }
  if (value !== null && typeof value === "object") {
    for (const key of Object.keys(value as Record<string, unknown>)) {
      if (key.startsWith("_")) {
        delete (value as Record<string, unknown>)[key]
      } else {
        stripPrivateKeys((value as Record<string, unknown>)[key])
      }
    }
  }
}

/** 深冻结：原始 fixture 模块对象在进程内不可变 */
function deepFreeze<T>(value: T): T {
  if (value !== null && typeof value === "object") {
    for (const key of Object.keys(value as Record<string, unknown>)) {
      deepFreeze((value as Record<string, unknown>)[key])
    }
    Object.freeze(value)
  }
  return value
}

/** 键序无关的 JSON 规范化（跨 fixture 同 id 记录比对用，避免键序差异误报冲突） */
function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) {
    return "[" + value.map(canonicalJson).join(",") + "]"
  }
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a < b ? -1 : 1,
    )
    return "{" + entries.map(([k, v]) => JSON.stringify(k) + ":" + canonicalJson(v)).join(",") + "}"
  }
  return JSON.stringify(value)
}

/* 原始 fixture 深冻结：基线在进程内只读 */
deepFreeze(authMeFixture)
deepFreeze(adminOverviewFixture)
deepFreeze(claimsListFixture)
deepFreeze(communicationsListFixture)
deepFreeze(comparisonResultFixture)
deepFreeze(differencesListFixture)
deepFreeze(errorsFixture)
deepFreeze(itemAssertionsFixture)
deepFreeze(itemRecheckFixture)
deepFreeze(itemsMixedFixture)
deepFreeze(issuesListFixture)
deepFreeze(jobsFixture)
deepFreeze(materialLinksFixture)
deepFreeze(materialsListFixture)
deepFreeze(planDetailFixture)
deepFreeze(plansListFixture)
deepFreeze(propertiesListFixture)
deepFreeze(propertyOverviewFixture)
deepFreeze(requirementsListFixture)
deepFreeze(verificationTaskFixture)
deepFreeze(viewingsListFixture)

/* ---------------------------------------------------------------------------
 * 初始化（惰性单例；每次页面刷新后模块状态归零，自动回到 fixture 基线）
 * ------------------------------------------------------------------------- */

/**
 * 从既有比较结果快照反推预置比较方案。
 * 仅使用快照中的列/行数据，不新增供应商未提供的维度或结论。
 */
function buildInitialComparisonPlans(
  properties: Property[],
  results: Result[],
): ComparisonPlan[] {
  const plans: ComparisonPlan[] = []
  for (const result of results) {
    const propertyIds = result.columns
      .map((column) => column.property_id)
      .filter((id): id is string => typeof id === "string" && id !== "")
    if (propertyIds.length < 2) {
      continue
    }
    const resolved = propertyIds.map((id) => properties.find((p) => p.id === id))
    if (resolved.some((property) => property === undefined)) {
      continue
    }
    const planId = resolved[0]?.plan_id
    if (
      planId === undefined ||
      resolved.some((property) => property?.plan_id !== planId)
    ) {
      continue
    }
    const names = result.columns.map(
      (column) => column.property_name?.trim() || column.property_id || "未命名房源",
    )
    plans.push({
      id: result.comparison_id,
      plan_id: planId,
      name: `${names.join(" vs ")}（预置比较）`,
      dimensions: result.rows.map((row) => row.dimension),
      property_ids: propertyIds,
    })
  }
  return plans
}

function createInitialDb(): MockDb {
  const conflicts: MockDataConflict[] = []
  const conflictingAttachments: Material[] = []
  const itemHistory: History[] = []
  const itemPreviousStatus: Record<Uuid, ItemConfirmStatus> = {}
  const differenceCandidateValues: Record<Uuid, ItemValueInput> = {}
  const materialContents: Record<Uuid, string> = {}

  // 计划：plans_list 为集合基线；plan_detail 为同 id 详情副本，键序无关比对后合并或记冲突
  const plans = asDto<Plan[]>(plansListFixture.items)
  const planDetail = asDto<Plan>(planDetailFixture)
  const samePlan = plans.find((p) => p.id === planDetail.id)
  if (samePlan) {
    if (canonicalJson(samePlan) !== canonicalJson(planDetail)) {
      conflicts.push({
        kind: "duplicate-id-field-mismatch",
        id: planDetail.id,
        detail: "plan_detail 与 plans_list 同 id 记录字段不一致；保留 plans_list 版本，详情副本记入冲突",
      })
    }
  } else {
    plans.push(planDetail)
  }

  const requirements = asDto<Requirement[]>(requirementsListFixture.items)
  const properties = asDto<Property[]>(propertiesListFixture.items)
  const propertyOverviews = [asDto<PropertyOverview>(propertyOverviewFixture)]

  // 信息项：items_mixed 为集合基线；item_recheck 为同 id 详情，仅并入 assertions/recheck_context 扩展
  const items = asDto<ItemDetail[]>(itemsMixedFixture.items)
  const recheckDetail = asDto<ItemDetail>(itemRecheckFixture)
  const { assertions, recheck_context, ...recheckCore } = recheckDetail
  const sameItem = items.find((i) => i.id === recheckDetail.id)
  if (sameItem) {
    if (canonicalJson(sameItem) !== canonicalJson(recheckCore)) {
      conflicts.push({
        kind: "duplicate-id-field-mismatch",
        id: recheckDetail.id,
        detail: "item_recheck 与 items_mixed 同 id 记录字段不一致；保留 items_mixed 字段，详情不并入",
      })
    } else {
      sameItem.assertions = assertions
      sameItem.recheck_context = recheck_context ?? null
    }
  } else {
    items.push(recheckDetail)
  }

  // 候选来源断言：只补 items_mixed 中尚无详情断言的待确认项（002/007）。
  // 不覆盖 item_recheck 已并入的 003 断言；每条断言的 carrier 必须指向同计划材料。
  const itemAssertions = asDto<Assertion[]>(itemAssertionsFixture.assertions)
  for (const assertion of itemAssertions) {
    const item = items.find((candidate) => candidate.id === assertion.item_id)
    if (item !== undefined) {
      item.assertions = [...(item.assertions ?? []), assertion]
    }
  }

  // 差异：公开字段严格按 DifferenceDTO；fixture 的 _candidate_value 是 Mock-only
  // 的 adopt 候选值，先读入内部映射，再由 asDto 剥离下划线元数据，绝不进入响应。
  const rawDifferences = differencesListFixture.items as DifferenceFixture[]
  for (const raw of rawDifferences) {
    if (raw._candidate_value !== undefined) {
      differenceCandidateValues[raw.id] = structuredClone(raw._candidate_value)
    }
  }
  const differences = asDto<Difference[]>(differencesListFixture.items)

  // 材料（B1）：materials_list 为 canonical（D-98 材料属计划）；
  // communications 附件中同 id 但 origin/created_at 不同的记录不覆盖、不合并，
  // 原样保留在 conflictingAttachments 作为证据，冲突详情记入 conflicts。
  const materials = asDto<Material[]>(materialsListFixture.items)
  const communications = asDto<Communication[]>(communicationsListFixture.items)
  for (const comm of communications) {
    for (const attachment of comm.attachments ?? []) {
      const canonical = materials.find((m) => m.id === attachment.id)
      if (canonical) {
        if (canonical.origin !== attachment.origin || canonical.created_at !== attachment.created_at) {
          conflictingAttachments.push(structuredClone(attachment))
          conflicts.push({
            kind: "material-origin",
            id: attachment.id,
            detail:
              `materials_list origin=${canonical.origin}(${canonical.created_at}) 与 communications 附件 ` +
              `origin=${attachment.origin}(${attachment.created_at}) 冲突；` +
              "保留 materials_list 为 canonical，附件证据原样保留于 conflictingAttachments",
          })
        }
      } else {
        materials.push(attachment)
      }
    }
  }

  const materialLinks = asDto<MaterialLinkRecord[]>(materialLinksFixture.items)
  const jobs = asDto<Job[]>(jobsFixture.items)
  const viewings = asDto<Viewing[]>(viewingsListFixture.items)
  // 最新契约字段补齐：fixture 仍是旧结构，Mock 在装载时补 current_round/created_at，
  // 不改变已有 id、处置状态或来源。
  const claims = asDto<Claim[]>(claimsListFixture.items).map((claim) => ({
    ...claim,
    created_at: claim.created_at ?? "2026-11-25T19:15:00+08:00",
    current_round: claim.current_round ?? true,
  }))
  const issues = asDto<Issue[]>(issuesListFixture.items)
  const comparisonResults = [asDto<Result>(comparisonResultFixture)].map((result) => ({
    ...result,
    stale_reason: result.stale_reason ?? [],
    open_issue_count: result.open_issue_count ?? 0,
  }))
  const comparisonPlans = buildInitialComparisonPlans(properties, comparisonResults)
  // 最新 M08 契约：档案关联状态/替代链/未关联 Claim 快照；旧 fixture 的 excluded
  // 证据角色已不在公开契约中，装载时移除，保留 display_hint。
  const verificationTasks = [asDto<VerificationTask>(verificationTaskFixture)].map((task) => ({
    ...task,
    closed_reason: task.closed_reason ?? null,
    supersedes_task_id: task.supersedes_task_id ?? null,
    unlinked_claims: task.unlinked_claims ?? [],
    items: task.items.map((item) => ({
      ...item,
      archive_link_status:
        item.archive_link_status ??
        (item.archive_item_id !== null && item.archive_item_id !== undefined ? "linked" : "unlinked"),
      evidence: item.evidence.filter(
        (evidence) => (evidence.role as string | undefined) !== "excluded",
      ),
    })),
  }))
  const adminOverview = asDto<AdminOverview>(adminOverviewFixture)
  const user = asDto<User>(authMeFixture)
  const errorSamples = asDto<MockErrorSample[]>(errorsFixture.samples)

  // recheck fixture 起始即待复核；补一条 recheck_entered 种子历史，保证
  // GET /items/{iid}/history 能呈现“进入待复核”的既有状态（Mock 数据，不新增字段）。
  const recheckSeedItem = items.find((item) => item.id === recheckDetail.id)
  if (recheckSeedItem !== undefined && recheckSeedItem.confirm_status === "recheck") {
    itemHistory.push({
      id: 1,
      item_id: recheckSeedItem.id,
      event_type: "recheck_entered",
      before_value: {
        excerpt: null,
        value_text: recheckSeedItem.baseline_value_text ?? null,
        value_number: recheckSeedItem.baseline_value_number ?? null,
        value_bool: recheckSeedItem.baseline_value_bool ?? null,
        value_unit: recheckSeedItem.baseline_value_unit ?? null,
      },
      after_value: {
        excerpt: null,
        value_text: recheckSeedItem.value_text ?? null,
        value_number: recheckSeedItem.value_number ?? null,
        value_bool: recheckSeedItem.value_bool ?? null,
        value_unit: recheckSeedItem.value_unit ?? null,
      },
      actor: "system",
      created_at: recheckSeedItem.updated_at,
    })
  }

  // B3：悬空引用不做任何解析或校验——verification archive_item_id（…010/011/013/014）
  // 与 claims resulting_issue_id（…c001）按原样存储；issues fixture 已提供 c001。

  return {
    user,
    plans,
    requirements,
    properties,
    propertyOverviews,
    items,
    itemHistory,
    itemPreviousStatus,
    differences,
    differenceCandidateValues,
    materials,
    materialLinks,
    materialContents,
    jobs,
    viewings,
    communications,
    claims,
    issues,
    comparisonPlans,
    comparisonResults,
    verificationTasks,
    adminOverview,
    errorSamples,
    conflicts,
    conflictingAttachments,
  }
}

let dbInstance: MockDb | null = null
let baselineJson = ""

/** 统一初始化入口：惰性单例，重复调用返回同一实例，不重复初始化 */
export function getMockDb(): MockDb {
  if (dbInstance === null) {
    dbInstance = createInitialDb()
    baselineJson = JSON.stringify(dbInstance)
  }
  return dbInstance
}

/** 重置内存数据到 fixture 基线（只重置内存，不写磁盘） */
export function resetMockDb(): void {
  dbInstance = createInitialDb()
  baselineJson = JSON.stringify(dbInstance)
}

/** 当前内存数据是否与 fixture 基线一致（开发期完整性自检用） */
export function matchesMockBaseline(): boolean {
  getMockDb()
  return JSON.stringify(dbInstance) === baselineJson
}

/** 追加一条信息项历史（只增不改；ID 为 Mock 内的 bigserial 近似） */
export function addMockItemHistory(entry: Omit<History, "id">): History {
  const db = getMockDb()
  const nextId = db.itemHistory.reduce((max, record) => Math.max(max, record.id), 0) + 1
  const record: History = { id: nextId, ...entry }
  db.itemHistory.push(record)
  return record
}

/** 记录排除前状态（仅 Mock 内部；不进入 DTO） */
export function setMockItemPreviousStatus(itemId: Uuid, status: ItemConfirmStatus): void {
  getMockDb().itemPreviousStatus[itemId] = status
}

/** 取出并清除排除前状态（恢复时使用） */
export function popMockItemPreviousStatus(itemId: Uuid): ItemConfirmStatus | undefined {
  const db = getMockDb()
  const status = db.itemPreviousStatus[itemId]
  delete db.itemPreviousStatus[itemId]
  return status
}

/* ---------------------------------------------------------------------------
 * 类型化集合操作（按资源实现；id 型集合通用，单例资源用专门访问器）
 * ------------------------------------------------------------------------- */

export interface CollectionOps<T extends { id: Uuid }> {
  all(): T[]
  byId(id: Uuid): T | undefined
  add(record: T): T
  /** 浅合并 patch；仅更新已存在记录，不存在返回 undefined */
  update(id: Uuid, patch: Partial<T>): T | undefined
  remove(id: Uuid): boolean
}

function createCollectionOps<T extends { id: Uuid }>(select: (db: MockDb) => T[]): CollectionOps<T> {
  return {
    all() {
      return select(getMockDb())
    },
    byId(id) {
      return select(getMockDb()).find((record) => record.id === id)
    },
    add(record) {
      select(getMockDb()).push(record)
      return record
    },
    update(id, patch) {
      const record = select(getMockDb()).find((r) => r.id === id)
      if (record === undefined) {
        return undefined
      }
      Object.assign(record, patch)
      return record
    },
    remove(id) {
      const list = select(getMockDb())
      const index = list.findIndex((r) => r.id === id)
      if (index < 0) {
        return false
      }
      list.splice(index, 1)
      return true
    },
  }
}

export const mockPlans: CollectionOps<Plan> = createCollectionOps((db) => db.plans)
export const mockRequirements: CollectionOps<Requirement> = createCollectionOps((db) => db.requirements)
export const mockProperties: CollectionOps<Property> = createCollectionOps((db) => db.properties)
export const mockMaterials: CollectionOps<Material> = createCollectionOps((db) => db.materials)
export const mockItems: CollectionOps<ItemDetail> = createCollectionOps((db) => db.items)
export const mockDifferences: CollectionOps<Difference> = createCollectionOps((db) => db.differences)
export const mockJobs: CollectionOps<Job> = createCollectionOps((db) => db.jobs)
export const mockViewings: CollectionOps<Viewing> = createCollectionOps((db) => db.viewings)
export const mockCommunications: CollectionOps<Communication> = createCollectionOps((db) => db.communications)
export const mockClaims: CollectionOps<Claim> = createCollectionOps((db) => db.claims)
export const mockIssues: CollectionOps<Issue> = createCollectionOps((db) => db.issues)
export const mockComparisonPlans: CollectionOps<ComparisonPlan> = createCollectionOps(
  (db) => db.comparisonPlans,
)
export const mockComparisonResults: CollectionOps<Result> = createCollectionOps((db) => db.comparisonResults)
export const mockVerificationTasks: CollectionOps<VerificationTask> = createCollectionOps(
  (db) => db.verificationTasks,
)

/* 单例 / 非 id 键资源 */

export function getMockUser(): User {
  return getMockDb().user
}

export function getMockPropertyOverview(propertyId: Uuid): PropertyOverview | undefined {
  return getMockDb().propertyOverviews.find((o) => o.property_id === propertyId)
}

export function upsertMockPropertyOverview(record: PropertyOverview): PropertyOverview {
  const list = getMockDb().propertyOverviews
  const index = list.findIndex((o) => o.property_id === record.property_id)
  if (index >= 0) {
    list[index] = record
  } else {
    list.push(record)
  }
  return record
}

export function getMockDifferenceCandidateValue(differenceId: Uuid): ItemValueInput | undefined {
  return getMockDb().differenceCandidateValues[differenceId]
}

/** 信息项历史：按追加序（id 升序）返回；不存在返回空数组 */
export function getMockItemHistory(itemId: Uuid): History[] {
  return getMockDb()
    .itemHistory.filter((record) => record.item_id === itemId)
    .sort((left, right) => left.id - right.id)
}

/** 材料引用记录（可按材料过滤） */
export function getMockMaterialLinks(materialId?: Uuid): MaterialLinkRecord[] {
  const links = getMockDb().materialLinks
  return materialId === undefined ? links : links.filter((link) => link.material_id === materialId)
}

export function addMockMaterialLink(record: MaterialLinkRecord): MaterialLinkRecord {
  getMockDb().materialLinks.push(record)
  return record
}

export function hasMockMaterialLink(
  materialId: Uuid,
  targetType: MaterialLinkTargetType,
  targetId: Uuid,
): boolean {
  return getMockDb().materialLinks.some(
    (link) =>
      link.material_id === materialId &&
      link.target_type === targetType &&
      link.target_id === targetId,
  )
}

export function removeMockMaterialLink(
  materialId: Uuid,
  targetType: MaterialLinkTargetType,
  targetId: Uuid,
): boolean {
  const links = getMockDb().materialLinks
  const index = links.findIndex(
    (link) =>
      link.material_id === materialId &&
      link.target_type === targetType &&
      link.target_id === targetId,
  )
  if (index < 0) {
    return false
  }
  links.splice(index, 1)
  return true
}

/** 粘贴文本材料的 Mock 原文；文件上传不存正文，返回 undefined */
export function getMockMaterialContent(materialId: Uuid): string | undefined {
  return getMockDb().materialContents[materialId]
}

export function setMockMaterialContent(materialId: Uuid, content: string): void {
  getMockDb().materialContents[materialId] = content
}

/* ---------------------------------------------------------------------------
 * F19 来源有效性与删除计划（impact 与 DELETE 共用的唯一判断）
 *
 * 正式规则（D-97 / A-01 / A-02）：
 *   - 当前契约中唯一有效的来源状态是 available（deleted 不再支撑候选值）；
 *   - 只有被删除材料独占的未确认候选值才清除；同一 Item 还有其他 available 来源时保留；
 *   - 已确认/待复核信息项的内容、基线与确认状态不受影响。
 * impact 展示与 DELETE 实际执行必须出自同一份计划，禁止各自推断。
 * ------------------------------------------------------------------------- */

/** 有效来源断言：OpenAPI AssertionDTO 只定义 available/deleted，available 为有效 */
function isAvailableAssertion(assertion: Assertion): boolean {
  return assertion.source_status === "available"
}

/** 断言是否由指定材料提供（材料断言 = source_type material + carrier_id 为该材料） */
function isAssertionFromMaterial(assertion: Assertion, materialId: Uuid): boolean {
  return assertion.source_type === "material" && assertion.carrier_id === materialId
}

/** 信息项是否存在可支撑候选值的有效来源断言 */
export function hasAvailableItemAssertion(item: ItemDetail): boolean {
  return (item.assertions ?? []).some(isAvailableAssertion)
}

/**
 * 信息项是否存在候选值（按 value_type 判断值列，与界面“未填写”口径一致）。
 * 手工录入允许值为空；空值候选不能用“按原值确认”直接入档。
 */
export function hasItemCandidateValue(item: ItemDetail): boolean {
  if (item.value_type === "number") {
    return item.value_number !== null && item.value_number !== undefined
  }
  if (item.value_type === "boolean") {
    return item.value_bool !== null && item.value_bool !== undefined
  }
  return (item.value_text ?? "").trim() !== ""
}

interface MaterialDeletionItemPlan {
  item: ItemDetail
  /** 本材料当前有效、删除后将被置 deleted 的断言 */
  matchedAssertions: Assertion[]
  /** 排除本材料断言后，仍可支撑该信息项的其他有效断言数 */
  otherAvailableAssertions: number
}

/** 删除影响计划：impact 计数与 DELETE 清理都只读取这一份结果 */
export interface MaterialDeletionPlan {
  materialId: Uuid
  links: MaterialLinkRecord[]
  items: MaterialDeletionItemPlan[]
  /** 删除后候选值被清除的 pending 信息项 */
  willClearItemIds: Uuid[]
  /** 删除后值保留的信息项（其他来源支撑的 pending + confirmed/recheck） */
  willKeepItemIds: Uuid[]
  /** 命中并将在删除后置 deleted 的有效材料断言数 */
  willClearAssertionCount: number
}

function buildMaterialDeletionPlan(materialId: Uuid): MaterialDeletionPlan | undefined {
  const db = getMockDb()
  const material = db.materials.find((record) => record.id === materialId)
  if (material === undefined) {
    return undefined
  }

  const links = db.materialLinks.filter((link) => link.material_id === materialId)
  const plan: MaterialDeletionPlan = {
    materialId,
    links,
    items: [],
    willClearItemIds: [],
    willKeepItemIds: [],
    willClearAssertionCount: 0,
  }

  for (const item of db.items) {
    const assertions = item.assertions ?? []
    const matchedAssertions = assertions.filter(
      (assertion) => isAssertionFromMaterial(assertion, materialId) && isAvailableAssertion(assertion),
    )
    if (matchedAssertions.length === 0) {
      continue
    }
    plan.willClearAssertionCount += matchedAssertions.length
    const otherAvailableAssertions = assertions.filter(
      (assertion) => isAvailableAssertion(assertion) && !isAssertionFromMaterial(assertion, materialId),
    ).length
    plan.items.push({ item, matchedAssertions, otherAvailableAssertions })

    if (item.confirm_status === "pending") {
      if (otherAvailableAssertions === 0) {
        plan.willClearItemIds.push(item.id)
      } else {
        plan.willKeepItemIds.push(item.id)
      }
    } else if (item.confirm_status === "confirmed" || item.confirm_status === "recheck") {
      // 已确认/待复核值不清除（A-02 §9），计入“保留”口径
      plan.willKeepItemIds.push(item.id)
    }
  }

  return plan
}

/**
 * 删除影响预览（F19，动态计算，不读取静态 fixture）
 *
 * - links：该材料当前仍有效的引用；
 * - affected_items.will_clear：删除后候选值被清除的 pending 信息项
 *   （仅本材料支撑，没有其他 available 来源）；
 * - affected_items.will_keep：值保留的信息项——仍有其他有效来源的 pending，
 *   以及 confirmed/recheck（已确认值不动）；
 * - will_clear_assertions：命中并将在删除后置 deleted 的有效断言数。
 * 墓碑材料按任务方案返回 200 + 空 links + 0 计数，不返回旧引用。
 */
export function getMockMaterialImpact(materialId: Uuid): MaterialImpact | undefined {
  const db = getMockDb()
  const material = db.materials.find((record) => record.id === materialId)
  if (material === undefined) {
    return undefined
  }
  if (material.is_deleted) {
    return {
      material_id: materialId,
      links: [],
      affected_items: { will_clear: 0, will_keep: 0 },
      will_clear_assertions: 0,
    }
  }

  const plan = buildMaterialDeletionPlan(materialId)
  if (plan === undefined) {
    return undefined
  }

  return {
    material_id: materialId,
    links: plan.links.map((link) => ({
      target_type: link.target_type,
      target_id: link.target_id,
      label: link.label ?? null,
    })),
    affected_items: {
      will_clear: plan.willClearItemIds.length,
      will_keep: plan.willKeepItemIds.length,
    },
    will_clear_assertions: plan.willClearAssertionCount,
  }
}

/** Mock 内时间戳（与 routes 的 nowIso 口径一致：+08:00 本地偏移） */
function mockNowIso(): string {
  return new Date(Date.now() + 8 * 3_600_000).toISOString().replace("Z", "+08:00")
}

/** 清除待确认候选值：四个值列全部清空，不动条件、名称、基线等元数据 */
function clearCandidateValues(item: ItemDetail): void {
  item.value_text = null
  item.value_number = null
  item.value_bool = null
  item.value_unit = null
}

/** 断言墓碑化：删除材料后统一置 deleted 并清空摘录/定位（D-97） */
function markAssertionDeleted(assertion: Assertion): void {
  assertion.source_status = "deleted"
  assertion.excerpt = null
  assertion.locator = null
}

/**
 * 墓碑删除（F19）：标记 is_deleted、解除全部 material_links、清理原文/解析缓存、
 * 断言置 deleted 并清 excerpt/locator；随后按同一份删除计划：
 *   - 清除没有其他有效来源的 pending 候选值；
 *   - 保留仍有其他有效来源的 pending 候选值；
 *   - confirmed/recheck 的值、基线与确认状态不变；
 *   - 重算 source_status，并为每个受影响信息项追加 source_deleted 历史。
 * 同时同步 Mock 中的断言/材料副本，保持与正式 schema 的关联语义一致：
 *   - 差异断言（阶段四 §3.4.7 关联同一 source_assertions 行）；
 *   - 沟通附件（正式设计经 MaterialLink 指向 canonical materials）。
 */
export function deleteMockMaterial(materialId: Uuid): boolean {
  const db = getMockDb()
  const material = db.materials.find((record) => record.id === materialId)
  if (material === undefined) {
    return false
  }
  if (material.is_deleted) {
    return true
  }

  const plan = buildMaterialDeletionPlan(materialId)
  if (plan === undefined) {
    return false
  }
  const deletedAt = mockNowIso()
  const clearIds = new Set(plan.willClearItemIds)

  material.is_deleted = true
  db.materialLinks = db.materialLinks.filter((link) => link.material_id !== materialId)
  // 原文与解析缓存：Mock 只持有粘贴文本原文；断言 excerpt/locator 已在下方清除
  delete db.materialContents[materialId]

  // 差异断言：Mock 以独立副本存储（fixture id 与 source_assertions 不同），
  // 正式 schema 中 difference_record_assertions.assertion_id 直接关联 source_assertions，
  // 因此删除材料后必须同样墓碑化，避免 F14 把已删材料显示为可用来源。
  for (const difference of db.differences) {
    for (const assertion of difference.assertions ?? []) {
      if (isAssertionFromMaterial(assertion, materialId)) {
        markAssertionDeleted(assertion)
      }
    }
  }

  // 沟通附件：fixture 保存的是 Material 副本（B1 冲突证据不合并）；正式设计附件经
  // MaterialLink 指向 canonical materials。这里同步墓碑标记，保留沟通侧 origin/created_at
  // 等副本字段与附件关联，不删除历史沟通记录。
  for (const communication of db.communications) {
    for (const attachment of communication.attachments ?? []) {
      if (attachment.id === materialId) {
        attachment.is_deleted = true
      }
    }
  }

  for (const entry of plan.items) {
    const { item, matchedAssertions } = entry
    const before: History["before_value"] = {
      excerpt:
        matchedAssertions.find((assertion) => assertion.is_baseline)?.excerpt ??
        matchedAssertions[0]?.excerpt ??
        null,
      value_text: item.value_text ?? null,
      value_number: item.value_number ?? null,
      value_bool: item.value_bool ?? null,
      value_unit: item.value_unit ?? null,
    }

    for (const assertion of matchedAssertions) {
      markAssertionDeleted(assertion)
    }
    if (item.confirm_status === "pending" && clearIds.has(item.id)) {
      clearCandidateValues(item)
    }

    const assertions = item.assertions ?? []
    const available = assertions.filter(isAvailableAssertion).length
    item.source_status =
      available === 0 ? "unavailable" : available < assertions.length ? "partial_deleted" : "available"

    const after: History["after_value"] = {
      excerpt: null,
      value_text: item.value_text ?? null,
      value_number: item.value_number ?? null,
      value_bool: item.value_bool ?? null,
      value_unit: item.value_unit ?? null,
    }
    addMockItemHistory({
      item_id: item.id,
      event_type: "source_deleted",
      before_value: before,
      after_value: after,
      actor: "user",
      created_at: deletedAt,
    })
  }

  return true
}

export function getMockAdminOverview(): AdminOverview {
  return getMockDb().adminOverview
}

/* ---------------------------------------------------------------------------
 * 演示数据重置（A03/A04）
 *
 * 契约：POST /admin/demo/reset {scope: demo_only}，只重置带 is_demo 的演示计划。
 * Mock 保留会话内新建的非演示计划及其需求/房源/材料等数据，仅把演示计划及其
 * 依赖数据恢复为 fixture 基线；不重建无关用户数据。
 * ------------------------------------------------------------------------- */

let demoSnapshot: MockDb | null = null

function demoBaseline(): MockDb {
  if (demoSnapshot === null) {
    demoSnapshot = createInitialDb()
  }
  return demoSnapshot
}

/** 深拷贝一条记录，避免恢复的数据与基线对象共享引用 */
function cloneRecord<T>(value: T): T {
  return structuredClone(value)
}

export function resetMockDemoData(): { plans: number } {
  const db = getMockDb()
  const baseline = demoBaseline()
  const demoPlanIds = new Set(
    baseline.plans.filter((plan) => plan.is_demo).map((plan) => plan.id),
  )

  const keptPlans = db.plans.filter((plan) => !demoPlanIds.has(plan.id))
  const keptPlanIds = new Set(keptPlans.map((plan) => plan.id))
  const keptProperties = db.properties.filter((property) => keptPlanIds.has(property.plan_id))
  const keptPropertyIds = new Set(keptProperties.map((property) => property.id))
  const keptMaterials = db.materials.filter((material) => keptPlanIds.has(material.plan_id))
  const keptMaterialIds = new Set(keptMaterials.map((material) => material.id))
  const keptViewings = db.viewings.filter((viewing) => keptPropertyIds.has(viewing.property_id))
  const keptViewingIds = new Set(keptViewings.map((viewing) => viewing.id))
  const keptCommunications = db.communications.filter((item) =>
    keptPropertyIds.has(item.property_id),
  )
  const keptClaims = db.claims.filter((claim) => keptPropertyIds.has(claim.property_id))
  const keptIssues = db.issues.filter((issue) => keptPropertyIds.has(issue.property_id))
  const keptVerificationTasks = db.verificationTasks.filter((task) =>
    keptPropertyIds.has(task.property_id),
  )
  const keptComparisonPlans = db.comparisonPlans.filter((plan) =>
    keptPlanIds.has(plan.plan_id),
  )
  const keptComparisonIds = new Set(keptComparisonPlans.map((plan) => plan.id))
  const keptItems = db.items.filter((item) => keptPropertyIds.has(item.property_id))
  const keptItemIds = new Set(keptItems.map((item) => item.id))
  const keptObservationIds = new Set(
    keptViewings.flatMap((viewing) =>
      (viewing.observations ?? []).map((observation) => observation.id),
    ),
  )
  const keptTargetIds = new Set<string>([
    ...keptPlanIds,
    ...keptPropertyIds,
    ...keptMaterialIds,
    ...keptViewingIds,
    ...keptObservationIds,
    ...keptCommunications.map((item) => item.id),
    ...keptClaims.map((claim) => claim.id),
    ...keptIssues.map((issue) => issue.id),
    ...keptVerificationTasks.map((task) => task.id),
    ...keptComparisonIds,
    ...keptItemIds,
  ])

  const demoProperties = baseline.properties.filter((property) =>
    demoPlanIds.has(property.plan_id),
  )
  const demoPropertyIds = new Set(demoProperties.map((property) => property.id))
  const demoMaterials = baseline.materials.filter((material) =>
    demoPlanIds.has(material.plan_id),
  )
  const demoMaterialIds = new Set(demoMaterials.map((material) => material.id))
  const demoViewings = baseline.viewings.filter((viewing) =>
    demoPropertyIds.has(viewing.property_id),
  )
  const demoCommunications = baseline.communications.filter((item) =>
    demoPropertyIds.has(item.property_id),
  )
  const demoClaims = baseline.claims.filter((claim) => demoPropertyIds.has(claim.property_id))
  const demoIssues = baseline.issues.filter((issue) => demoPropertyIds.has(issue.property_id))
  const demoVerificationTasks = baseline.verificationTasks.filter((task) =>
    demoPropertyIds.has(task.property_id),
  )
  const demoComparisonPlans = baseline.comparisonPlans.filter((plan) =>
    demoPlanIds.has(plan.plan_id),
  )
  const demoComparisonIds = new Set(demoComparisonPlans.map((plan) => plan.id))
  const demoItems = baseline.items.filter((item) => demoPropertyIds.has(item.property_id))
  const demoItemIds = new Set(demoItems.map((item) => item.id))
  const keptDifferenceIds = new Set(
    db.differences
      .filter((difference) => keptItemIds.has(difference.item_id))
      .map((difference) => difference.id),
  )
  const demoDifferenceIds = new Set(
    baseline.differences
      .filter((difference) => demoItemIds.has(difference.item_id))
      .map((difference) => difference.id),
  )

  db.plans = [...keptPlans, ...cloneRecord(baseline.plans.filter((plan) => demoPlanIds.has(plan.id)))]
  db.requirements = [
    ...db.requirements.filter((requirement) => keptPlanIds.has(requirement.plan_id)),
    ...cloneRecord(
      baseline.requirements.filter((requirement) => demoPlanIds.has(requirement.plan_id)),
    ),
  ]
  db.properties = [...keptProperties, ...cloneRecord(demoProperties)]
  db.propertyOverviews = [
    ...db.propertyOverviews.filter((overview) => keptPropertyIds.has(overview.property_id)),
    ...cloneRecord(
      baseline.propertyOverviews.filter((overview) =>
        demoPropertyIds.has(overview.property_id),
      ),
    ),
  ]
  db.items = [...keptItems, ...cloneRecord(demoItems)]
  db.itemHistory = [
    ...db.itemHistory.filter((history) => keptItemIds.has(history.item_id)),
    ...cloneRecord(baseline.itemHistory.filter((history) => demoItemIds.has(history.item_id))),
  ]
  db.itemPreviousStatus = Object.fromEntries(
    Object.entries(db.itemPreviousStatus).filter(([itemId]) => keptItemIds.has(itemId)),
  )
  db.differences = [
    ...db.differences.filter((difference) => keptItemIds.has(difference.item_id)),
    ...cloneRecord(
      baseline.differences.filter((difference) => demoItemIds.has(difference.item_id)),
    ),
  ]
  db.differenceCandidateValues = {
    ...Object.fromEntries(
      Object.entries(db.differenceCandidateValues).filter(([differenceId]) =>
        keptDifferenceIds.has(differenceId),
      ),
    ),
    ...cloneRecord(
      Object.fromEntries(
        Object.entries(baseline.differenceCandidateValues).filter(([differenceId]) =>
          demoDifferenceIds.has(differenceId),
        ),
      ),
    ),
  }
  db.materials = [...keptMaterials, ...cloneRecord(demoMaterials)]
  db.materialLinks = [
    ...db.materialLinks.filter((link) => keptMaterialIds.has(link.material_id)),
    ...cloneRecord(
      baseline.materialLinks.filter((link) => demoMaterialIds.has(link.material_id)),
    ),
  ]
  db.materialContents = Object.fromEntries(
    Object.entries(db.materialContents).filter(([materialId]) => keptMaterialIds.has(materialId)),
  )
  db.jobs = [
    ...db.jobs.filter(
      (job) => job.target_id === undefined || keptTargetIds.has(job.target_id),
    ),
    ...cloneRecord(baseline.jobs),
  ]
  db.viewings = [...keptViewings, ...cloneRecord(demoViewings)]
  db.communications = [...keptCommunications, ...cloneRecord(demoCommunications)]
  db.claims = [...keptClaims, ...cloneRecord(demoClaims)]
  db.issues = [...keptIssues, ...cloneRecord(demoIssues)]
  db.verificationTasks = [...keptVerificationTasks, ...cloneRecord(demoVerificationTasks)]
  db.comparisonPlans = [...keptComparisonPlans, ...cloneRecord(demoComparisonPlans)]
  db.comparisonResults = [
    ...db.comparisonResults.filter((result) => keptComparisonIds.has(result.comparison_id)),
    ...cloneRecord(
      baseline.comparisonResults.filter((result) =>
        demoComparisonIds.has(result.comparison_id),
      ),
    ),
  ]

  const activeMaterials = db.materials.filter((material) => !material.is_deleted)
  db.adminOverview = {
    plans: db.plans.length,
    properties: db.properties.length,
    materials: {
      pending: activeMaterials.filter((material) => material.parse_status === "pending").length,
      failed: activeMaterials.filter(
        (material) =>
          material.parse_status === "parse_failed" ||
          material.parse_status === "extraction_failed",
      ).length,
    },
    jobs: {
      queued: db.jobs.filter((job) => job.status === "queued").length,
      running: db.jobs.filter((job) => job.status === "running").length,
      failed: db.jobs.filter((job) => job.status === "failed").length,
      needs_manual: db.jobs.filter((job) => job.status === "needs_manual").length,
    },
  }

  return { plans: demoPlanIds.size }
}

export function getMockErrorSamples(): MockErrorSample[] {
  return getMockDb().errorSamples
}

export function getMockDataConflicts(): MockDataConflict[] {
  return getMockDb().conflicts
}

export function getMockConflictingAttachments(): Material[] {
  return getMockDb().conflictingAttachments
}
