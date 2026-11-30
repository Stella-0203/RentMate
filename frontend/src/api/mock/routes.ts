/**
 * Mock 路由表与统一分发（D1-S2-3A 建表；写路由按页面节奏接入——D1 认证、D2-B2 POST /plans、
 * D3-B1 需求组 POST/PATCH/DELETE、D3-B2-1 计划 PATCH 与房源 POST）
 *
 * 职责：method + path 匹配路由 → 提取 path/query 参数 → 读取 MockDb 组装响应。
 * 响应形状严格对照 API_OPENAPI_V1.yaml（分页 5 列表 / {items} 3 列表 / 单对象）。
 *
 * 边界：
 *   - 不做 HTTP 传输（真实 client 在后续阶段，通过 useMock 早分流调用本模块）；
 *   - 不反向导入真实 Client；
 *   - 不把 MockDb 整体序列化——全部响应按资源访问器组装，
 *     conflicts/conflictingAttachments/_scenario 等诊断数据禁止进入响应；
 *   - 错误码只用契约既有码（ERROR_CODE_V1）：Mock 无归属链概念，
 *     资源不存在统一 404 NOT_FOUND（errors.json 的 OVERREACH 样例供错误格式演示）；
 *   - 认证与会话（S2-3B-2-3）：register/login/logout/me 四路由 + 全局会话/CSRF 校验。
 *     除 register/login/me 外未登录一律 401 AUTH_REQUIRED；写请求（除 register/login）
 *     校验 X-CSRF-Token（403 CSRF_INVALID）；auth/me 无会话返回 401；
 *     登录口令＝email 匹配 fixture 用户（不区分大小写）+ 密码非空——Mock 演示规则，
 *     非真实认证；注册产生会话级临时用户（登出后不可再登录，无用户持久化，不存密码）。
 *   - /admin/overview 按 mock 用户 role 判定：非 admin 一律 404 OVERREACH
 *     （yaml:1932 + ERROR_CODE_V1 §3 admin 行；auth_me fixture 为 role=user，
 *     后台页演示需 mock owner 增补 admin 场景后方可访问）。
 */

import type {
  AdminOverview,
  ApiError,
  Claim,
  ClaimDisposition,
  Difference,
  ErrorCode,
  History,
  HistoryValueSnapshot,
  Item,
  ItemConfirmStatus,
  ItemDetail,
  ItemValueInput,
  Job,
  Material,
  PageMeta,
  Plan,
  Property,
  PropertyOverview,
  Requirement,
  RequirementImportance,
  RequirementKind,
  Result,
  User,
  VerificationTask,
  Viewing,
  Communication,
} from "../../types/api"

import type { MaterialImpact } from "./db"

import {
  addMockItemHistory,
  getMockAdminOverview,
  getMockDifferenceCandidateValue,
  getMockMaterialImpact,
  getMockUser,
  mockClaims,
  mockCommunications,
  mockComparisonResults,
  mockDifferences,
  mockItems,
  mockJobs,
  mockMaterials,
  mockPlans,
  mockProperties,
  mockRequirements,
  mockVerificationTasks,
  mockViewings,
  popMockItemPreviousStatus,
  setMockItemPreviousStatus,
} from "./db"

import { clearSession, getSession, getSessionUser, setSession, validateCsrf } from "./session"

import manifestFixture from "../../../../mock/fixtures/_manifest.json"

/* ---------------------------------------------------------------------------
 * 分发接口类型
 * ------------------------------------------------------------------------- */

export interface MockRequest {
  method: string
  path: string
  query?: Record<string, string>
  /** 预留：写路由阶段的 CSRF / Idempotency-Key 头；GET 阶段不消费 */
  headers?: Record<string, string>
  /**
   * 写请求体（S2-3B-1 预留）：unknown 由各写路由收窄为对应请求接口；
   * GET 处理器不消费；multipart 由 client 层提取为纯数据后传入，分发层不接触 File/Blob。
   */
  body?: unknown
}

export interface MockRouteResult<T = unknown> {
  status: number
  body: T
}

type MockHandler = (ctx: {
  params: Record<string, string>
  query: Record<string, string>
  /** 原样透传的写请求体（MockRequest.body）；GET 处理器不消费 */
  body?: unknown
  /** 归一化后的请求头（dispatch 恒传入，缺省为空对象）；logout 等处理器读取 X-CSRF-Token */
  headers: Record<string, string>
}) => unknown

interface MockRoute {
  method: string
  /** 不含 /api/v1 前缀；":name" 段为路径参数 */
  pattern: string
  handler: MockHandler
}

/* ---------------------------------------------------------------------------
 * 错误处理（包络依据 ERROR_CODE_V1 §1 / OpenAPI Error schema）
 * ------------------------------------------------------------------------- */

let mockRequestIdCounter = 0

class MockHttpError extends Error {
  readonly status: number
  readonly payload: ApiError

  constructor(status: number, payload: ApiError) {
    super(payload.message)
    this.status = status
    this.payload = payload
  }
}

function mockError(
  status: number,
  code: ErrorCode,
  message: string,
  details?: ApiError["details"],
): MockHttpError {
  mockRequestIdCounter += 1
  const request_id = `req_mock_${String(mockRequestIdCounter).padStart(3, "0")}`
  return new MockHttpError(status, { code, message, details: details ?? null, request_id })
}

function notFound(): MockHttpError {
  return mockError(404, "NOT_FOUND", "资源不存在")
}

/* ---------------------------------------------------------------------------
 * 通用工具
 * ------------------------------------------------------------------------- */

/** 剥离 /api/v1 前缀、查询串与多余斜杠，返回形如 "/plans/:id" 的匹配用路径 */
function normalizeRequestPath(rawPath: string): string {
  let path = rawPath.split("?")[0] ?? ""
  if (path === "/api/v1" || path === "/api/v1/") {
    path = "/"
  } else if (path.startsWith("/api/v1/")) {
    path = path.slice("/api/v1".length)
  }
  while (path.length > 1 && path.endsWith("/")) {
    path = path.slice(0, -1)
  }
  if (!path.startsWith("/")) {
    path = "/" + path
  }
  return path
}

/** 与路由模式匹配；":name" 段提取为参数，段数不符或字面量不一致返回 null */
function matchPattern(pattern: string, path: string): Record<string, string> | null {
  const patternSegments = pattern.split("/").filter((s) => s !== "")
  const pathSegments = path.split("/").filter((s) => s !== "")
  if (patternSegments.length !== pathSegments.length) {
    return null
  }
  const params: Record<string, string> = {}
  for (let i = 0; i < patternSegments.length; i += 1) {
    const patternSegment = patternSegments[i]
    const pathSegment = pathSegments[i]
    if (patternSegment.startsWith(":")) {
      let decodedSegment: string
      try {
        decodedSegment = decodeURIComponent(pathSegment)
      } catch {
        // 非法编码（如 %zz）：不裸抛 URIError，按统一错误包络返回 404 NOT_FOUND
        throw notFound()
      }
      params[patternSegment.slice(1)] = decodedSegment
    } else if (patternSegment !== pathSegment) {
      return null
    }
  }
  return params
}

/** 解析分页参数：默认 page=1 / size=20（yaml:44-49）；非法或 size>100 → 422 */
function parsePaging(query: Record<string, string>): { page: number; size: number } {
  const page = parsePagingField(query.page, "page", 1)
  const size = parsePagingField(query.size, "size", 20)
  if (size > 100) {
    throw mockError(422, "VALIDATION_FAILED", "分页参数非法", [
      { field: "size", issue: "exceeds_max_100" },
    ])
  }
  return { page, size }
}

function parsePagingField(raw: string | undefined, field: "page" | "size", fallback: number): number {
  if (raw === undefined || raw === "") {
    return fallback
  }
  const value = Number(raw)
  if (!Number.isInteger(value) || value < 1) {
    throw mockError(422, "VALIDATION_FAILED", "分页参数非法", [{ field, issue: "invalid" }])
  }
  return value
}

/** 分页切片：total 为筛选后的总记录数；页码越界返回空 items */
function paged<T>(list: readonly T[], page: number, size: number): PageMeta & { items: T[] } {
  const total = list.length
  const start = (page - 1) * size
  return { items: list.slice(start, start + size), page, size, total }
}

/** query 枚举筛选校验：非法值 → 422（值本身合法时由调用方执行过滤） */
function validateEnumFilter(value: string | undefined, field: string, allowed: readonly string[]): void {
  if (value !== undefined && !allowed.includes(value)) {
    throw mockError(422, "VALIDATION_FAILED", "筛选参数非法", [{ field, issue: "invalid" }])
  }
}

const ITEM_CONFIRM_STATUSES = ["pending", "confirmed", "recheck", "excluded"] as const satisfies readonly ItemConfirmStatus[]
const CLAIM_DISPOSITIONS = [
  "pending",
  "archived",
  "issue_created",
  "issue_linked",
  "kept",
  "ignored",
] as const satisfies readonly ClaimDisposition[]

/* ---------------------------------------------------------------------------
 * 处理器状态返回与认证请求体工具
 * ------------------------------------------------------------------------- */

/** 处理器可用此形式返回非 200 状态（如 logout 的 204）；普通返回值按 200 包装。
 * 收窄条件要求同时含 status(number) 与 body 键——现有 DTO 无同时具备两键者，无歧义。 */
export interface MockStatusBody {
  status: number
  body: unknown
}

function isStatusBody(value: unknown): value is MockStatusBody {
  if (value === null || typeof value !== "object") {
    return false
  }
  const record = value as Record<string, unknown>
  return (
    "status" in record && "body" in record && typeof record.status === "number"
  )
}

/** 写请求体安全读取：仅接受普通对象，其余（缺失/数组/原始值）返回 null */
function asRecord(body: unknown): Record<string, unknown> | null {
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    return null
  }
  return body as Record<string, unknown>
}

/** 可选 nullable 文本字段收窄（契约 type: [string, "null"]）：缺失或 null → null；
 * 非字符串记入 type 校验问题并按 null 处理，避免脏类型进入 DTO */
function optionalNullableText(
  value: unknown,
  field: string,
  issues: { field: string; issue: string }[],
): string | null {
  if (value === undefined || value === null) {
    return null
  }
  if (typeof value !== "string") {
    issues.push({ field, issue: "type" })
    return null
  }
  return value
}

/** 字段级校验问题（422 details 元素；结构与既有写路由内联 details 一致） */
interface ValidationIssue {
  field: string
  issue: string
}

/** kind 枚举收窄（yaml:722 hard|preference）：合法返回字面量；非法/缺失记 issue 并返回 null */
function asRequirementKind(
  value: unknown,
  field: string,
  issues: ValidationIssue[],
): RequirementKind | null {
  if (value === "hard" || value === "preference") {
    return value
  }
  issues.push({ field, issue: value === undefined ? "required" : "invalid" })
  return null
}

/** importance 收窄（yaml:149 可空整数 1-3）：undefined/null 视为未填；越界记 issue */
function asOptionalImportance(
  value: unknown,
  field: string,
  issues: ValidationIssue[],
): RequirementImportance | null {
  if (value === undefined || value === null) {
    return null
  }
  if (value === 1 || value === 2 || value === 3) {
    return value
  }
  issues.push({ field, issue: "invalid" })
  return null
}

/** 注册邮箱格式（Mock 级校验，契约 OpenAPI format: email） */
const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

/** 当前时间按契约输出格式生成（§1.2 输出 +08:00；Mock 简化按东八区） */
function nowIso(): string {
  return new Date(Date.now() + 8 * 3_600_000).toISOString().replace("Z", "+08:00")
}

/* ---------------------------------------------------------------------------
 * 资源定位与派生
 * ------------------------------------------------------------------------- */

function requirePlan(planId: string): Plan {
  const plan = mockPlans.byId(planId)
  if (plan === undefined) {
    throw notFound()
  }
  return plan
}

function requireProperty(pid: string): Property {
  const property = mockProperties.byId(pid)
  if (property === undefined) {
    throw notFound()
  }
  return property
}

/** B1：需求写操作后按 active 口径重算计划 requirement_count（API_CONTRACT_V1 §3.2：派生仅统计 active）。
 * 只更新计数字段——不改计划 updated_at，不触碰其他字段。 */
function syncPlanRequirementCount(planId: string): void {
  const activeCount = mockRequirements
    .all()
    .filter((requirement) => requirement.plan_id === planId && requirement.status === "active")
    .length
  mockPlans.update(planId, { requirement_count: activeCount })
}

/** B2-1：房源写操作后重算计划 property_count（API_CONTRACT_V1 §3.2：派生计数）。
 * 只更新计数字段——不改计划 updated_at，不触碰其他字段（与 syncPlanRequirementCount 同构）。 */
function syncPlanPropertyCount(planId: string): void {
  const propertyCount = mockProperties.all().filter((property) => property.plan_id === planId).length
  mockPlans.update(planId, { property_count: propertyCount })
}

/** PROP-05 档案总览为派生计数（契约 §3.4）：从 items 集合实时计算。
 * property_overview.json fixture 作为正确性基准（测试断言计算结果与其一致）。 */
function computePropertyOverview(pid: string): PropertyOverview {
  const items = mockItems.all().filter((item) => item.property_id === pid)
  const overview: PropertyOverview = {
    property_id: pid,
    sections: {
      pending: items.filter((i) => i.confirm_status === "pending").length,
      confirmed: items.filter((i) => i.confirm_status === "confirmed").length,
      recheck: items.filter((i) => i.confirm_status === "recheck").length,
      excluded: items.filter((i) => i.confirm_status === "excluded").length,
    },
    badges: {
      difference: items.filter((i) => i.has_open_difference).length,
      recheck: items.filter((i) => i.confirm_status === "recheck").length,
      source_unavailable: items.filter((i) => i.source_status === "unavailable").length,
    },
  }
  return overview
}

/** 列表投影：剥离 ItemDetail 的详情扩展（assertions/recheck_context 仅详情返回） */
function toItemListItem(detail: ItemDetail): Item {
  const { assertions, recheck_context, ...item } = detail
  void assertions
  void recheck_context
  return item
}

function requireItem(iid: string): ItemDetail {
  const item = mockItems.byId(iid)
  if (item === undefined) {
    throw notFound()
  }
  return item
}

/** 读取必填整数 version；缺失/非整数 → 422（契约确认/排除/恢复/recheck 均必填） */
function readVersion(record: Record<string, unknown> | null, issues: ValidationIssue[]): number | null {
  const raw = record?.version
  if (raw === undefined) {
    issues.push({ field: "version", issue: "required" })
    return null
  }
  if (typeof raw !== "number" || !Number.isInteger(raw)) {
    issues.push({ field: "version", issue: "type" })
    return null
  }
  return raw
}

type RecheckOutcome = "keep" | "adopt" | "split" | "uncertain"
const RECHECK_OUTCOMES = ["keep", "adopt", "split", "uncertain"] as const satisfies readonly RecheckOutcome[]

function asRecheckOutcome(value: unknown): RecheckOutcome | null {
  return typeof value === "string" && (RECHECK_OUTCOMES as readonly string[]).includes(value)
    ? (value as RecheckOutcome)
    : null
}

type DifferenceOutcome = "keep" | "adopt" | "split" | "uncertain"
const DIFFERENCE_OUTCOMES = ["keep", "adopt", "split", "uncertain"] as const satisfies readonly DifferenceOutcome[]

function asDifferenceOutcome(value: unknown): DifferenceOutcome | null {
  return typeof value === "string" && (DIFFERENCE_OUTCOMES as readonly string[]).includes(value)
    ? (value as DifferenceOutcome)
    : null
}

function requireDifference(did: string): Difference {
  const difference = mockDifferences.byId(did)
  if (difference === undefined) {
    throw notFound()
  }
  return difference
}

function readNote(record: Record<string, unknown> | null, issues: ValidationIssue[]): string | null {
  const raw = record?.note
  if (raw === undefined || raw === null) {
    return null
  }
  if (typeof raw !== "string") {
    issues.push({ field: "note", issue: "type" })
    return null
  }
  return raw
}

/** 乐观锁校验：不一致 → 409 VERSION_CONFLICT，绝不覆盖最新数据 */
function assertItemVersion(item: ItemDetail, version: number): void {
  if (item.version !== version) {
    throw mockError(409, "VERSION_CONFLICT", "内容已被修改，请刷新后重试", {
      expected_version: item.version,
      actual_version: version,
    })
  }
}

function itemValueSnapshot(item: ItemDetail): HistoryValueSnapshot {
  return {
    excerpt: null,
    value_text: item.value_text ?? null,
    value_number: item.value_number ?? null,
    value_bool: item.value_bool ?? null,
    value_unit: item.value_unit ?? null,
  }
}

function itemHasBaseline(item: ItemDetail): boolean {
  return (
    (item.baseline_value_text !== undefined && item.baseline_value_text !== null) ||
    (item.baseline_value_number !== undefined && item.baseline_value_number !== null) ||
    (item.baseline_value_bool !== undefined && item.baseline_value_bool !== null)
  )
}

function hasItemValueInput(input: ItemValueInput | undefined): boolean {
  return (
    input !== undefined &&
    ((input.value_text !== undefined && input.value_text !== null) ||
      (input.value_number !== undefined && input.value_number !== null))
  )
}

/** 收窄 confirm 的 value / recheck 的 payload；不接收 value_bool（本批只处理 text/number） */
function readItemValueInput(raw: unknown, issues: ValidationIssue[]): ItemValueInput | undefined {
  if (raw === undefined || raw === null) {
    return undefined
  }
  if (typeof raw !== "object" || Array.isArray(raw)) {
    issues.push({ field: "value", issue: "type" })
    return undefined
  }
  const record = raw as Record<string, unknown>
  const input: ItemValueInput = {}

  if (record.value_text !== undefined) {
    if (record.value_text !== null && typeof record.value_text !== "string") {
      issues.push({ field: "value_text", issue: "type" })
    } else {
      input.value_text = record.value_text as string | null
    }
  }
  if (record.value_number !== undefined) {
    if (
      record.value_number !== null &&
      (typeof record.value_number !== "number" || !Number.isFinite(record.value_number))
    ) {
      issues.push({ field: "value_number", issue: "type" })
    } else {
      input.value_number = record.value_number as number | null
    }
  }
  if (record.value_unit !== undefined) {
    if (record.value_unit !== null && typeof record.value_unit !== "string") {
      issues.push({ field: "value_unit", issue: "type" })
    } else {
      input.value_unit = record.value_unit as string | null
    }
  }

  if (
    input.value_text !== undefined &&
    input.value_text !== null &&
    input.value_number !== undefined &&
    input.value_number !== null
  ) {
    issues.push({ field: "value", issue: "mutually_exclusive" })
  }
  return input
}

/** 生成值列补丁；文本/数值互斥，提供一列时清空另一列 */
function applyItemValueInput(input: ItemValueInput): Partial<ItemDetail> {
  const patch: Partial<ItemDetail> = {}
  if (input.value_text !== undefined) {
    patch.value_text = input.value_text
  }
  if (input.value_number !== undefined) {
    patch.value_number = input.value_number
  }
  if (input.value_unit !== undefined) {
    patch.value_unit = input.value_unit
  }
  if (patch.value_text !== undefined && patch.value_text !== null) {
    patch.value_number = null
  }
  if (patch.value_number !== undefined && patch.value_number !== null) {
    patch.value_text = null
  }
  return patch
}

function appendItemHistory(
  itemId: string,
  eventType: History["event_type"],
  before: HistoryValueSnapshot,
  after: HistoryValueSnapshot | null,
): void {
  addMockItemHistory({
    item_id: itemId,
    event_type: eventType,
    before_value: before,
    after_value: after,
    actor: "user",
    created_at: nowIso(),
  })
}

/** 按契约排序：category，再 item_code；同 group 的兄弟项保持原相对顺序 */
function sortItemsForArchive(items: Item[]): Item[] {
  return [...items].sort((left, right) => {
    const byCategory = left.category.localeCompare(right.category, "zh-Hans-CN")
    if (byCategory !== 0) {
      return byCategory
    }
    const leftCode = left.item_code ?? ""
    const rightCode = right.item_code ?? ""
    return leftCode.localeCompare(rightCode)
  })
}

/** 材料按计划归属近似过滤（fixture 的材料集合即房源 …0001 的引用材料集；
 * 契约按材料引用（links）过滤，Mock 无 links 集合，取房源所属计划的材料集） */
function materialsForProperty(pid: string): Material[] {
  const property = requireProperty(pid)
  return mockMaterials.all().filter((material) => material.plan_id === property.plan_id)
}

/* ---------------------------------------------------------------------------
 * 路由表（GET 17 条 + 写 9 条；路径与响应形状以 API_OPENAPI_V1.yaml 为准）
 * 写路由接入节奏：D1 认证 3 条、D2-B2 POST /plans、D3-B1 需求组 POST/PATCH/DELETE、
 * D3-B2-1 计划 PATCH /plans/{plan_id} 与房源 POST /plans/{plan_id}/properties、
 * Day 1 房源详情 GET/PATCH /properties/{pid}。
 * ------------------------------------------------------------------------- */

const mockRoutes: MockRoute[] = [
  {
    method: "POST",
    pattern: "auth/register",
    handler: ({ body }) => {
      // 免会话/免 CSRF（契约 §4.1）。字段校验 → 重复校验 → 建临时用户+会话。
      const record = asRecord(body)
      const email = typeof record?.email === "string" ? record.email : ""
      const password = typeof record?.password === "string" ? record.password : ""
      const displayName = typeof record?.display_name === "string" ? record.display_name : ""
      const issues: { field: string; issue: string }[] = []
      if (!EMAIL_PATTERN.test(email)) {
        issues.push({ field: "email", issue: email === "" ? "required" : "format" })
      }
      if (password.length < 8) {
        issues.push({ field: "password", issue: password === "" ? "required" : "min_length" })
      }
      if (displayName.length < 1) {
        issues.push({ field: "display_name", issue: "required" })
      } else if (displayName.length > 40) {
        issues.push({ field: "display_name", issue: "max_length" })
      }
      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "注册信息校验失败", issues)
      }
      if (email.toLowerCase() === getMockUser().email.toLowerCase()) {
        throw mockError(422, "VALIDATION_FAILED", "注册信息校验失败", [
          { field: "email", issue: "duplicate" },
        ])
      }
      // 会话级临时用户：不写 fixture、不写业务库、不保存密码；
      // 登出后无用户持久化，不可再次登录（已批准的演示限制）。
      const user: User = {
        id: crypto.randomUUID(),
        email,
        display_name: displayName,
        role: "user",
        created_at: nowIso(),
      }
      setSession(user, crypto.randomUUID())
      return user
    },
  },
  {
    method: "POST",
    pattern: "auth/login",
    handler: ({ body }) => {
      // 免会话/免 CSRF。Mock 口令规则（已批准）：email 匹配 fixture 用户（不区分
      // 大小写）+ 密码非空；失败统一 401 AUTH_REQUIRED（契约 §1.4 不区分原因）。
      const record = asRecord(body)
      const email = typeof record?.email === "string" ? record.email : ""
      const password = typeof record?.password === "string" ? record.password : ""
      const fixtureUser = getMockUser()
      if (email.toLowerCase() !== fixtureUser.email.toLowerCase() || password === "") {
        throw mockError(401, "AUTH_REQUIRED", "邮箱或密码不正确")
      }
      setSession(fixtureUser, crypto.randomUUID())
      return fixtureUser
    },
  },
  {
    method: "POST",
    pattern: "auth/logout",
    handler: ({ headers }) => {
      // 会话存在性由全局校验保证（未登录已 401）；此处校验 CSRF 后清会话。
      if (!validateCsrf(headers?.["X-CSRF-Token"])) {
        throw mockError(403, "CSRF_INVALID", "请求校验失败，请刷新页面后重试")
      }
      clearSession()
      return { status: 204, body: null }
    },
  },
  {
    method: "GET",
    pattern: "auth/me",
    handler: () => {
      // 会话感知：无会话返回 401 AUTH_REQUIRED，不再无条件返回 fixture 用户
      const user = getSessionUser()
      if (user === null) {
        throw mockError(401, "AUTH_REQUIRED", "未登录或会话已失效")
      }
      return user
    },
  },
  {
    method: "GET",
    pattern: "plans",
    handler: ({ query }) => {
      const { page, size } = parsePaging(query)
      return paged(mockPlans.all(), page, size)
    },
  },
  {
    method: "POST",
    pattern: "plans",
    handler: ({ body }) => {
      // 契约 yaml:646-664：name 必填 1–80；city/area/note 可选 nullable；无 Idempotency-Key。
      // 会话与 CSRF 由 dispatch 全局校验；成功经 MockStatusBody 返回 201 + 完整 Plan
      //（is_demo/两计数按 D2-B2 已批准规则固定，时间戳复用 nowIso，仅内存态）。
      const record = asRecord(body)
      const issues: { field: string; issue: string }[] = []
      const rawName = record?.name
      let name = ""
      if (rawName === undefined) {
        issues.push({ field: "name", issue: "required" })
      } else if (typeof rawName !== "string") {
        issues.push({ field: "name", issue: "type" })
      } else if (rawName.length < 1) {
        issues.push({ field: "name", issue: "min_length" })
      } else if (rawName.length > 80) {
        issues.push({ field: "name", issue: "max_length" })
      } else {
        name = rawName
      }
      const city = optionalNullableText(record?.city, "city", issues)
      const area = optionalNullableText(record?.area, "area", issues)
      const note = optionalNullableText(record?.note, "note", issues)
      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "计划信息校验失败", issues)
      }
      const plan: Plan = {
        id: crypto.randomUUID(),
        name,
        city,
        area,
        note,
        is_demo: false,
        requirement_count: 0,
        property_count: 0,
        created_at: nowIso(),
        updated_at: nowIso(),
      }
      mockPlans.add(plan)
      return { status: 201, body: plan }
    },
  },
  {
    method: "GET",
    pattern: "plans/:planId",
    handler: ({ params }) => {
      const plan: Plan = requirePlan(params.planId)
      return plan
    },
  },
  {
    method: "PATCH",
    pattern: "plans/:planId",
    handler: ({ params, body }) => {
      // 契约 yaml:675-691：部分更新 name/city/area/note，未传字段保持原值；body 无 required，
      // 空 patch 合法（仅随成功刷新 updated_at）。yaml 未声明 422，但 API_CONTRACT_V1 §3.2
      // 规定 name 1-80——按已确认决策对非法输入返回 422（与 POST /plans 同构）。
      // city/area/note 可空：传 null 显式清空。请求体契约外字段不进入 patch，不写入。
      const plan = requirePlan(params.planId)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const patch: Partial<Plan> = {}

      if (record?.name !== undefined) {
        const rawName = record.name
        if (typeof rawName !== "string") {
          issues.push({ field: "name", issue: "type" })
        } else if (rawName.length < 1) {
          issues.push({ field: "name", issue: "min_length" })
        } else if (rawName.length > 80) {
          issues.push({ field: "name", issue: "max_length" })
        } else {
          patch.name = rawName
        }
      }
      if (record?.city !== undefined) {
        patch.city = optionalNullableText(record.city, "city", issues)
      }
      if (record?.area !== undefined) {
        patch.area = optionalNullableText(record.area, "area", issues)
      }
      if (record?.note !== undefined) {
        patch.note = optionalNullableText(record.note, "note", issues)
      }

      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "计划信息校验失败", issues)
      }

      // 部分更新：CollectionOps.update 为浅合并，未传字段保持原值；
      // updated_at 随每次成功 PATCH 刷新（与 B1 PATCH requirements 语义一致）
      const updated = mockPlans.update(plan.id, { ...patch, updated_at: nowIso() })
      if (updated === undefined) {
        throw notFound()
      }
      return updated
    },
  },
  {
    method: "GET",
    pattern: "plans/:planId/requirements",
    handler: ({ params, query }) => {
      requirePlan(params.planId)
      const { page, size } = parsePaging(query)
      // 软删除需求不进入列表（API-REQ-04 软删除：行保留、已删条目不出现）；total 为过滤后数量
      const requirements: Requirement[] = mockRequirements
        .all()
        .filter((r) => r.plan_id === params.planId && r.status !== "deleted")
      return paged(requirements, page, size)
    },
  },
  {
    method: "POST",
    pattern: "plans/:planId/requirements",
    handler: ({ params, body }) => {
      // 契约 yaml:708-732：name/kind/dimension 必填；长度按 API_CONTRACT_V1 §3.3
      //（name 1-80、content ≤2000）；importance 可选 1-3（yaml:149）；unit/operator/
      // value_number/value_text/item_code 可选 nullable，不加契约外约束。
      // plan_id 只取路径参数，请求体不可覆盖；会话与 CSRF 由 dispatch 全局校验。
      const plan = requirePlan(params.planId)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []

      const rawName = record?.name
      let name = ""
      if (rawName === undefined) {
        issues.push({ field: "name", issue: "required" })
      } else if (typeof rawName !== "string") {
        issues.push({ field: "name", issue: "type" })
      } else if (rawName.length < 1) {
        issues.push({ field: "name", issue: "min_length" })
      } else if (rawName.length > 80) {
        issues.push({ field: "name", issue: "max_length" })
      } else {
        name = rawName
      }

      const kind = asRequirementKind(record?.kind, "kind", issues)

      const rawDimension = record?.dimension
      let dimension = ""
      if (rawDimension === undefined) {
        issues.push({ field: "dimension", issue: "required" })
      } else if (typeof rawDimension !== "string") {
        issues.push({ field: "dimension", issue: "type" })
      } else if (rawDimension.length < 1) {
        issues.push({ field: "dimension", issue: "min_length" })
      } else if (rawDimension.length > 32) {
        issues.push({ field: "dimension", issue: "max_length" })
      } else {
        dimension = rawDimension
      }

      const content = optionalNullableText(record?.content, "content", issues)
      if (content !== null && content.length > 2000) {
        issues.push({ field: "content", issue: "max_length" })
      }
      const unit = optionalNullableText(record?.unit, "unit", issues)
      const operator = optionalNullableText(record?.operator, "operator", issues)
      const valueText = optionalNullableText(record?.value_text, "value_text", issues)
      const itemCode = optionalNullableText(record?.item_code, "item_code", issues)

      const rawValueNumber = record?.value_number
      let valueNumber: number | null = null
      if (rawValueNumber !== undefined && rawValueNumber !== null) {
        if (typeof rawValueNumber !== "number" || !Number.isFinite(rawValueNumber)) {
          issues.push({ field: "value_number", issue: "type" })
        } else {
          valueNumber = rawValueNumber
        }
      }

      const importance = asOptionalImportance(record?.importance, "importance", issues)

      if (issues.length > 0 || kind === null) {
        throw mockError(422, "VALIDATION_FAILED", "需求信息校验失败", issues)
      }
      const requirement: Requirement = {
        id: crypto.randomUUID(),
        plan_id: plan.id,
        name,
        content,
        kind,
        dimension,
        unit,
        operator,
        value_number: valueNumber,
        value_text: valueText,
        item_code: itemCode,
        importance,
        status: "active",
        created_at: nowIso(),
        updated_at: nowIso(),
      }
      mockRequirements.add(requirement)
      syncPlanRequirementCount(plan.id)
      return { status: 201, body: requirement }
    },
  },
  {
    method: "PATCH",
    pattern: "requirements/:rid",
    handler: ({ params, body }) => {
      // 契约 yaml:734-754：部分更新 name/content/kind/importance/status，未传字段保持原值。
      // 已删除再修改 → 409 STATE_ILLEGAL（ERROR_CODE_V1 §3 plans/requirements 行）；
      // shelved→active 本期不支持恢复 → 409（yaml:739/751；Q-API-2）。
      // PATCH 请求体无 plan_id 字段，跨计划改属在契约层面不可能（D3-B1 §6.6 边界）。
      const requirement = mockRequirements.byId(params.rid)
      if (requirement === undefined) {
        throw notFound()
      }
      if (requirement.status === "deleted") {
        throw mockError(409, "STATE_ILLEGAL", "需求已删除，不能再修改")
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const patch: Partial<Requirement> = {}

      if (record?.name !== undefined) {
        const rawName = record.name
        if (typeof rawName !== "string") {
          issues.push({ field: "name", issue: "type" })
        } else if (rawName.length < 1) {
          issues.push({ field: "name", issue: "min_length" })
        } else if (rawName.length > 80) {
          issues.push({ field: "name", issue: "max_length" })
        } else {
          patch.name = rawName
        }
      }

      if (record?.content !== undefined) {
        const content = optionalNullableText(record.content, "content", issues)
        if (content !== null && content.length > 2000) {
          issues.push({ field: "content", issue: "max_length" })
        } else {
          patch.content = content
        }
      }

      if (record?.kind !== undefined) {
        const kind = asRequirementKind(record.kind, "kind", issues)
        if (kind !== null) {
          patch.kind = kind
        }
      }

      if (record?.importance !== undefined) {
        patch.importance = asOptionalImportance(record.importance, "importance", issues)
      }

      if (record?.status !== undefined) {
        const rawStatus = record.status
        const nextStatus: "active" | "shelved" | null =
          rawStatus === "active" || rawStatus === "shelved" ? rawStatus : null
        if (nextStatus === null) {
          // PATCH status 仅开放 active/shelved（yaml:751），deleted 不经由本接口
          issues.push({ field: "status", issue: "invalid" })
        } else if (requirement.status === "shelved" && nextStatus === "active") {
          throw mockError(409, "STATE_ILLEGAL", "暂搁的需求本期不支持恢复")
        } else {
          patch.status = nextStatus
        }
      }

      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "需求信息校验失败", issues)
      }

      // 部分更新：CollectionOps.update 为浅合并，未传字段保持原值
      const updated = mockRequirements.update(requirement.id, { ...patch, updated_at: nowIso() })
      if (updated === undefined) {
        throw notFound()
      }
      syncPlanRequirementCount(updated.plan_id)
      return updated
    },
  },
  {
    method: "DELETE",
    pattern: "requirements/:rid",
    handler: ({ params }) => {
      // 契约 yaml:755-761：软删除（行保留、status 置 deleted），204 无正文；
      // 重复删除 → 409 STATE_ILLEGAL（D3 已确认决策，与 materials 重复删除先例同构）。
      const requirement = mockRequirements.byId(params.rid)
      if (requirement === undefined) {
        throw notFound()
      }
      if (requirement.status === "deleted") {
        throw mockError(409, "STATE_ILLEGAL", "需求已删除，不能重复删除")
      }
      mockRequirements.update(requirement.id, { status: "deleted", updated_at: nowIso() })
      syncPlanRequirementCount(requirement.plan_id)
      return { status: 204, body: null }
    },
  },
  {
    method: "GET",
    pattern: "plans/:planId/properties",
    handler: ({ params, query }) => {
      requirePlan(params.planId)
      const { page, size } = parsePaging(query)
      // B2-1：Property schema 与 fixtures 均无 created_at，不虚构时间字段——按数组插入序
      // 逆序输出（fixture 数组顺序视为既有展示顺序；新增经 add 追加到尾部，逆序后自然置顶）。
      // filter 产生新数组，逆序不改动内存库原序；排序在分页切片之前执行，total 仍为该计划全部房源数。
      const properties = mockProperties
        .all()
        .filter((p) => p.plan_id === params.planId)
        .reverse()
      return paged(properties, page, size)
    },
  },
  {
    method: "POST",
    pattern: "plans/:planId/properties",
    handler: ({ params, body }) => {
      // 契约 yaml:778-794：name 必填，source_channel/source_url 可选 nullable；201 + 完整 Property。
      // yaml 未声明 422/404，按已确认决策：计划不存在 404（与既有 GET properties requirePlan
      // 同构）、name 缺失/类型错误 422（与 POST /plans、B1 POST requirements 先例同构）。
      // name 契约无长度约束（F07 设计稿 120 为 UI UX 限制，Mock 不加契约外校验）。
      // plan_id 只取路径参数，请求体不可覆盖；status 默认 to_learn、三计数初始化 0
      // （Property schema + ENUM_DICTIONARY §3）；成功后重算 Plan.property_count
      // （仅计数，不动 updated_at，syncPlanPropertyCount 同构 B1）。会话与 CSRF 由 dispatch 全局校验。
      const plan = requirePlan(params.planId)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []

      const rawName = record?.name
      let name = ""
      if (rawName === undefined) {
        issues.push({ field: "name", issue: "required" })
      } else if (typeof rawName !== "string") {
        issues.push({ field: "name", issue: "type" })
      } else {
        name = rawName
      }

      const sourceChannel = optionalNullableText(record?.source_channel, "source_channel", issues)
      const sourceUrl = optionalNullableText(record?.source_url, "source_url", issues)

      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "房源信息校验失败", issues)
      }
      const property: Property = {
        id: crypto.randomUUID(),
        plan_id: plan.id,
        name,
        source_channel: sourceChannel,
        source_url: sourceUrl,
        status: "to_learn",
        material_count: 0,
        pending_item_count: 0,
        open_issue_count: 0,
      }
      mockProperties.add(property)
      syncPlanPropertyCount(plan.id)
      return { status: 201, body: property }
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid",
    handler: ({ params }) => {
      // 契约 yaml:796-802：房源详情。房源资源路径不含 plan_id，跨计划归属由页面
      // 以 property.plan_id 与路由 planId 比对后拒绝展示（Mock 无法从路径校验归属）。
      // 返回浅拷贝：Mock 内存库为活引用，避免页面持有后被他处写入静默改值。
      const property = requireProperty(params.pid)
      return { ...property }
    },
  },
  {
    method: "PATCH",
    pattern: "properties/:pid",
    handler: ({ params, body }) => {
      // 契约 yaml:803-820：部分更新 name/status/source_channel/source_url；未传字段保持原值。
      // 只接受契约开放字段，请求体其余键（含三计数/id/plan_id）一律忽略，不写入。
      // name 契约无长度约束（UI 的 120 为交互层 UX 限制），此处只校验类型；
      // status 为四态闭集（ENUM_DICTIONARY §3）；来源字段可空，传 null 显式清空。
      // yaml 未声明 404，按既有资源路由口径：不存在 → 404 NOT_FOUND。
      const property = requireProperty(params.pid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const patch: Partial<Property> = {}

      if (record?.name !== undefined) {
        if (typeof record.name !== "string") {
          issues.push({ field: "name", issue: "type" })
        } else {
          patch.name = record.name
        }
      }

      if (record?.status !== undefined) {
        const rawStatus = record.status
        if (
          rawStatus === "to_learn" ||
          rawStatus === "considering" ||
          rawStatus === "abandoned" ||
          rawStatus === "signed"
        ) {
          patch.status = rawStatus
        } else {
          issues.push({ field: "status", issue: "invalid" })
        }
      }

      if (record?.source_channel !== undefined) {
        patch.source_channel = optionalNullableText(record.source_channel, "source_channel", issues)
      }
      if (record?.source_url !== undefined) {
        patch.source_url = optionalNullableText(record.source_url, "source_url", issues)
      }

      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "房源信息校验失败", issues)
      }

      const updated = mockProperties.update(property.id, patch)
      if (updated === undefined) {
        throw notFound()
      }
      // 浅拷贝返回：Property 无 updated_at，计数为派生字段且不随本接口变化
      return { ...updated }
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid/overview",
    handler: ({ params }) => {
      // 档案总览是实时派生计数：写操作后必须反映最新 items。
      // property_overview.json 保留为初始 fixture 的正确性基准，不在路由层短路读取。
      const pid = requireProperty(params.pid).id
      const overview: PropertyOverview = computePropertyOverview(pid)
      return overview
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid/items",
    handler: ({ params, query }) => {
      requireProperty(params.pid)
      const confirmStatus = query.confirm_status
      validateEnumFilter(confirmStatus, "confirm_status", ITEM_CONFIRM_STATUSES)
      const category = query.category
      const { page, size } = parsePaging(query)
      let items = mockItems
        .all()
        .filter((item) => item.property_id === params.pid)
        .map(toItemListItem)
      if (confirmStatus !== undefined) {
        items = items.filter((item) => item.confirm_status === confirmStatus)
      }
      if (category !== undefined) {
        items = items.filter((item) => item.category === category)
      }
      return paged(sortItemsForArchive(items), page, size)
    },
  },
  {
    method: "GET",
    pattern: "items/:iid",
    handler: ({ params }) => {
      const detail = mockItems.byId(params.iid)
      if (detail === undefined) {
        throw notFound()
      }
      return detail
    },
  },
  {
    method: "POST",
    pattern: "items/:iid/confirm",
    handler: ({ params, body }) => {
      // 契约 yaml:1116：body { version, value?{value_text,value_number,value_unit} }；
      // value 省略=按候选原值确认；提供 value=修改后确认，原始断言摘录保持不变。
      const item = requireItem(params.iid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const version = readVersion(record, issues)
      const valueInput = readItemValueInput(record?.value, issues)
      if (issues.length > 0 || version === null) {
        throw mockError(422, "VALIDATION_FAILED", "确认参数校验失败", issues)
      }
      if (item.confirm_status !== "pending" && item.confirm_status !== "recheck") {
        throw mockError(409, "STATE_ILLEGAL", "当前状态不能确认")
      }
      assertItemVersion(item, version)

      const before = itemValueSnapshot(item)
      const patch = valueInput === undefined ? {} : applyItemValueInput(valueInput)
      const modified = valueInput !== undefined && Object.keys(valueInput).length > 0
      const nextText = patch.value_text !== undefined ? patch.value_text : item.value_text ?? null
      const nextNumber = patch.value_number !== undefined ? patch.value_number : item.value_number ?? null
      const nextUnit = patch.value_unit !== undefined ? patch.value_unit : item.value_unit ?? null

      const updated = mockItems.update(item.id, {
        ...patch,
        confirm_status: "confirmed",
        baseline_value_text: nextText,
        baseline_value_number: nextNumber,
        baseline_value_bool: item.value_bool ?? null,
        baseline_value_unit: nextUnit,
        version: item.version + 1,
        updated_at: nowIso(),
        recheck_context: null,
      })
      if (updated === undefined) {
        throw notFound()
      }
      appendItemHistory(item.id, modified ? "modified" : "confirmed", before, itemValueSnapshot(updated))
      return toItemListItem(updated)
    },
  },
  {
    method: "POST",
    pattern: "items/:iid/exclude",
    handler: ({ params, body }) => {
      // 契约 yaml:1142：body { version }；排除后不删除断言/基线，恢复时回到排除前状态。
      const item = requireItem(params.iid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const version = readVersion(record, issues)
      if (issues.length > 0 || version === null) {
        throw mockError(422, "VALIDATION_FAILED", "排除参数校验失败", issues)
      }
      if (item.confirm_status === "excluded") {
        throw mockError(409, "STATE_ILLEGAL", "信息项已排除")
      }
      assertItemVersion(item, version)

      setMockItemPreviousStatus(item.id, item.confirm_status)
      const updated = mockItems.update(item.id, {
        confirm_status: "excluded",
        version: item.version + 1,
        updated_at: nowIso(),
      })
      if (updated === undefined) {
        throw notFound()
      }
      appendItemHistory(item.id, "excluded", itemValueSnapshot(item), null)
      return toItemListItem(updated)
    },
  },
  {
    method: "POST",
    pattern: "items/:iid/restore",
    handler: ({ params, body }) => {
      // 契约 yaml:1162：body { version }；恢复必须回到排除前状态。
      // Mock 无历史库时，以排除前状态映射为准；初始 excluded fixture 无映射，
      // 按“是否有基线”回退：有基线→confirmed，无基线→pending。
      const item = requireItem(params.iid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const version = readVersion(record, issues)
      if (issues.length > 0 || version === null) {
        throw mockError(422, "VALIDATION_FAILED", "恢复参数校验失败", issues)
      }
      if (item.confirm_status !== "excluded") {
        throw mockError(409, "STATE_ILLEGAL", "只有已排除的信息项可以恢复")
      }
      assertItemVersion(item, version)

      const previous = popMockItemPreviousStatus(item.id) ?? (itemHasBaseline(item) ? "confirmed" : "pending")
      const restoredStatus: ItemConfirmStatus = previous === "excluded" ? "pending" : previous
      const updated = mockItems.update(item.id, {
        confirm_status: restoredStatus,
        version: item.version + 1,
        updated_at: nowIso(),
      })
      if (updated === undefined) {
        throw notFound()
      }
      appendItemHistory(item.id, "restored", itemValueSnapshot(item), itemValueSnapshot(updated))
      return toItemListItem(updated)
    },
  },
  {
    method: "POST",
    pattern: "items/:iid/recheck",
    handler: ({ params, body }) => {
      // 契约 yaml:1182 / API_CONTRACT_V1 §4.4：keep/adopt 回 confirmed；uncertain 保持
      // recheck 并开差异；split 需接口负责人确认兄弟项语义，本批不实现。
      const item = requireItem(params.iid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const version = readVersion(record, issues)
      const outcome = asRecheckOutcome(record?.outcome)
      if (outcome === null) {
        issues.push({ field: "outcome", issue: record?.outcome === undefined ? "required" : "invalid" })
      }
      if (issues.length > 0 || version === null || outcome === null) {
        throw mockError(422, "VALIDATION_FAILED", "重新核对参数校验失败", issues)
      }
      if (item.confirm_status !== "recheck") {
        throw mockError(409, "STATE_ILLEGAL", "当前不是待复核状态")
      }
      if (outcome === "split") {
        throw mockError(422, "VALIDATION_FAILED", "拆分信息待接口确认，本批不开放", [
          { field: "outcome", issue: "not_supported" },
        ])
      }
      assertItemVersion(item, version)

      const before = itemValueSnapshot(item)
      let updated: ItemDetail | undefined

      if (outcome === "uncertain") {
        updated = mockItems.update(item.id, {
          confirm_status: "recheck",
          has_open_difference: true,
          version: item.version + 1,
          updated_at: nowIso(),
        })
        if (updated === undefined) {
          throw notFound()
        }
        appendItemHistory(item.id, "difference_opened", before, itemValueSnapshot(updated))
      } else {
        const patch = outcome === "adopt" ? readItemValueInput(record?.payload, issues) : undefined
        const after = item.recheck_context?.after
        const adoptedInput =
          outcome === "adopt" && !hasItemValueInput(patch) && after !== undefined
            ? {
                value_text: after.value_text ?? null,
                value_number: after.value_number ?? null,
                value_unit: after.value_unit ?? null,
              }
            : patch
        if (issues.length > 0) {
          throw mockError(422, "VALIDATION_FAILED", "重新核对参数校验失败", issues)
        }
        if (outcome === "adopt" && !hasItemValueInput(adoptedInput)) {
          throw mockError(422, "VALIDATION_FAILED", "采纳新值缺少可用的值", [
            { field: "payload", issue: "required" },
          ])
        }
        const valuePatch = outcome === "adopt" ? applyItemValueInput(adoptedInput ?? {}) : {}
        const nextText = valuePatch.value_text !== undefined ? valuePatch.value_text : item.value_text ?? null
        const nextNumber = valuePatch.value_number !== undefined ? valuePatch.value_number : item.value_number ?? null
        const nextUnit = valuePatch.value_unit !== undefined ? valuePatch.value_unit : item.value_unit ?? null
        updated = mockItems.update(item.id, {
          ...valuePatch,
          confirm_status: "confirmed",
          has_open_difference: false,
          baseline_value_text: nextText,
          baseline_value_number: nextNumber,
          baseline_value_bool: item.value_bool ?? null,
          baseline_value_unit: nextUnit,
          version: item.version + 1,
          updated_at: nowIso(),
          recheck_context: null,
        })
        if (updated === undefined) {
          throw notFound()
        }
        appendItemHistory(item.id, "recheck_resolved", before, itemValueSnapshot(updated))
      }

      return { items: [toItemListItem(updated)] }
    },
  },
  {
    method: "GET",
    pattern: "items/:iid/differences",
    handler: ({ params }) => {
      // 契约 yaml:1259：返回该信息项的全部差异（含已处理）。
      requireItem(params.iid)
      return { items: mockDifferences.all().filter((difference) => difference.item_id === params.iid) }
    },
  },
  {
    method: "POST",
    pattern: "differences/:did/resolve",
    handler: ({ params, body }) => {
      // 契约 yaml:1275 / API_CONTRACT_V1 §4.5：version 是当前 Item.version；
      // keep→keep_baseline+resolved；adopt→adopt_new+resolved；uncertain 保持 open。
      // split 的 conditions 语义未确认，本批不开放。
      const difference = requireDifference(params.did)
      const item = requireItem(difference.item_id)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const version = readVersion(record, issues)
      const outcome = asDifferenceOutcome(record?.outcome)
      const note = readNote(record, issues)
      if (outcome === null) {
        issues.push({ field: "outcome", issue: record?.outcome === undefined ? "required" : "invalid" })
      }
      if (issues.length > 0 || version === null || outcome === null) {
        throw mockError(422, "VALIDATION_FAILED", "差异裁决参数校验失败", issues)
      }
      if (difference.status !== "open") {
        throw mockError(409, "STATE_ILLEGAL", "差异已处理")
      }
      assertItemVersion(item, version)
      if (outcome === "split") {
        throw mockError(422, "VALIDATION_FAILED", "拆分条件待接口确认，本批不开放", [
          { field: "outcome", issue: "not_supported" },
        ])
      }

      const before = itemValueSnapshot(item)

      if (outcome === "uncertain") {
        const updatedDifference = mockDifferences.update(difference.id, {
          status: "open",
          resolution_type: null,
          resolution_note: note,
          resolved_at: null,
        })
        if (updatedDifference === undefined) {
          throw notFound()
        }
        const updatedItem = mockItems.update(item.id, { has_open_difference: true })
        if (updatedItem === undefined) {
          throw notFound()
        }
        // uncertain 只更新差异记录，不改 Item 值/基线/版本；仍需用户后续处理。
        return { difference: updatedDifference, item: toItemListItem(updatedItem) }
      }

      const resolutionType = outcome === "keep" ? "keep_baseline" : "adopt_new"
      const updatedDifference = mockDifferences.update(difference.id, {
        status: "resolved",
        resolution_type: resolutionType,
        resolution_note: note,
        resolved_at: nowIso(),
      })
      if (updatedDifference === undefined) {
        throw notFound()
      }

      let updatedItem: ItemDetail | undefined
      if (outcome === "keep") {
        updatedItem = mockItems.update(item.id, {
          has_open_difference: false,
          version: item.version + 1,
          updated_at: nowIso(),
        })
      } else {
        // DifferenceDTO 只暴露来源摘录，不暴露结构化候选值；adopt 使用 Mock-only 映射。
        const candidate = getMockDifferenceCandidateValue(difference.id)
        if (candidate === undefined || !hasItemValueInput(candidate)) {
          throw mockError(422, "VALIDATION_FAILED", "Mock 差异候选值未配置", [
            { field: "outcome", issue: "candidate_missing" },
          ])
        }
        const valuePatch = applyItemValueInput(candidate)
        const nextText = valuePatch.value_text !== undefined ? valuePatch.value_text : item.value_text ?? null
        const nextNumber = valuePatch.value_number !== undefined ? valuePatch.value_number : item.value_number ?? null
        const nextUnit = valuePatch.value_unit !== undefined ? valuePatch.value_unit : item.value_unit ?? null
        updatedItem = mockItems.update(item.id, {
          ...valuePatch,
          has_open_difference: false,
          baseline_value_text: nextText,
          baseline_value_number: nextNumber,
          baseline_value_bool: item.value_bool ?? null,
          baseline_value_unit: nextUnit,
          version: item.version + 1,
          updated_at: nowIso(),
        })
      }
      if (updatedItem === undefined) {
        throw notFound()
      }
      appendItemHistory(item.id, "difference_resolved", before, itemValueSnapshot(updatedItem))
      return { difference: updatedDifference, item: toItemListItem(updatedItem) }
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid/materials",
    handler: ({ params, query }) => {
      const materials = materialsForProperty(params.pid)
      const { page, size } = parsePaging(query)
      return paged(materials, page, size)
    },
  },
  {
    method: "GET",
    pattern: "materials/:mid/impact",
    handler: ({ params }) => {
      const impact: MaterialImpact | undefined = getMockMaterialImpact(params.mid)
      if (impact === undefined) {
        throw notFound()
      }
      return impact
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid/viewings",
    handler: ({ params }) => {
      requireProperty(params.pid)
      const viewings: Viewing[] = mockViewings.all().filter((v) => v.property_id === params.pid)
      return { items: viewings }
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid/communications",
    handler: ({ params }) => {
      requireProperty(params.pid)
      const communications: Communication[] = mockCommunications.all().filter((c) => c.property_id === params.pid)
      return { items: communications }
    },
  },
  {
    method: "GET",
    pattern: "communications/:cid/claims",
    handler: ({ params, query }) => {
      const communication = mockCommunications.byId(params.cid)
      if (communication === undefined) {
        throw notFound()
      }
      const disposition = query.disposition
      validateEnumFilter(disposition, "disposition", CLAIM_DISPOSITIONS)
      const versionIds = new Set((communication.versions ?? []).map((v) => v.id))
      let claims: Claim[] = mockClaims
        .all()
        .filter(
          (c) => c.source_kind === "communication" && c.source_id !== undefined && versionIds.has(c.source_id),
        )
      if (disposition !== undefined) {
        claims = claims.filter((c) => c.disposition === disposition)
      }
      return { items: claims }
    },
  },
  {
    method: "GET",
    pattern: "verifications/:vid",
    handler: ({ params }) => {
      const task: VerificationTask | undefined = mockVerificationTasks.byId(params.vid)
      if (task === undefined) {
        throw notFound()
      }
      return task
    },
  },
  {
    method: "GET",
    pattern: "results/:rid",
    handler: ({ params }) => {
      const result: Result | undefined = mockComparisonResults.byId(params.rid)
      if (result === undefined) {
        throw notFound()
      }
      return result
    },
  },
  {
    method: "GET",
    pattern: "jobs/:jobId",
    handler: ({ params }) => {
      const job: Job | undefined = mockJobs.byId(params.jobId)
      if (job === undefined) {
        throw notFound()
      }
      return job
    },
  },
  {
    method: "GET",
    pattern: "admin/overview",
    handler: () => {
      // 非 admin 一律 404（yaml:1932 + ERROR_CODE_V1 §3 admin 行；
      // 提示"不存在"以符合 OVERREACH 防枚举语义）
      const user = getMockUser()
      if (user.role !== "admin") {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      const overview: AdminOverview = getMockAdminOverview()
      return overview
    },
  },
]

/* ---------------------------------------------------------------------------
 * 统一分发入口
 * ------------------------------------------------------------------------- */

/** 全局会话豁免路径：认证三入口（auth/me 的 401 语义在处理器内实现） */
function isAuthExemptPath(path: string): boolean {
  return path === "/auth/register" || path === "/auth/login" || path === "/auth/me"
}

/** 全局 CSRF 豁免：仅注册与登录（logout 需要校验） */
function isCsrfExemptPath(method: string, path: string): boolean {
  return method === "POST" && (path === "/auth/register" || path === "/auth/login")
}

export function dispatchMockRequest<T = unknown>(request: MockRequest): MockRouteResult<T> {
  const method = request.method.toUpperCase()
  const path = normalizeRequestPath(request.path)
  const query: Record<string, string> = { ...parseEmbeddedQuery(request.path), ...request.query }

  // 全局会话校验：除认证三入口外，未登录一律 401 AUTH_REQUIRED（先于路由匹配）
  if (!isAuthExemptPath(path) && getSession() === null) {
    const unauthorized = mockError(401, "AUTH_REQUIRED", "未登录或会话已失效")
    return { status: unauthorized.status, body: unauthorized.payload as T }
  }

  // 全局 CSRF 校验：写请求（除 register/login）必须携带与会话一致的 Token
  if (method !== "GET" && !isCsrfExemptPath(method, path) && !validateCsrf(request.headers?.["X-CSRF-Token"])) {
    const csrfInvalid = mockError(403, "CSRF_INVALID", "请求校验失败，请刷新页面后重试")
    return { status: csrfInvalid.status, body: csrfInvalid.payload as T }
  }

  for (const route of mockRoutes) {
    if (route.method !== method) {
      continue
    }
    try {
      const params = matchPattern(route.pattern, path)
      if (params !== null) {
        const output = route.handler({ params, query, body: request.body, headers: request.headers ?? {} })
        if (isStatusBody(output)) {
          return { status: output.status, body: (output.status === 204 ? null : output.body) as T }
        }
        return { status: 200, body: output as T }
      }
    } catch (error) {
      if (error instanceof MockHttpError) {
        return { status: error.status, body: error.payload as T }
      }
      throw error
    }
  }
  const unknownRoute = mockError(404, "NOT_FOUND", "资源不存在")
  return { status: unknownRoute.status, body: unknownRoute.payload as T }
}

/** 防御性解析内嵌在 path 中的查询串（正式调用应使用 request.query） */
function parseEmbeddedQuery(rawPath: string): Record<string, string> {
  const search = rawPath.split("?")[1]
  if (search === undefined || search === "") {
    return {}
  }
  const query: Record<string, string> = {}
  for (const pair of new URLSearchParams(search).entries()) {
    query[pair[0]] = pair[1]
  }
  return query
}

/* ---------------------------------------------------------------------------
 * dev-only 自检：路由表与 _manifest.json 的 GET 映射互相覆盖
 * ------------------------------------------------------------------------- */

/** 供测试直接调用；DEV 下模块加载时自动执行并告警 */
export function runManifestSelfCheck(): { ok: boolean; missingInRoutes: string[] } {
  const routeKeys = new Set(
    mockRoutes.map((route) => `${route.method} ${normalizePatternKey(route.pattern)}`),
  )
  const missingInRoutes: string[] = []
  for (const mapping of manifestFixture.mappings) {
    const [apiId, method, rawPath] = mapping.endpoint.split(/\s+/)
    if (method !== "GET") {
      continue
    }
    const path = (rawPath ?? "").replace(/（.*$/, "")
    const key = `${method} ${normalizePatternKey(path)}`
    if (!routeKeys.has(key)) {
      missingInRoutes.push(`${apiId} ${method} ${path}`)
    }
  }
  return { ok: missingInRoutes.length === 0, missingInRoutes }
}

/** 归一化路由键：路径参数段统一为 *（兼容 {id} 与 :planId 两种写法） */
function normalizePatternKey(pattern: string): string {
  return pattern
    .split("/")
    .filter((s) => s !== "")
    .map((s) => (s.startsWith(":") || s.startsWith("{") ? "*" : s))
    .join("/")
}

if (import.meta.env.DEV) {
  const selfCheck = runManifestSelfCheck()
  if (!selfCheck.ok) {
    console.warn("[mock] 路由表缺失以下 manifest GET 映射：", selfCheck.missingInRoutes)
  }
}
