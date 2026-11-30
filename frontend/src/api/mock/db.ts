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
  Difference,
  ErrorCode,
  History,
  ItemConfirmStatus,
  ItemDetail,
  ItemValueInput,
  Job,
  Material,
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
import jobsFixture from "../../../../mock/fixtures/jobs.json"
import materialImpactFixture from "../../../../mock/fixtures/material_impact.json"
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
export type MaterialLinkTargetType =
  | "property"
  | "communication"
  | "viewing_record"
  | "viewing_observation"
  | "verification_task"
  | "issue"

/** fixture 的 Mock-only 差异候选值；_candidate_value 会被 asDto 剥离，不进入 DTO */
type DifferenceFixture = Difference & { _candidate_value?: ItemValueInput }

/** 删除影响预览（API_CONTRACT_V1 §4.7；OpenAPI 为内联响应结构） */
export interface MaterialImpact {
  material_id: Uuid
  links: { target_type: MaterialLinkTargetType; target_id: Uuid; label?: string | null }[]
  affected_items: { will_clear: number; will_keep: number }
  will_clear_assertions: number
}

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
  materialImpacts: MaterialImpact[]
  jobs: Job[]
  viewings: Viewing[]
  communications: Communication[]
  claims: Claim[]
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
deepFreeze(jobsFixture)
deepFreeze(materialImpactFixture)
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

function createInitialDb(): MockDb {
  const conflicts: MockDataConflict[] = []
  const conflictingAttachments: Material[] = []
  const itemHistory: History[] = []
  const itemPreviousStatus: Record<Uuid, ItemConfirmStatus> = {}
  const differenceCandidateValues: Record<Uuid, ItemValueInput> = {}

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

  const jobs = asDto<Job[]>(jobsFixture.items)
  const viewings = asDto<Viewing[]>(viewingsListFixture.items)
  const claims = asDto<Claim[]>(claimsListFixture.items)
  const comparisonResults = [asDto<Result>(comparisonResultFixture)]
  const verificationTasks = [asDto<VerificationTask>(verificationTaskFixture)]
  const materialImpacts = [asDto<MaterialImpact>(materialImpactFixture)]
  const adminOverview = asDto<AdminOverview>(adminOverviewFixture)
  const user = asDto<User>(authMeFixture)
  const errorSamples = asDto<MockErrorSample[]>(errorsFixture.samples)

  // B3：悬空引用不做任何解析或校验——verification archive_item_id（…010/011/013/014）
  // 与 claims resulting_issue_id（…c001，issues 集合尚无 fixture）按原样存储。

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
    materialImpacts,
    jobs,
    viewings,
    communications,
    claims,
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

export function getMockMaterialImpact(materialId: Uuid): MaterialImpact | undefined {
  return getMockDb().materialImpacts.find((o) => o.material_id === materialId)
}

export function upsertMockMaterialImpact(record: MaterialImpact): MaterialImpact {
  const list = getMockDb().materialImpacts
  const index = list.findIndex((o) => o.material_id === record.material_id)
  if (index >= 0) {
    list[index] = record
  } else {
    list.push(record)
  }
  return record
}

export function getMockAdminOverview(): AdminOverview {
  return getMockDb().adminOverview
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
