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
  AiBindingCode,
  AiStatus,
  ApiError,
  ArchiveNewItemInput,
  ArchiveValueInput,
  Assertion,
  ChecklistItem,
  ChecklistItemSourceType,
  Claim,
  ClaimDisposeAction,
  ClaimDisposition,
  Communication,
  CommunicationChannel,
  CommunicationVersion,
  ComparisonDimension,
  ComparisonPlan,
  Difference,
  ErrorCode,
  History,
  HistoryValueSnapshot,
  Issue,
  IssueLink,
  IssueLinkTargetType,
  IssueStatus,
  Item,
  ItemConfirmStatus,
  ItemDetail,
  ItemValueInput,
  Job,
  JobStatus,
  Material,
  MaterialType,
  PageMeta,
  Plan,
  Property,
  PropertyOverview,
  Requirement,
  RequirementImportance,
  RequirementKind,
  Result,
  ResultCell,
  User,
  VerificationItem,
  VerificationItemCode,
  VerificationTask,
  Viewing,
  ViewingObservation,
} from "../../types/api"

import type { MaterialImpact, MaterialLinkTargetType } from "./db"

import {
  addMockItemHistory,
  addMockMaterialLink,
  getMockAdminOverview,
  getMockDifferenceCandidateValue,
  getMockItemHistory,
  getMockMaterialContent,
  getMockMaterialImpact,
  getMockMaterialLinks,
  getMockUser,
  hasAvailableItemAssertion,
  hasItemCandidateValue,
  hasMockMaterialLink,
  mockClaims,
  mockCommunications,
  mockComparisonPlans,
  mockComparisonResults,
  mockDifferences,
  mockIssues,
  mockItems,
  mockJobs,
  mockMaterials,
  mockPlans,
  mockProperties,
  mockRequirements,
  mockVerificationTasks,
  mockViewings,
  popMockItemPreviousStatus,
  removeMockMaterialLink,
  deleteMockMaterial,
  resetMockDemoData,
  setMockItemPreviousStatus,
  setMockMaterialContent,
} from "./db"

import { clearSession, getSession, getSessionUser, setSession, validateCsrf } from "./session"

import { MAX_PASTED_TEXT_LENGTH, MAX_UPLOAD_BYTES } from "../../utils/upload"

import {
  MOCK_DOCX_BASE64,
  MOCK_IMAGE_JPEG_BASE64,
  MOCK_PDF_BASE64,
} from "./material-assets"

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

/** 问题日志 id：契约 bigserial 整数，避免沿用 UUID 字符串 */
let mockIssueLogIdCounter = 1000

function nextMockIssueLogId(): number {
  mockIssueLogIdCounter += 1
  return mockIssueLogIdCounter
}

/** 看房整理幂等键 → job_id（页面刷新后随模块重置） */
const mockOrganizeJobs = new Map<string, string>()

/** 材料重新提取幂等键 → job_id（键含材料 id，避免不同材料互相重放） */
const mockExtractJobs = new Map<string, string>()

/** 合同核对创建幂等键 → {verification_id, job_id} */
const mockVerificationCreates = new Map<string, { verification_id: string; job_id: string }>()

/** 比较快照生成幂等键 → result_id */
const mockComparisonGenerates = new Map<string, string>()

/** P3.2-A Mock 智能识别状态（仅演示；真实环境由 GET /ai/status 返回） */
const MOCK_AI_GENERATION = "mock-config-generation-1"
const MOCK_MODEL_TASK_TYPES = new Set([
  "extract_material",
  "extract_commitments",
  "organize_observation",
  "extract_contract_items",
])

function mockAiStatusForUser(user: User | null): AiStatus {
  const isNormal = user !== null && user.role === "user"
  return {
    configured: true,
    enabled: true,
    provider: "deepseek",
    model: "deepseek-flash",
    key_configured: true,
    installation_id: "00000000-0000-4000-8000-00000000a101",
    bound: isNormal,
    bound_to_current_user: isNormal,
    bound_user: isNormal
      ? { display_name: user.display_name, email: user.email }
      : null,
    state: isNormal ? "ready" : "ineligible",
    config_generation: MOCK_AI_GENERATION,
    max_calls_per_job: 1,
    timeout_seconds: 120,
    max_context_chars: 64000,
    worker: {
      running: true,
      status: "running",
      heartbeat_at: nowIso(),
      mode: "cleanup+ai",
      ai_state: "ready",
    },
  }
}

function finishMockModelJob(job: Job): void {
  const timestamp = nowIso()
  if (job.task_type === "extract_material") {
    const patch = {
      status: "succeeded" as const,
      attempt: Math.max(1, job.attempt),
      started_at: timestamp,
      finished_at: timestamp,
      authorized: true,
      authorization_generation: MOCK_AI_GENERATION,
    }
    mockJobs.update(job.id, patch)
    const material = mockMaterials.byId(job.target_id ?? "")
    if (material !== undefined) {
      mockMaterials.update(material.id, { latest_job: { ...job, ...patch } })
    }
    return
  }
  if (job.task_type === "organize_observation") {
    const viewing = mockViewings.byId(job.target_id ?? "")
    let created = 0
    if (viewing !== undefined) {
      for (const observation of viewing.observations ?? []) {
        const already = mockClaims
          .all()
          .some(
            (claim) =>
              claim.source_kind === "viewing_observation" &&
              claim.source_id === observation.id,
          )
        if (already) {
          continue
        }
        mockClaims.add({
          id: crypto.randomUUID(),
          property_id: viewing.property_id,
          claim_type: "open_question",
          content: observation.content,
          excerpt: observation.content,
          content_modified: false,
          disposition: "pending",
          source_kind: "viewing_observation",
          source_id: observation.id,
          resulting_item_id: null,
          resulting_issue_id: null,
          available_for_verification: false,
          created_at: timestamp,
          current_round: true,
        })
        created += 1
      }
    }
    mockJobs.update(job.id, {
      status: "succeeded",
      attempt: Math.max(1, job.attempt),
      started_at: timestamp,
      finished_at: timestamp,
      result_summary: { created },
      authorized: true,
      authorization_generation: MOCK_AI_GENERATION,
    })
    return
  }
  if (job.task_type === "extract_contract_items") {
    const task = mockVerificationTasks.byId(job.target_id ?? "")
    if (task !== undefined) {
      mockVerificationTasks.update(task.id, { status: "completed" })
    }
    mockJobs.update(job.id, {
      status: "succeeded",
      attempt: Math.max(1, job.attempt),
      started_at: timestamp,
      finished_at: timestamp,
      authorized: true,
      authorization_generation: MOCK_AI_GENERATION,
    })
    return
  }
  if (job.task_type === "extract_commitments") {
    const versionId = job.target_id ?? ""
    for (const communication of mockCommunications.all()) {
      const versions = communication.versions ?? [communication.current_version]
      const version = versions.find((candidate) => candidate.id === versionId)
      if (version !== undefined) {
        extractCommunicationClaims(communication, version)
        break
      }
    }
    mockJobs.update(job.id, {
      status: "succeeded",
      attempt: Math.max(1, job.attempt),
      started_at: timestamp,
      finished_at: timestamp,
      authorized: true,
      authorization_generation: MOCK_AI_GENERATION,
    })
    return
  }
  mockJobs.update(job.id, {
    status: "succeeded",
    attempt: Math.max(1, job.attempt),
    started_at: timestamp,
    finished_at: timestamp,
  })
}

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

/** Mock 上传材料类型推导（与后端 material_type 值域一致；最终以后端校验为准） */
function materialTypeForUpload(mimeType: string, isPaste: boolean): MaterialType {
  if (isPaste) {
    return "text"
  }
  const mime = mimeType.trim().toLowerCase()
  if (mime.startsWith("image/")) {
    return "image"
  }
  if (mime === "application/pdf") {
    return "pdf"
  }
  if (mime.includes("wordprocessingml") || mime === "application/msword") {
    return "word"
  }
  if (mime.startsWith("text/") || mime === "application/json") {
    return "text"
  }
  return "other"
}

/** 与路由模式匹配；":name" 段提取为参数，段数不符或字面量不一致返回 null */function matchPattern(pattern: string, path: string): Record<string, string> | null {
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

const MATERIAL_LINK_TARGET_TYPES = [
  "property",
  "communication",
  "viewing_record",
  "viewing_observation",
  "verification_task",
  "issue",
] as const satisfies readonly MaterialLinkTargetType[]

const CHECKLIST_SOURCE_TYPES = [
  "requirement",
  "confirmed_item",
  "pending_item",
  "difference_item",
] as const satisfies readonly ChecklistItemSourceType[]

const ISSUE_STATUSES = [
  "tracking",
  "resolved",
  "closed_unresolved",
] as const satisfies readonly IssueStatus[]

const ISSUE_LINK_TARGET_TYPES = [
  "information_item",
  "material",
  "viewing_record",
  "extracted_claim",
  "verification_item",
] as const satisfies readonly IssueLinkTargetType[]

const JOB_STATUSES = [
  "queued",
  "running",
  "succeeded",
  "failed",
  "needs_manual",
  "cancelled",
] as const satisfies readonly JobStatus[]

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
 * 开发专用管理员测试身份（F09 验收）
 *
 * 仅 import.meta.env.DEV 且显式配置 VITE_DEV_ADMIN_EMAIL / VITE_DEV_ADMIN_PASSWORD 时生效；
 * 生产构建中 DEV 为 false，且未配置变量时不会创建管理员会话。凭据不写入源码，
 * 不修改共享 fixtures，也不提升普通用户角色。
 *
 * 本地验收示例（Git Bash）：
 *   VITE_DEV_ADMIN_EMAIL=admin@example.com \
 *   VITE_DEV_ADMIN_PASSWORD=admin-demo-password npm run dev
 * ------------------------------------------------------------------------- */

interface DevAdminIdentity {
  email: string
  password: string
  user: User
}

function getDevAdminIdentity(): DevAdminIdentity | null {
  if (!import.meta.env.DEV) {
    return null
  }
  const rawEmail = import.meta.env.VITE_DEV_ADMIN_EMAIL
  const password = import.meta.env.VITE_DEV_ADMIN_PASSWORD
  const email = typeof rawEmail === "string" ? rawEmail.trim() : ""
  if (email === "" || typeof password !== "string" || password === "") {
    return null
  }
  return {
    email: email.toLowerCase(),
    password,
    user: {
      id: "00000000-0000-4000-8000-00000000ad01",
      email,
      display_name: "开发管理员（Mock）",
      role: "admin",
      created_at: "2026-12-05T00:00:00+08:00",
    },
  }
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

function requireMaterial(mid: string): Material {
  const material = mockMaterials.byId(mid)
  if (material === undefined) {
    throw notFound()
  }
  return material
}

function propertyPlanId(pid: string): string | null {
  return mockProperties.byId(pid)?.plan_id ?? null
}

/** 材料引用目标的计划归属；目标不存在返回 null（OpenAPI MAT-09 要求同计划） */
function targetPlanId(targetType: MaterialLinkTargetType, targetId: string): string | null {
  switch (targetType) {
    case "property":
      return propertyPlanId(targetId)
    case "communication": {
      const communication = mockCommunications.byId(targetId)
      return communication === undefined ? null : propertyPlanId(communication.property_id)
    }
    case "viewing_record": {
      const viewing = mockViewings.byId(targetId)
      return viewing === undefined ? null : propertyPlanId(viewing.property_id)
    }
    case "viewing_observation": {
      const viewing = mockViewings
        .all()
        .find((candidate) => (candidate.observations ?? []).some((observation) => observation.id === targetId))
      return viewing === undefined ? null : propertyPlanId(viewing.property_id)
    }
    case "verification_task": {
      const task = mockVerificationTasks.byId(targetId)
      return task === undefined ? null : propertyPlanId(task.property_id)
    }
    case "issue": {
      const issue = mockIssues.byId(targetId)
      return issue === undefined ? null : propertyPlanId(issue.property_id)
    }
  }
}

function targetLabel(targetType: MaterialLinkTargetType, targetId: string): string | null {
  switch (targetType) {
    case "property":
      return mockProperties.byId(targetId)?.name ?? null
    case "communication": {
      const communication = mockCommunications.byId(targetId)
      return communication?.counterparty ?? communication?.occurred_at ?? null
    }
    case "viewing_record": {
      const viewing = mockViewings.byId(targetId)
      return viewing === undefined ? null : `看房 ${viewing.viewed_at}`
    }
    case "viewing_observation": {
      const observation = mockViewings
        .all()
        .flatMap((viewing) => viewing.observations ?? [])
        .find((candidate) => candidate.id === targetId)
      return observation?.content ?? null
    }
    case "verification_task":
      return "合同核对任务"
    case "issue":
      return mockIssues.byId(targetId)?.title ?? null
  }
}

function asMaterialLinkTargetType(value: unknown): MaterialLinkTargetType | null {
  return typeof value === "string" && (MATERIAL_LINK_TARGET_TYPES as readonly string[]).includes(value)
    ? (value as MaterialLinkTargetType)
    : null
}

/** Mock 二进制样例 base64 → Blob（仅 Mock 分支使用） */
function base64ToBlob(base64: string, contentType: string): Blob {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index)
  }
  return new Blob([bytes], { type: contentType })
}

function asChecklistSourceType(value: unknown): ChecklistItemSourceType | null {
  return typeof value === "string" && (CHECKLIST_SOURCE_TYPES as readonly string[]).includes(value)
    ? (value as ChecklistItemSourceType)
    : null
}

function asIssueStatus(value: unknown): IssueStatus | null {
  return typeof value === "string" && (ISSUE_STATUSES as readonly string[]).includes(value)
    ? (value as IssueStatus)
    : null
}

function asIssueLinkTargetType(value: unknown): IssueLinkTargetType | null {
  return typeof value === "string" && (ISSUE_LINK_TARGET_TYPES as readonly string[]).includes(value)
    ? (value as IssueLinkTargetType)
    : null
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

/** recheck payload 的值字段（OpenAPI 允许 value_bool；confirm 仍不开放） */
interface RecheckValueFields {
  value_text?: string | null
  value_number?: number | null
  value_bool?: boolean | null
  value_unit?: string | null
}

interface RecheckSplitSideInput extends RecheckValueFields {
  condition_label: string
  name?: string | null
}

interface RecheckSplitPayloadInput {
  original: RecheckSplitSideInput
  sibling: RecheckSplitSideInput
}

function readRecheckValueFields(
  raw: unknown,
  issues: ValidationIssue[],
  prefix: string,
): RecheckValueFields | undefined {
  if (raw === undefined || raw === null) {
    return undefined
  }
  if (typeof raw !== "object" || Array.isArray(raw)) {
    issues.push({ field: prefix, issue: "type" })
    return undefined
  }
  const record = raw as Record<string, unknown>
  const input: RecheckValueFields = {}

  if (record.value_text !== undefined) {
    if (record.value_text !== null && typeof record.value_text !== "string") {
      issues.push({ field: `${prefix}.value_text`, issue: "type" })
    } else {
      input.value_text = record.value_text as string | null
    }
  }
  if (record.value_number !== undefined) {
    if (
      record.value_number !== null &&
      (typeof record.value_number !== "number" || !Number.isFinite(record.value_number))
    ) {
      issues.push({ field: `${prefix}.value_number`, issue: "type" })
    } else {
      input.value_number = record.value_number as number | null
    }
  }
  if (record.value_bool !== undefined) {
    if (record.value_bool !== null && typeof record.value_bool !== "boolean") {
      issues.push({ field: `${prefix}.value_bool`, issue: "type" })
    } else {
      input.value_bool = record.value_bool as boolean | null
    }
  }
  if (record.value_unit !== undefined) {
    if (record.value_unit !== null && typeof record.value_unit !== "string") {
      issues.push({ field: `${prefix}.value_unit`, issue: "type" })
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
    issues.push({ field: prefix, issue: "mutually_exclusive" })
  }
  return input
}

function readRecheckSplitSide(
  raw: unknown,
  prefix: string,
  issues: ValidationIssue[],
): RecheckSplitSideInput | null {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    issues.push({ field: `${prefix}.condition_label`, issue: raw === undefined || raw === null ? "required" : "type" })
    return null
  }
  const record = raw as Record<string, unknown>
  const rawLabel = record.condition_label
  if (typeof rawLabel !== "string" || rawLabel.trim() === "") {
    issues.push({
      field: `${prefix}.condition_label`,
      issue: rawLabel === undefined ? "required" : "invalid",
    })
    return null
  }
  const fields = readRecheckValueFields(raw, issues, prefix) ?? {}
  let name: string | null | undefined
  if (record.name !== undefined) {
    if (record.name !== null && typeof record.name !== "string") {
      issues.push({ field: `${prefix}.name`, issue: "type" })
    } else {
      name = record.name as string | null
    }
  }
  return {
    ...fields,
    condition_label: rawLabel.trim(),
    ...(name !== undefined ? { name } : {}),
  }
}

function readRecheckSplitPayload(
  raw: unknown,
  issues: ValidationIssue[],
): RecheckSplitPayloadInput | null {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    issues.push({ field: "payload", issue: raw === undefined || raw === null ? "required" : "type" })
    return null
  }
  const record = raw as Record<string, unknown>
  const original = readRecheckSplitSide(record.original, "payload.original", issues)
  const sibling = readRecheckSplitSide(record.sibling, "payload.sibling", issues)
  if (original === null || sibling === null) {
    return null
  }
  return { original, sibling }
}

function hasRecheckValueInput(input: RecheckValueFields | undefined): boolean {
  return (
    input !== undefined &&
    ((input.value_text !== undefined && input.value_text !== null && input.value_text.trim() !== "") ||
      (input.value_number !== undefined && input.value_number !== null) ||
      (input.value_bool !== undefined && input.value_bool !== null))
  )
}

function applyRecheckValueInput(input: RecheckValueFields): Partial<ItemDetail> {
  const patch: Partial<ItemDetail> = {}
  if (input.value_text !== undefined) {
    patch.value_text = input.value_text
  }
  if (input.value_number !== undefined) {
    patch.value_number = input.value_number
  }
  if (input.value_bool !== undefined) {
    patch.value_bool = input.value_bool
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

function resolveRecheckValues(
  input: RecheckValueFields,
  fallback: Required<RecheckValueFields>,
): Required<RecheckValueFields> {
  const text = input.value_text !== undefined ? input.value_text : fallback.value_text
  const number = input.value_number !== undefined ? input.value_number : fallback.value_number
  const bool = input.value_bool !== undefined ? input.value_bool : fallback.value_bool
  const unit = input.value_unit !== undefined ? input.value_unit : fallback.value_unit
  if (text !== null && number !== null) {
    // 校验阶段已拒绝；这里优先保留显式文本，避免同时写入两列
    return { value_text: text, value_number: null, value_bool: bool, value_unit: unit }
  }
  return { value_text: text, value_number: number, value_bool: bool, value_unit: unit }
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

/** 引用到该房源的 active 材料（A1：按 property link 过滤，不再按计划近似） */
function materialsForProperty(pid: string): Material[] {
  const property = requireProperty(pid)
  const linkedIds = new Set(
    getMockMaterialLinks()
      .filter((link) => link.target_type === "property" && link.target_id === pid)
      .map((link) => link.material_id),
  )
  return mockMaterials
    .all()
    .filter((material) => material.plan_id === property.plan_id && linkedIds.has(material.id))
}

function readChecklistItem(
  raw: unknown,
  index: number,
  issues: ValidationIssue[],
): ChecklistItem | null {
  const prefix = `checklist[${index}]`
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    issues.push({ field: prefix, issue: "type" })
    return null
  }
  const record = raw as Record<string, unknown>
  const rawId = record.id
  const rawText = record.text
  const rawSourceType = record.source_type
  const rawChecked = record.checked
  const rawOrder = record.order
  if (typeof rawId !== "string" || rawId === "") {
    issues.push({ field: `${prefix}.id`, issue: rawId === undefined ? "required" : "type" })
  }
  if (typeof rawText !== "string") {
    issues.push({ field: `${prefix}.text`, issue: rawText === undefined ? "required" : "type" })
  }
  const sourceType = asChecklistSourceType(rawSourceType)
  if (sourceType === null) {
    issues.push({
      field: `${prefix}.source_type`,
      issue: rawSourceType === undefined ? "required" : "invalid",
    })
  }
  if (typeof rawChecked !== "boolean") {
    issues.push({
      field: `${prefix}.checked`,
      issue: rawChecked === undefined ? "required" : "type",
    })
  }
  if (typeof rawOrder !== "number" || !Number.isInteger(rawOrder)) {
    issues.push({
      field: `${prefix}.order`,
      issue: rawOrder === undefined ? "required" : "type",
    })
  }
  const sourceRef = optionalNullableText(record.source_ref, `${prefix}.source_ref`, issues)
  const note = optionalNullableText(record.note, `${prefix}.note`, issues)
  if (
    issues.length > 0 ||
    typeof rawId !== "string" ||
    typeof rawText !== "string" ||
    typeof rawChecked !== "boolean" ||
    typeof rawOrder !== "number" ||
    sourceType === null
  ) {
    return null
  }
  return {
    id: rawId,
    text: rawText,
    source_type: sourceType,
    source_ref: sourceRef,
    checked: rawChecked,
    note,
    order: rawOrder,
  }
}

/** B13：PATCH checklist 为整份替换；返回 null 表示存在字段问题 */
function readChecklist(raw: unknown, issues: ValidationIssue[]): ChecklistItem[] | null {
  if (!Array.isArray(raw)) {
    issues.push({ field: "checklist", issue: "type" })
    return null
  }
  const items: ChecklistItem[] = []
  for (let index = 0; index < raw.length; index += 1) {
    const item = readChecklistItem(raw[index], index, issues)
    if (item !== null) {
      items.push(item)
    }
  }
  return issues.length > 0 ? null : items
}

/** 看房清单缺省生成：待确认项 + 差异项 + 生效中的硬性需求（阶段五 §4 ViewingService.create） */
function buildViewingChecklist(propertyId: string): ChecklistItem[] {
  const property = requireProperty(propertyId)
  const pendingItems = mockItems
    .all()
    .filter(
      (item) =>
        item.property_id === propertyId &&
        item.confirm_status === "pending" &&
        !item.has_open_difference,
    )
  const differenceItems = mockItems
    .all()
    .filter(
      (item) =>
        item.property_id === propertyId &&
        item.has_open_difference &&
        item.confirm_status !== "excluded",
    )
  const hardRequirements = mockRequirements
    .all()
    .filter(
      (requirement) =>
        requirement.plan_id === property.plan_id &&
        requirement.status === "active" &&
        requirement.kind === "hard",
    )

  const itemText = (item: ItemDetail): string => {
    const label = item.condition_label?.trim() ?? ""
    return label !== "" && !item.name.includes(label) ? `${item.name}（${label}）` : item.name
  }
  const rows: Omit<ChecklistItem, "id" | "order">[] = []
  for (const item of pendingItems) {
    rows.push({
      text: itemText(item),
      source_type: "pending_item",
      source_ref: item.id,
      checked: false,
      note: null,
    })
  }
  for (const item of differenceItems) {
    rows.push({
      text: itemText(item),
      source_type: "difference_item",
      source_ref: item.id,
      checked: false,
      note: null,
    })
  }
  for (const requirement of hardRequirements) {
    rows.push({
      text: requirement.name,
      source_type: "requirement",
      source_ref: requirement.id,
      checked: false,
      note: null,
    })
  }
  return rows.map((row, index) => ({
    id: crypto.randomUUID(),
    ...row,
    order: index + 1,
  }))
}

function emptyValueSnapshot(): HistoryValueSnapshot {
  return { excerpt: null, value_text: null, value_number: null, value_bool: null, value_unit: null }
}

/* ---------------------------------------------------------------------------
 * 沟通与 Claim 处置（F22/F23）
 * ------------------------------------------------------------------------- */

const COMMUNICATION_CHANNELS = ["wechat", "phone", "offline", "other"] as const satisfies readonly CommunicationChannel[]
const CLAIM_DISPOSE_ACTIONS = [
  "archive",
  "create_issue",
  "link_issue",
  "keep",
  "ignore",
] as const satisfies readonly ClaimDisposeAction[]

const CLAIM_DISPOSE_DISPOSITIONS: Record<ClaimDisposeAction, ClaimDisposition> = {
  archive: "archived",
  create_issue: "issue_created",
  link_issue: "issue_linked",
  keep: "kept",
  ignore: "ignored",
}

function parseCommunicationChannel(value: unknown): CommunicationChannel | null | undefined {
  if (value === undefined) {
    return undefined
  }
  if (value === null) {
    return null
  }
  if (typeof value !== "string") {
    return undefined
  }
  return (COMMUNICATION_CHANNELS as readonly string[]).includes(value)
    ? (value as CommunicationChannel)
    : undefined
}

function requireCommunication(cid: string): Communication {
  const communication = mockCommunications.byId(cid)
  if (communication === undefined) {
    throw notFound()
  }
  return communication
}

/**
 * Mock 提取：按换行把沟通原文拆成待处置候选（claim_type=open_question）。
 * 仅用于演示 F23 条目列表与五档处置，不代表真实 Agent 的分类/承诺判断。
 */
function extractCommunicationClaims(communication: Communication, version: CommunicationVersion): void {
  const lines = Array.from(
    new Set(
      version.content
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter((line) => line !== ""),
    ),
  ).slice(0, 50)
  for (const line of lines) {
    const exists = mockClaims
      .all()
      .some(
        (claim) =>
          claim.source_kind === "communication" &&
          claim.source_id === version.id &&
          (claim.content ?? "").trim() === line,
      )
    if (exists) {
      continue
    }
    const claim: Claim = {
      id: crypto.randomUUID(),
      property_id: communication.property_id,
      claim_type: "open_question",
      content: line,
      excerpt: line,
      content_modified: false,
      disposition: "pending",
      source_kind: "communication",
      source_id: version.id,
      resulting_item_id: null,
      resulting_issue_id: null,
      available_for_verification: false,
      created_at: nowIso(),
      current_round: true,
    }
    mockClaims.add(claim)
  }
}

function claimNature(claimType: Claim["claim_type"]): string {
  if (claimType === "commitment") {
    return "条件约定"
  }
  if (claimType === "condition") {
    return "客观属性"
  }
  return "用户观察"
}

/** 条目来源断言：看房观察（carrier=观察 id）/ 沟通（carrier=版本 id） */
function buildClaimAssertion(claim: Claim, itemId: string, content: string): Assertion {
  const sourceType: Assertion["source_type"] =
    claim.source_kind === "viewing_observation" ? "viewing_observation" : "communication"
  return {
    id: crypto.randomUUID(),
    item_id: itemId,
    source_type: sourceType,
    carrier_id: claim.source_id ?? null,
    role: "baseline",
    excerpt: claim.excerpt ?? content,
    locator: null,
    source_status: "available",
    is_baseline: true,
  }
}

interface ArchiveValueFields {
  value_text: string | null
  value_number: number | null
  value_bool: boolean | null
  value_unit: string | null
}

function archiveValueFields(value: ArchiveValueInput): ArchiveValueFields {
  const filled = [value.value_text, value.value_number, value.value_bool].filter(
    (entry) => entry !== null && entry !== undefined,
  )
  if (filled.length !== 1) {
    throw mockError(422, "VALIDATION_FAILED", "入档值必须且只能填写一种类型", [
      { field: "value", issue: "invalid" },
    ])
  }
  return {
    value_text: value.value_text ?? null,
    value_number: value.value_number ?? null,
    value_bool: value.value_bool ?? null,
    value_unit: value.value_unit ?? null,
  }
}

function valueDisplay(value: ArchiveValueFields): string {
  if (value.value_text !== null) {
    return value.value_text
  }
  if (value.value_number !== null) {
    return `${value.value_number}${value.value_unit ? ` ${value.value_unit}` : ""}`
  }
  return value.value_bool === true ? "是" : "否"
}

function sameArchiveValue(left: ArchiveValueFields, right: ArchiveValueFields): boolean {
  return (
    left.value_text === right.value_text &&
    left.value_number === right.value_number &&
    left.value_bool === right.value_bool &&
    (left.value_unit ?? null) === (right.value_unit ?? null)
  )
}

/** 写入档案到已有信息项（Mock 行为：确认替换二段式 + 乐观版本） */
function archiveClaimToItem(
  claim: Claim,
  content: string,
  target: ItemDetail,
  fields: ArchiveValueFields,
  options: { expectedVersion?: number | null; confirmReplace: boolean },
): ItemDetail {
  if (options.expectedVersion !== null && options.expectedVersion !== undefined && options.expectedVersion !== target.version) {
    throw mockError(409, "VERSION_CONFLICT", "内容已被修改，请刷新后重试", {
      expected_version: options.expectedVersion,
      actual_version: target.version,
    })
  }
  const currentFields: ArchiveValueFields = {
    value_text: target.value_text ?? null,
    value_number: target.value_number ?? null,
    value_bool: target.value_bool ?? null,
    value_unit: target.value_unit ?? null,
  }
  if (
    target.confirm_status === "confirmed" &&
    !sameArchiveValue(currentFields, fields) &&
    !options.confirmReplace
  ) {
    throw mockError(409, "STATE_ILLEGAL", "目标信息项已确认且值不同，确认后才能替换", {
      reason: "confirm_replace_required",
      item_id: target.id,
      item_version: target.version,
      current_value: currentFields,
      proposed_value: fields,
    })
  }
  const assertion = buildClaimAssertion(claim, target.id, content)
  const now = nowIso()
  const updated = mockItems.update(target.id, {
    value_text: fields.value_text,
    value_number: fields.value_number,
    value_bool: fields.value_bool,
    value_unit: fields.value_unit,
    baseline_value_text: fields.value_text,
    baseline_value_number: fields.value_number,
    baseline_value_bool: fields.value_bool,
    baseline_value_unit: fields.value_unit,
    confirm_status: "confirmed",
    assertions: [...(target.assertions ?? []), assertion],
    assertion_count: (target.assertion_count ?? 0) + 1,
    version: target.version + 1,
    updated_at: now,
  })
  if (updated === undefined) {
    throw notFound()
  }
  appendItemHistory(
    target.id,
    "modified",
    {
      value_text: currentFields.value_text,
      value_number: currentFields.value_number,
      value_bool: currentFields.value_bool,
      value_unit: currentFields.value_unit,
    },
    {
      value_text: fields.value_text,
      value_number: fields.value_number,
      value_bool: fields.value_bool,
      value_unit: fields.value_unit,
    },
  )
  return updated
}

/** 写入档案为新信息项（Mock 行为） */
function archiveClaimToNewItem(
  claim: Claim,
  content: string,
  newItem: ArchiveNewItemInput,
  fields: ArchiveValueFields,
): ItemDetail {
  const property = requireProperty(claim.property_id)
  const itemId = crypto.randomUUID()
  const now = nowIso()
  const assertion = buildClaimAssertion(claim, itemId, content)
  const item: ItemDetail = {
    id: itemId,
    property_id: property.id,
    item_code: newItem.item_code ?? null,
    name: newItem.name,
    category: newItem.category,
    nature: newItem.nature,
    value_type: newItem.value_type,
    value_text: fields.value_text,
    value_number: fields.value_number,
    value_bool: fields.value_bool,
    value_unit: fields.value_unit,
    condition_label: newItem.condition_label ?? null,
    group_id: newItem.group_id ?? null,
    confirm_status: "confirmed",
    has_open_difference: false,
    source_status: "available",
    baseline_value_text: fields.value_text,
    baseline_value_number: fields.value_number,
    baseline_value_bool: fields.value_bool,
    baseline_value_unit: fields.value_unit,
    assertion_count: 1,
    version: 1,
    updated_at: now,
    assertions: [assertion],
    recheck_context: null,
  }
  mockItems.add(item)
  appendItemHistory(item.id, "created", emptyValueSnapshot(), itemValueSnapshot(item))
  return item
}

/** 新建问题：以条目内容为标题，并建立 extracted_claim 依据 */
function createIssueForClaim(claim: Claim, content: string): Issue {
  const title = content.length > 200 ? `${content.slice(0, 200)}…` : content
  const issue: Issue = {
    id: crypto.randomUUID(),
    property_id: claim.property_id,
    title: title === "" ? "沟通条目问题" : title,
    description: null,
    status: "tracking",
    created_at: nowIso(),
    links: [
      {
        target_type: "extracted_claim",
        target_id: claim.id,
        label: content.length > 80 ? `${content.slice(0, 80)}…` : content,
      },
    ],
    logs: [],
  }
  mockIssues.add(issue)
  return issue
}

/** 关联已有问题：问题须存在且属于同房源；补 extracted_claim 依据 */
function linkIssueForClaim(claim: Claim, issueId: string, content: string): Issue {
  const issue = mockIssues.byId(issueId)
  if (issue === undefined || issue.property_id !== claim.property_id) {
    throw notFound()
  }
  const links = issue.links ?? []
  const exists = links.some(
    (link) => link.target_type === "extracted_claim" && link.target_id === claim.id,
  )
  if (!exists) {
    mockIssues.update(issue.id, {
      links: [
        ...links,
        {
          target_type: "extracted_claim",
          target_id: claim.id,
          label: content.length > 80 ? `${content.slice(0, 80)}…` : content,
        },
      ],
    })
  }
  return mockIssues.byId(issue.id) ?? issue
}

/** 问题依据目标：存在时返回 label（可为 null），不存在返回 undefined */
function findIssueLinkTarget(
  targetType: IssueLinkTargetType,
  targetId: string,
): { label: string | null } | undefined {
  switch (targetType) {
    case "information_item": {
      const item = mockItems.byId(targetId)
      return item === undefined ? undefined : { label: item.name }
    }
    case "material": {
      const material = mockMaterials.byId(targetId)
      return material === undefined ? undefined : { label: material.original_filename }
    }
    case "viewing_record": {
      const viewing = mockViewings.byId(targetId)
      return viewing === undefined ? undefined : { label: `看房 ${viewing.viewed_at}` }
    }
    case "extracted_claim": {
      const claim = mockClaims.byId(targetId)
      return claim === undefined ? undefined : { label: claim.content ?? claim.excerpt ?? null }
    }
    case "verification_item": {
      const task = mockVerificationTasks
        .all()
        .find((candidate) => candidate.items.some((item) => item.id === targetId))
      if (task === undefined) {
        return undefined
      }
      const item = task.items.find((candidate) => candidate.id === targetId)
      return { label: item?.display_hint ?? item?.item_code ?? null }
    }
  }
}

/* ---------------------------------------------------------------------------
 * 比较方案（M10）
 *
 * 契约 POST /plans/{id}/comparisons、PATCH /comparisons/{cid}、
 * POST /comparisons/{cid}/properties、DELETE /comparisons/{cid}/properties/{property_id}、
 * POST /comparisons/{cid}/generate 均在 OpenAPI 声明。
 * Mock 维护可写的 comparisonPlans 集合；生成快照只按方案维度读取既有信息项，
 * 不新增契约外字段，也不产出评分/推荐结论。缺信息一律 no_info，不推断为不符合。
 * ------------------------------------------------------------------------- */

/** 兼容旧数据：从既有结果快照反推方案（初始化集合之外的后备读取） */
function deriveComparisonPlan(comparisonId: string): ComparisonPlan | undefined {
  const result = mockComparisonResults
    .all()
    .find((candidate) => candidate.comparison_id === comparisonId)
  if (result === undefined) {
    return undefined
  }
  const propertyIds = result.columns
    .map((column) => column.property_id)
    .filter((id): id is string => typeof id === "string" && id !== "")
  if (propertyIds.length < 2) {
    return undefined
  }
  const resolved = propertyIds
    .map((id) => mockProperties.byId(id))
    .filter((property): property is Property => property !== undefined)
  if (resolved.length !== propertyIds.length) {
    return undefined
  }
  const planId = resolved[0]?.plan_id
  if (planId === undefined || resolved.some((property) => property.plan_id !== planId)) {
    return undefined
  }
  const names = result.columns.map(
    (column) => column.property_name?.trim() || column.property_id || "未命名房源",
  )
  return {
    id: comparisonId,
    plan_id: planId,
    name: `${names.join(" vs ")}（预置比较）`,
    dimensions: result.rows.map((row) => row.dimension),
    property_ids: propertyIds,
  }
}

/** 新建方案的默认维度：沿用既有快照中 source=default 的维度，不新增业务维度 */
const DEFAULT_COMPARISON_DIMENSIONS: readonly ComparisonDimension[] = [
  {
    name: "租金",
    item_code: "rent_amount",
    note: null,
    source: "default",
    sort_order: 1,
  },
  {
    name: "押金",
    item_code: "deposit_amount",
    note: null,
    source: "default",
    sort_order: 2,
  },
]

function findComparisonPlan(comparisonId: string): ComparisonPlan | undefined {
  return mockComparisonPlans.byId(comparisonId) ?? deriveComparisonPlan(comparisonId)
}

function cloneDimensions(dimensions: readonly ComparisonDimension[]): ComparisonDimension[] {
  return dimensions.map((dimension) => ({ ...dimension }))
}

function asComparisonDimensions(raw: unknown): ComparisonDimension[] | null {
  if (!Array.isArray(raw)) {
    return null
  }
  const dimensions: ComparisonDimension[] = []
  for (const item of raw) {
    if (item === null || typeof item !== "object") {
      return null
    }
    const record = item as Record<string, unknown>
    const name = typeof record.name === "string" ? record.name.trim() : ""
    const source = record.source
    const sortOrder = record.sort_order
    if (
      name === "" ||
      (source !== "default" && source !== "custom") ||
      typeof sortOrder !== "number" ||
      !Number.isInteger(sortOrder) ||
      sortOrder < 1
    ) {
      return null
    }
    const itemCode = record.item_code
    const note = record.note
    dimensions.push({
      name,
      item_code:
        typeof itemCode === "string" && itemCode.trim() !== "" ? itemCode.trim() : null,
      note: typeof note === "string" && note.trim() !== "" ? note.trim() : null,
      source,
      sort_order: sortOrder,
    })
  }
  return dimensions
}

/** 信息项显示值；与前端展示口径一致，但只读取契约字段 */
function comparisonValueDisplay(item: ItemDetail): string {
  const unit = item.value_unit !== null && item.value_unit !== undefined && item.value_unit !== ""
    ? ` ${item.value_unit}`
    : ""
  if (item.value_number !== null && item.value_number !== undefined) {
    return `${item.value_number}${unit}`
  }
  if (item.value_text !== null && item.value_text !== undefined && item.value_text !== "") {
    return item.value_text
  }
  if (item.value_bool !== null && item.value_bool !== undefined) {
    return item.value_bool ? "是" : "否"
  }
  return "—"
}

function comparisonCellFor(propertyId: string, dimension: ComparisonDimension): ResultCell {
  const items = mockItems.all().filter((item) => item.property_id === propertyId)
  const item =
    dimension.item_code !== null && dimension.item_code !== undefined
      ? items.find((candidate) => candidate.item_code === dimension.item_code)
      : items.find((candidate) => candidate.name === dimension.name)

  if (item === undefined) {
    return {
      property_id: propertyId,
      info_status: "no_info",
      match_status: null,
      value: null,
      value_display: "—",
      source_item_id: null,
      source_status: "available",
      evidence_count: 0,
    }
  }

  if (item.has_open_difference) {
    return {
      property_id: propertyId,
      info_status: "difference",
      match_status: null,
      value: null,
      value_display: "存在待处理差异",
      source_item_id: item.id,
      source_status: item.source_status,
      evidence_count: item.assertion_count,
    }
  }

  if (item.confirm_status === "excluded") {
    return {
      property_id: propertyId,
      info_status: "no_info",
      match_status: null,
      value: null,
      value_display: "已排除，不参与比较",
      source_item_id: item.id,
      source_status: item.source_status,
      evidence_count: item.assertion_count,
    }
  }

  if (item.confirm_status === "pending" || item.confirm_status === "recheck") {
    return {
      property_id: propertyId,
      info_status: "pending",
      match_status: null,
      value: null,
      value_display: item.confirm_status === "recheck" ? "待复核" : "待确认",
      source_item_id: item.id,
      source_status: item.source_status,
      evidence_count: item.assertion_count,
    }
  }

  const display = comparisonValueDisplay(item)
  return {
    property_id: propertyId,
    info_status: "confirmed",
    match_status: null,
    value: item.value_number ?? item.value_text ?? item.value_bool ?? null,
    value_display:
      item.source_status === "available" ? display : `${display}（来源不可查证）`,
    source_item_id: item.id,
    source_status: item.source_status,
    evidence_count: item.assertion_count,
  }
}

/** 同步生成结果快照：只读取当前方案的房源与维度，不写回方案/信息项 */
function buildComparisonResult(plan: ComparisonPlan): Result {
  const columns = plan.property_ids.map((propertyId) => ({
    property_id: propertyId,
    property_name: mockProperties.byId(propertyId)?.name ?? "未命名房源",
  }))
  const rows = [...plan.dimensions]
    .sort((left, right) => left.sort_order - right.sort_order)
    .map((dimension) => ({
      dimension: { ...dimension },
      cells: plan.property_ids.map((propertyId) =>
        comparisonCellFor(propertyId, dimension),
      ),
    }))
  const openIssueCount = mockIssues
    .all()
    .filter(
      (issue) =>
        issue.status === "tracking" &&
        plan.property_ids.some((propertyId) => {
          const property = mockProperties.byId(propertyId)
          return property !== undefined && issue.property_id === property.id
        }),
    ).length
  return {
    id: crypto.randomUUID(),
    comparison_id: plan.id,
    created_at: nowIso(),
    stale: false,
    stale_reason: [],
    columns,
    rows,
    open_issue_count: openIssueCount,
  }
}

function requireComparisonPlan(comparisonId: string): ComparisonPlan {
  const plan = findComparisonPlan(comparisonId)
  if (plan === undefined) {
    throw notFound()
  }
  return plan
}

/* ---------------------------------------------------------------------------
 * 看房轮次（B-05-2）
 *
 * 当前轮 = 该房源最新一次看房；时间相同或无法解析时，以数组中更晚创建的一条为准
 * （与 F20 前端 sortViewings 的判定口径一致）。历史轮只读：可查看观察、图片与
 * Claims，不能修改记录、整理观察或执行 archive/create_issue/keep。
 * ------------------------------------------------------------------------- */

function currentViewingForProperty(propertyId: string): Viewing | undefined {
  let current: Viewing | undefined
  let currentTime = Number.NEGATIVE_INFINITY
  for (const viewing of mockViewings.all()) {
    if (viewing.property_id !== propertyId) {
      continue
    }
    const time = Date.parse(viewing.viewed_at)
    if (current === undefined || (Number.isFinite(time) && time >= currentTime)) {
      current = viewing
      currentTime = Number.isFinite(time) ? time : currentTime
    }
  }
  return current
}

function isHistoricalViewing(viewing: Viewing): boolean {
  return currentViewingForProperty(viewing.property_id)?.id !== viewing.id
}

function viewingForObservation(observationId: string): Viewing | undefined {
  return mockViewings
    .all()
    .find((viewing) =>
      (viewing.observations ?? []).some((observation) => observation.id === observationId),
    )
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
      const devAdmin = getDevAdminIdentity()
      if (
        devAdmin !== null &&
        email.toLowerCase() === devAdmin.email &&
        password === devAdmin.password
      ) {
        setSession(devAdmin.user, crypto.randomUUID())
        return devAdmin.user
      }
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
      // 契约 yaml:734-754 当前只声明 name/content/kind/importance/status；
      // B2 已确认开放 dimension/unit/operator/value_number/value_text，OpenAPI 待同步，
      // Mock 先行支持这些字段（未传保持原值，显式 null 清空可空字段）。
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

      // B2：结构化条件字段。OpenAPI PATCH 尚未声明，按已确认规则在 Mock 中先行支持。
      if (record?.dimension !== undefined) {
        const rawDimension = record.dimension
        if (typeof rawDimension !== "string") {
          issues.push({ field: "dimension", issue: "type" })
        } else if (rawDimension.length < 1) {
          issues.push({ field: "dimension", issue: "min_length" })
        } else if (rawDimension.length > 32) {
          issues.push({ field: "dimension", issue: "max_length" })
        } else {
          patch.dimension = rawDimension
        }
      }

      if (record?.unit !== undefined) {
        patch.unit = optionalNullableText(record.unit, "unit", issues)
      }
      if (record?.operator !== undefined) {
        patch.operator = optionalNullableText(record.operator, "operator", issues)
      }
      if (record?.value_text !== undefined) {
        patch.value_text = optionalNullableText(record.value_text, "value_text", issues)
      }
      if (record?.value_number !== undefined) {
        const rawValueNumber = record.value_number
        if (rawValueNumber === null) {
          patch.value_number = null
        } else if (typeof rawValueNumber !== "number" || !Number.isFinite(rawValueNumber)) {
          issues.push({ field: "value_number", issue: "type" })
        } else {
          patch.value_number = rawValueNumber
        }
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
    method: "POST",
    pattern: "properties/:pid/items",
    handler: ({ params, body }) => {
      // F16：手动录入，结果必须为 pending；不创建 manual Assertion。
      const property = requireProperty(params.pid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const rawName = record?.name
      const rawCategory = record?.category
      const rawNature = record?.nature
      const rawValueType = record?.value_type
      if (typeof rawName !== "string") {
        issues.push({ field: "name", issue: rawName === undefined ? "required" : "type" })
      }
      if (typeof rawCategory !== "string") {
        issues.push({ field: "category", issue: rawCategory === undefined ? "required" : "type" })
      }
      if (typeof rawNature !== "string" || rawNature.length < 1) {
        issues.push({
          field: "nature",
          issue: rawNature === undefined ? "required" : rawNature === "" ? "min_length" : "type",
        })
      }
      const valueType: Item["value_type"] | null =
        rawValueType === "text" ||
        rawValueType === "number" ||
        rawValueType === "boolean" ||
        rawValueType === "enum"
          ? rawValueType
          : null
      if (valueType === null) {
        issues.push({
          field: "value_type",
          issue: rawValueType === undefined ? "required" : "invalid",
        })
      }
      const valueInput = readItemValueInput(record, issues)
      const itemCode = optionalNullableText(record?.item_code, "item_code", issues)
      const conditionLabel = optionalNullableText(record?.condition_label, "condition_label", issues)
      // B-03 V1.1：value_bool 契约补齐前，暂停手动创建新的 Boolean 信息项；
      // 不允许用空值创建流程绕过限制，也不允许文本/数值伪装 Boolean。
      if (valueType === "boolean") {
        throw mockError(
          422,
          "VALIDATION_FAILED",
          "Boolean 手动录入暂停：等待 value_bool 接口支持",
          [{ field: "value_type", issue: "boolean_paused" }],
        )
      }
      if (
        issues.length > 0 ||
        typeof rawName !== "string" ||
        typeof rawCategory !== "string" ||
        typeof rawNature !== "string" ||
        valueType === null
      ) {
        throw mockError(422, "VALIDATION_FAILED", "信息项校验失败", issues)
      }

      const item: ItemDetail = {
        id: crypto.randomUUID(),
        property_id: property.id,
        item_code: itemCode,
        name: rawName,
        category: rawCategory,
        nature: rawNature,
        value_type: valueType,
        value_text: valueInput?.value_text ?? null,
        value_number: valueInput?.value_number ?? null,
        value_bool: null,
        value_unit: valueInput?.value_unit ?? null,
        condition_label: conditionLabel,
        group_id: null,
        confirm_status: "pending",
        has_open_difference: false,
        source_status: "available",
        assertion_count: 0,
        version: 1,
        updated_at: nowIso(),
        recheck_context: null,
      }
      mockItems.add(item)
      appendItemHistory(item.id, "created", emptyValueSnapshot(), itemValueSnapshot(item))
      return { status: 201, body: toItemListItem(item) }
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
    method: "GET",
    pattern: "items/:iid/history",
    handler: ({ params }) => {
      requireItem(params.iid)
      return { items: getMockItemHistory(params.iid) }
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
      if (item.confirm_status !== "pending") {
        throw mockError(409, "STATE_ILLEGAL", "当前状态不能确认")
      }
      // B-03：Boolean 的修改后确认需要 value_bool；confirm 契约未开放该字段，
      // 拒绝用文本/数值覆盖 Boolean 值。按原值确认（不传 value）不受影响。
      if (item.value_type === "boolean" && hasItemValueInput(valueInput)) {
        throw mockError(
          422,
          "VALIDATION_FAILED",
          "Boolean 信息项的修改需通过 value_bool 提交，当前契约未开放",
          [{ field: "value", issue: "unsupported_boolean_value" }],
        )
      }
      // A-04：来源全部失效的候选不能重新确认为有效档案；该规则同时保护页面与直接调用。
      const assertions = item.assertions ?? []
      if (
        item.source_status === "unavailable" ||
        (assertions.length > 0 && !hasAvailableItemAssertion(item))
      ) {
        throw mockError(
          409,
          "STATE_ILLEGAL",
          "该候选的来源已全部失效，候选值已按删除规则清除，不能确认",
        )
      }
      if (valueInput === undefined && !hasItemCandidateValue(item)) {
        throw mockError(422, "VALIDATION_FAILED", "候选值为空，不能直接确认", [
          { field: "value", issue: "required" },
        ])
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
      // A6/D-104：keep/adopt/split/uncertain 四出口。
      // split payload 依据 OpenAPI /items/{iid}/recheck 的 original/sibling；
      // 不创建 Assertion、不套用 F14 差异 split 语义。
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
      } else if (outcome === "split") {
        const split = readRecheckSplitPayload(record?.payload, issues)
        if (issues.length > 0 || split === null) {
          throw mockError(422, "VALIDATION_FAILED", "拆分参数校验失败", issues)
        }

        const groupId = item.group_id ?? crypto.randomUUID()
        const originalValues = resolveRecheckValues(split.original, {
          value_text: item.value_text ?? null,
          value_number: item.value_number ?? null,
          value_bool: item.value_bool ?? null,
          value_unit: item.value_unit ?? null,
        })
        const after = item.recheck_context?.after
        const siblingValues = resolveRecheckValues(split.sibling, {
          value_text: after?.value_text ?? item.value_text ?? null,
          value_number: after?.value_number ?? item.value_number ?? null,
          value_bool: after?.value_bool ?? item.value_bool ?? null,
          value_unit: after?.value_unit ?? item.value_unit ?? null,
        })

        updated = mockItems.update(item.id, {
          ...originalValues,
          condition_label: split.original.condition_label,
          group_id: groupId,
          confirm_status: "confirmed",
          baseline_value_text: originalValues.value_text,
          baseline_value_number: originalValues.value_number,
          baseline_value_bool: originalValues.value_bool,
          baseline_value_unit: originalValues.value_unit,
          version: item.version + 1,
          updated_at: nowIso(),
          recheck_context: null,
        })
        if (updated === undefined) {
          throw notFound()
        }

        const siblingName =
          typeof split.sibling.name === "string" && split.sibling.name.trim() !== ""
            ? split.sibling.name.trim()
            : item.name
        const sibling: ItemDetail = {
          id: crypto.randomUUID(),
          property_id: item.property_id,
          item_code: item.item_code ?? null,
          name: siblingName,
          category: item.category,
          nature: item.nature,
          value_type: item.value_type,
          ...siblingValues,
          condition_label: split.sibling.condition_label,
          group_id: groupId,
          confirm_status: "confirmed",
          has_open_difference: false,
          source_status: "available",
          baseline_value_text: siblingValues.value_text,
          baseline_value_number: siblingValues.value_number,
          baseline_value_bool: siblingValues.value_bool,
          baseline_value_unit: siblingValues.value_unit,
          assertion_count: 0,
          version: 1,
          updated_at: nowIso(),
          recheck_context: null,
        }
        mockItems.add(sibling)

        appendItemHistory(item.id, "condition_split", before, itemValueSnapshot(updated))
        appendItemHistory(item.id, "recheck_resolved", before, itemValueSnapshot(updated))
        appendItemHistory(
          sibling.id,
          "created",
          { excerpt: null, value_text: null, value_number: null, value_bool: null, value_unit: null },
          itemValueSnapshot(sibling),
        )
        return { items: [toItemListItem(updated), toItemListItem(sibling)] }
      } else {
        const patch = outcome === "adopt" ? readRecheckValueFields(record?.payload, issues, "payload") : undefined
        const after = item.recheck_context?.after
        const adoptedInput =
          outcome === "adopt" && !hasRecheckValueInput(patch) && after !== undefined
            ? {
                value_text: after.value_text ?? null,
                value_number: after.value_number ?? null,
                value_bool: after.value_bool ?? null,
                value_unit: after.value_unit ?? null,
              }
            : patch
        if (issues.length > 0) {
          throw mockError(422, "VALIDATION_FAILED", "重新核对参数校验失败", issues)
        }
        if (outcome === "adopt" && !hasRecheckValueInput(adoptedInput)) {
          throw mockError(422, "VALIDATION_FAILED", "采纳新值缺少可用的值", [
            { field: "payload", issue: "required" },
          ])
        }
        const valuePatch = outcome === "adopt" ? applyRecheckValueInput(adoptedInput ?? {}) : {}
        const nextText = valuePatch.value_text !== undefined ? valuePatch.value_text : item.value_text ?? null
        const nextNumber = valuePatch.value_number !== undefined ? valuePatch.value_number : item.value_number ?? null
        const nextBool = valuePatch.value_bool !== undefined ? valuePatch.value_bool : item.value_bool ?? null
        const nextUnit = valuePatch.value_unit !== undefined ? valuePatch.value_unit : item.value_unit ?? null
        updated = mockItems.update(item.id, {
          ...valuePatch,
          confirm_status: "confirmed",
          has_open_difference: false,
          baseline_value_text: nextText,
          baseline_value_number: nextNumber,
          baseline_value_bool: nextBool,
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

      if (updated === undefined) {
        throw notFound()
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
    method: "POST",
    pattern: "properties/:pid/materials",
    handler: ({ params, body }) => {
      // MAT-02：multipart file 或 JSON content_text。上传成功后自动 link 到 property（A1）。
      const property = requireProperty(params.pid)
      let filename = ""
      let mimeType = ""
      let byteSize = 0
      let contentText: string | null = null

      if (body instanceof FormData) {
        const file = body.get("file")
        if (!(file instanceof File)) {
          throw mockError(422, "VALIDATION_FAILED", "材料信息校验失败", [
            { field: "file", issue: "required" },
          ])
        }
        if (file.size <= 0) {
          throw mockError(422, "VALIDATION_FAILED", "材料信息校验失败", [
            { field: "file", issue: "empty" },
          ])
        }
        if (file.size > MAX_UPLOAD_BYTES) {
          throw mockError(413, "PAYLOAD_TOO_LARGE", "文件不能超过 20MB")
        }
        filename = file.name.trim() === "" ? "未命名文件" : file.name
        mimeType = file.type.trim() === "" ? "application/octet-stream" : file.type
        byteSize = file.size
      } else {
        const record = asRecord(body)
        if (record === null) {
          throw mockError(422, "VALIDATION_FAILED", "材料信息校验失败", [
            { field: "content_text", issue: "required" },
          ])
        }
        const rawContent = record.content_text
        if (typeof rawContent !== "string") {
          throw mockError(422, "VALIDATION_FAILED", "材料信息校验失败", [
            { field: "content_text", issue: rawContent === undefined ? "required" : "type" },
          ])
        }
        if (rawContent.length > MAX_PASTED_TEXT_LENGTH) {
          throw mockError(422, "VALIDATION_FAILED", "材料信息校验失败", [
            { field: "content_text", issue: "max_length" },
          ])
        }
        const rawFilename = record.original_filename
        if (rawFilename !== undefined && rawFilename !== null && typeof rawFilename !== "string") {
          throw mockError(422, "VALIDATION_FAILED", "材料信息校验失败", [
            { field: "original_filename", issue: "type" },
          ])
        }
        if (typeof rawFilename === "string" && rawFilename.trim().length > 200) {
          throw mockError(422, "VALIDATION_FAILED", "材料信息校验失败", [
            { field: "original_filename", issue: "max_length" },
          ])
        }
        contentText = rawContent
        // 契约：原文件名为可选展示名，未提供时后端回落到 paste.txt。
        filename =
          typeof rawFilename === "string" && rawFilename.trim() !== ""
            ? rawFilename.trim()
            : "paste.txt"
        mimeType = "text/plain"
        byteSize = new Blob([rawContent]).size
      }

      const materialId = crypto.randomUUID()
      const materialType = materialTypeForUpload(mimeType, contentText !== null)
      const isImage = materialType === "image"
      const job: Job | null = isImage
        ? null
        : {
            id: crypto.randomUUID(),
            task_type: "extract_material",
            status: "queued",
            attempt: 1,
            max_attempts: 3,
            target_type: "material",
            target_id: materialId,
            error_code: null,
            error_message: null,
            result_summary: null,
            replayed: false,
            queued_at: nowIso(),
            started_at: null,
            finished_at: null,
            authorized: false,
            authorization_generation: null,
          }
      if (job !== null) {
        mockJobs.add(job)
      }

      const material: Material = {
        id: materialId,
        plan_id: property.plan_id,
        origin: "upload",
        material_type: materialType,
        original_filename: filename,
        mime_type: mimeType,
        byte_size: byteSize,
        // 图片只保存（stored）；非图片上传在后端同步完成解析，Mock 以 parsed 模拟成功结果。
        parse_status: isImage ? "stored" : "parsed",
        parse_error: null,
        is_deleted: false,
        latest_job: job,
        created_at: nowIso(),
      }
      mockMaterials.add(material)
      if (contentText !== null) {
        setMockMaterialContent(material.id, contentText)
      }
      addMockMaterialLink({
        material_id: material.id,
        target_type: "property",
        target_id: property.id,
        label: property.name,
        created_at: nowIso(),
      })
      return { status: 202, body: { material, job } }
    },
  },
  {
    method: "GET",
    pattern: "materials/:mid",
    handler: ({ params }) => {
      return { ...requireMaterial(params.mid) }
    },
  },
  {
    method: "DELETE",
    pattern: "materials/:mid",
    handler: ({ params }) => {
      // OpenAPI：墓碑删除，204 幂等；删除后解除全部引用、断言置 deleted。
      if (!deleteMockMaterial(params.mid)) {
        throw notFound()
      }
      return { status: 204, body: null }
    },
  },
  {
    method: "POST",
    pattern: "materials/:mid/links",
    handler: ({ params, body }) => {
      const material = requireMaterial(params.mid)
      // B-02：墓碑材料不能重新成为有效来源；重新提供信息须上传新材料。
      if (material.is_deleted) {
        throw mockError(409, "STATE_ILLEGAL", "材料已删除，不能重新建立引用")
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const targetType = asMaterialLinkTargetType(record?.target_type)
      if (targetType === null) {
        issues.push({
          field: "target_type",
          issue: record?.target_type === undefined ? "required" : "invalid",
        })
      }
      const rawTargetId = record?.target_id
      if (typeof rawTargetId !== "string" || rawTargetId === "") {
        issues.push({
          field: "target_id",
          issue: rawTargetId === undefined ? "required" : "type",
        })
      }
      if (issues.length > 0 || targetType === null || typeof rawTargetId !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "材料引用参数校验失败", issues)
      }
      // 公开 link API 对 verification_task fail-closed（404）；该类型仅 M08 trusted link 内部建立。
      if (targetType === "verification_task") {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      const targetPlan = targetPlanId(targetType, rawTargetId)
      if (targetPlan === null || targetPlan !== material.plan_id) {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      // B-05-2：历史看房轮次只读，不能通过材料引用补充历史记录。
      const targetViewing =
        targetType === "viewing_record"
          ? mockViewings.byId(rawTargetId)
          : targetType === "viewing_observation"
            ? viewingForObservation(rawTargetId)
            : undefined
      if (targetViewing !== undefined && isHistoricalViewing(targetViewing)) {
        throw mockError(409, "STATE_ILLEGAL", "历史轮次只读，不能关联历史看房材料")
      }
      if (hasMockMaterialLink(material.id, targetType, rawTargetId)) {
        throw mockError(409, "STATE_ILLEGAL", "材料引用已存在")
      }
      addMockMaterialLink({
        material_id: material.id,
        target_type: targetType,
        target_id: rawTargetId,
        label: targetLabel(targetType, rawTargetId),
        created_at: nowIso(),
      })
      return { status: 201, body: null }
    },
  },
  {
    method: "DELETE",
    pattern: "materials/:mid/links/:target_type/:target_id",
    handler: ({ params }) => {
      const material = requireMaterial(params.mid)
      const targetType = asMaterialLinkTargetType(params.target_type)
      if (targetType === null) {
        throw mockError(422, "VALIDATION_FAILED", "材料引用参数校验失败", [
          { field: "target_type", issue: "invalid" },
        ])
      }
      // 公开 DELETE 同样拒绝解除 verification_task trusted link（fail-closed）。
      if (targetType === "verification_task") {
        throw notFound()
      }
      if (!removeMockMaterialLink(material.id, targetType, params.target_id)) {
        throw notFound()
      }
      return { status: 204, body: null }
    },
  },
  {
    method: "GET",
    pattern: "materials/:mid/content",
    handler: ({ params }) => {
      // F18：Mock 返回可真实预览/下载的示例文件（JPEG/PDF/DOCX），并用
      // x-mock-placeholder 标记“非 fixture 原始文件”；真实后端返回真实文件流。
      // 粘贴文本材料返回用户实际保存的正文；文件上传的文本在 Mock 中仍是占位文本。
      const material = mockMaterials.byId(params.mid)
      if (material === undefined || material.is_deleted) {
        throw notFound()
      }
      const mime = material.mime_type.toLowerCase()
      const storedContent = getMockMaterialContent(material.id)
      if (storedContent !== undefined) {
        return {
          blob: new Blob([storedContent], { type: material.mime_type }),
          filename: material.original_filename,
          contentType: material.mime_type,
        }
      }

      const placeholderHeaders = { "x-mock-placeholder": "1" }
      if (mime.startsWith("text/")) {
        const content = `Mock 原文：${material.original_filename}\n（当前为 Mock 占位内容，不包含真实文件数据。）`
        return {
          blob: new Blob([content], { type: material.mime_type }),
          filename: material.original_filename,
          contentType: material.mime_type,
          headers: placeholderHeaders,
        }
      }
      if (mime.startsWith("image/")) {
        return {
          blob: base64ToBlob(MOCK_IMAGE_JPEG_BASE64, "image/jpeg"),
          filename: material.original_filename,
          contentType: "image/jpeg",
          headers: placeholderHeaders,
        }
      }
      if (mime === "application/pdf") {
        return {
          blob: base64ToBlob(MOCK_PDF_BASE64, "application/pdf"),
          filename: material.original_filename,
          contentType: "application/pdf",
          headers: placeholderHeaders,
        }
      }
      if (mime === "application/vnd.openxmlformats-officedocument.wordprocessingml.document") {
        return {
          blob: base64ToBlob(
            MOCK_DOCX_BASE64,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          ),
          filename: material.original_filename,
          contentType:
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          headers: placeholderHeaders,
        }
      }
      const content = `[Mock] ${material.original_filename} 的二进制内容未内置。`
      return {
        blob: new Blob([content], { type: "text/plain;charset=utf-8" }),
        filename: material.original_filename,
        contentType: "text/plain;charset=utf-8",
        headers: placeholderHeaders,
      }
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
    method: "POST",
    pattern: "materials/:mid/extract",
    handler: ({ params, headers }) => {
      // F05：手动重新提取。Mock 立即成功并把最新任务挂回材料；
      // 不伪造 Agent 结论，result_summary 保持 null。真实后端以任务为准。
      const material = requireMaterial(params.mid)
      if (material.is_deleted) {
        throw mockError(409, "STATE_ILLEGAL", "已删除材料不能重新提取")
      }
      if (material.parse_status !== "parsed" && material.parse_status !== "extraction_failed") {
        throw mockError(409, "STATE_ILLEGAL", "材料尚未解析成功，或状态不允许重新提取")
      }
      const idempotencyKey =
        headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? ""
      const replayKey = `${material.id}:${idempotencyKey}`
      if (idempotencyKey !== "") {
        const existingId = mockExtractJobs.get(replayKey)
        if (existingId !== undefined) {
          return { status: 200, body: { job_id: existingId, replayed: true } }
        }
      }
      const timestamp = nowIso()
      const job: Job = {
        id: crypto.randomUUID(),
        task_type: "extract_material",
        status: "queued",
        attempt: 0,
        max_attempts: 3,
        target_type: "material",
        target_id: material.id,
        error_code: null,
        error_message: null,
        result_summary: null,
        replayed: false,
        queued_at: timestamp,
        started_at: null,
        finished_at: null,
        authorized: false,
        authorization_generation: null,
      }
      mockJobs.add(job)
      mockMaterials.update(material.id, {
        parse_status: material.mime_type.toLowerCase().startsWith("image/")
          ? material.parse_status
          : "parsed",
        parse_error: null,
        latest_job: job,
      })
      if (idempotencyKey !== "") {
        mockExtractJobs.set(replayKey, job.id)
      }
      return { status: 202, body: { job_id: job.id, replayed: false } }
    },
  },
  {
    method: "GET",
    pattern: "materials/:mid/claims",
    handler: ({ params }) => {
      // 契约只返回 Item[]：候选 = 断言来源指回该材料的信息项。
      const material = requireMaterial(params.mid)
      const items = mockItems
        .all()
        .filter((item) =>
          (item.assertions ?? []).some(
            (assertion) =>
              assertion.source_type === "material" && assertion.carrier_id === material.id,
          ),
        )
        .map((item) => toItemListItem(item))
      return { items }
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
    method: "POST",
    pattern: "properties/:pid/viewings",
    handler: ({ params, body }) => {
      const property = requireProperty(params.pid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const rawViewedAt = record?.viewed_at
      if (typeof rawViewedAt !== "string" || rawViewedAt === "") {
        issues.push({
          field: "viewed_at",
          issue: rawViewedAt === undefined ? "required" : "invalid",
        })
      } else if (!Number.isFinite(Date.parse(rawViewedAt))) {
        issues.push({ field: "viewed_at", issue: "invalid" })
      }
      const remark = optionalNullableText(record?.remark, "remark", issues)
      if (issues.length > 0 || typeof rawViewedAt !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "看房记录校验失败", issues)
      }
      const viewing: Viewing = {
        id: crypto.randomUUID(),
        property_id: property.id,
        viewed_at: rawViewedAt,
        remark,
        checklist: buildViewingChecklist(property.id),
        observations: [],
      }
      mockViewings.add(viewing)
      return { status: 201, body: viewing }
    },
  },
  {
    method: "GET",
    pattern: "viewings/:vid",
    handler: ({ params }) => {
      const viewing = mockViewings.byId(params.vid)
      if (viewing === undefined) {
        throw notFound()
      }
      return viewing
    },
  },
  {
    method: "PATCH",
    pattern: "viewings/:vid",
    handler: ({ params, body }) => {
      const viewing = mockViewings.byId(params.vid)
      if (viewing === undefined) {
        throw notFound()
      }
      // B-05-2：历史轮次只读，不能覆盖清单/备注。
      if (isHistoricalViewing(viewing)) {
        throw mockError(409, "STATE_ILLEGAL", "历史轮次只读，不能修改看房记录")
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const patch: Partial<Viewing> = {}
      if (record?.remark !== undefined) {
        patch.remark = optionalNullableText(record.remark, "remark", issues)
      }
      if (record?.checklist !== undefined) {
        const checklist = readChecklist(record.checklist, issues)
        if (checklist !== null) {
          patch.checklist = checklist
        }
      }
      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "看房记录校验失败", issues)
      }
      const updated = mockViewings.update(viewing.id, patch)
      if (updated === undefined) {
        throw notFound()
      }
      return updated
    },
  },
  {
    method: "POST",
    pattern: "viewings/:vid/observations",
    handler: ({ params, body }) => {
      const viewing = mockViewings.byId(params.vid)
      if (viewing === undefined) {
        throw notFound()
      }
      // B-05-2：历史轮次只读，不能追加观察。
      if (isHistoricalViewing(viewing)) {
        throw mockError(409, "STATE_ILLEGAL", "历史轮次只读，不能追加观察")
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const rawContent = record?.content
      if (typeof rawContent !== "string") {
        issues.push({
          field: "content",
          issue: rawContent === undefined ? "required" : "type",
        })
      } else if (rawContent.length > 2000) {
        issues.push({ field: "content", issue: "max_length" })
      }
      if (issues.length > 0 || typeof rawContent !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "看房观察校验失败", issues)
      }
      const observation: ViewingObservation = {
        id: crypto.randomUUID(),
        content: rawContent,
        created_at: nowIso(),
      }
      mockViewings.update(viewing.id, {
        observations: [...(viewing.observations ?? []), observation],
      })
      return { status: 201, body: null }
    },
  },
  {
    method: "POST",
    pattern: "viewings/:vid/organize",
    handler: ({ params, headers }) => {
      // P3.2-A：整理只创建未授权 Job；真正生成候选在用户确认授权后模拟执行。
      const viewing = mockViewings.byId(params.vid)
      if (viewing === undefined) {
        throw notFound()
      }
      if (isHistoricalViewing(viewing)) {
        throw mockError(409, "STATE_ILLEGAL", "历史轮次只读，不能整理观察")
      }
      const idempotencyKey = headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? ""
      if (idempotencyKey !== "") {
        const existing = mockOrganizeJobs.get(idempotencyKey)
        if (existing !== undefined) {
          return { status: 200, body: { job_id: existing, replayed: true } }
        }
      }

      const job: Job = {
        id: crypto.randomUUID(),
        task_type: "organize_observation",
        status: "queued",
        attempt: 0,
        max_attempts: 1,
        target_type: "viewing_record",
        target_id: viewing.id,
        error_code: null,
        error_message: null,
        result_summary: null,
        replayed: false,
        queued_at: nowIso(),
        started_at: null,
        finished_at: null,
        authorized: false,
        authorization_generation: null,
      }
      mockJobs.add(job)
      if (idempotencyKey !== "") {
        mockOrganizeJobs.set(idempotencyKey, job.id)
      }
      return { status: 202, body: { job_id: job.id, replayed: false } }
    },
  },
  {
    method: "GET",
    pattern: "viewings/:vid/claims",
    handler: ({ params }) => {
      const viewing = mockViewings.byId(params.vid)
      if (viewing === undefined) {
        throw notFound()
      }
      const observationIds = new Set((viewing.observations ?? []).map((observation) => observation.id))
      const claims = mockClaims
        .all()
        .filter(
          (claim) =>
            claim.source_kind === "viewing_observation" &&
            claim.source_id !== undefined &&
            observationIds.has(claim.source_id),
        )
      return { items: claims, total: claims.length, current_job_id: null }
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
    method: "POST",
    pattern: "properties/:pid/communications",
    handler: ({ params, body }) => {
      const property = requireProperty(params.pid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const rawOccurredAt = record?.occurred_at
      if (typeof rawOccurredAt !== "string" || rawOccurredAt === "") {
        issues.push({
          field: "occurred_at",
          issue: rawOccurredAt === undefined ? "required" : "invalid",
        })
      } else if (!Number.isFinite(Date.parse(rawOccurredAt))) {
        issues.push({ field: "occurred_at", issue: "invalid" })
      }
      const rawContent = record?.content
      if (typeof rawContent !== "string") {
        issues.push({
          field: "content",
          issue: rawContent === undefined ? "required" : "type",
        })
      } else if (rawContent.length > 20000) {
        issues.push({ field: "content", issue: "max_length" })
      }
      const counterparty = optionalNullableText(record?.counterparty, "counterparty", issues)
      const channel = parseCommunicationChannel(record?.channel)
      if (record?.channel !== undefined && channel === undefined) {
        issues.push({ field: "channel", issue: "invalid" })
      }

      const attachments: Material[] = []
      const rawAttachments = record?.attachment_material_ids
      if (rawAttachments !== undefined) {
        if (!Array.isArray(rawAttachments)) {
          issues.push({ field: "attachment_material_ids", issue: "type" })
        } else {
          for (const rawId of rawAttachments) {
            if (typeof rawId !== "string" || rawId === "") {
              issues.push({ field: "attachment_material_ids", issue: "invalid" })
              continue
            }
            const material = mockMaterials.byId(rawId)
            if (material === undefined || material.plan_id !== property.plan_id) {
              throw notFound()
            }
            if (!attachments.some((candidate) => candidate.id === material.id)) {
              attachments.push(material)
            }
          }
        }
      }

      if (issues.length > 0 || typeof rawOccurredAt !== "string" || typeof rawContent !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "沟通记录校验失败", issues)
      }

      const now = nowIso()
      const version: CommunicationVersion = {
        id: crypto.randomUUID(),
        version_no: 1,
        content: rawContent,
        created_at: now,
      }
      const communication: Communication = {
        id: crypto.randomUUID(),
        property_id: property.id,
        occurred_at: rawOccurredAt,
        counterparty: counterparty ?? null,
        channel: channel ?? null,
        current_version: version,
        versions: [version],
        attachments,
      }
      mockCommunications.add(communication)

      const label = communication.counterparty ?? communication.occurred_at
      for (const material of attachments) {
        if (!hasMockMaterialLink(material.id, "communication", communication.id)) {
          addMockMaterialLink({
            material_id: material.id,
            target_type: "communication",
            target_id: communication.id,
            label,
            created_at: now,
          })
        }
      }
      mockJobs.add({
        id: crypto.randomUUID(),
        task_type: "extract_commitments",
        status: "queued",
        attempt: 0,
        max_attempts: 3,
        target_type: "communication_version",
        target_id: version.id,
        error_code: null,
        error_message: null,
        result_summary: null,
        replayed: false,
        queued_at: now,
        started_at: null,
        finished_at: null,
        authorized: false,
        authorization_generation: null,
      })
      return { status: 201, body: communication }
    },
  },
  {
    method: "GET",
    pattern: "communications/:cid",
    handler: ({ params }) => {
      return { ...requireCommunication(params.cid) }
    },
  },
  {
    method: "POST",
    pattern: "communications/:cid/versions",
    handler: ({ params, body }) => {
      const communication = requireCommunication(params.cid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const rawContent = record?.content
      if (typeof rawContent !== "string") {
        issues.push({
          field: "content",
          issue: rawContent === undefined ? "required" : "type",
        })
      } else if (rawContent.length > 20000) {
        issues.push({ field: "content", issue: "max_length" })
      }
      if (issues.length > 0 || typeof rawContent !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "沟通版本校验失败", issues)
      }

      const storedVersions = communication.versions ?? []
      const versions = storedVersions.some(
        (version) => version.id === communication.current_version.id,
      )
        ? storedVersions
        : [...storedVersions, communication.current_version]
      const nextNo =
        Math.max(
          communication.current_version.version_no,
          ...versions.map((version) => version.version_no),
        ) + 1
      const newVersion: CommunicationVersion = {
        id: crypto.randomUUID(),
        version_no: nextNo,
        content: rawContent,
        created_at: nowIso(),
      }
      const updated = mockCommunications.update(communication.id, {
        versions: [...versions, newVersion],
        current_version: newVersion,
      })
      if (updated === undefined) {
        throw notFound()
      }
      mockJobs.add({
        id: crypto.randomUUID(),
        task_type: "extract_commitments",
        status: "queued",
        attempt: 0,
        max_attempts: 3,
        target_type: "communication_version",
        target_id: newVersion.id,
        error_code: null,
        error_message: null,
        result_summary: null,
        replayed: false,
        queued_at: newVersion.created_at,
        started_at: null,
        finished_at: null,
        authorized: false,
        authorization_generation: null,
      })
      return { status: 201, body: updated }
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
      // 最新契约：只有来源当前版本的 Claim 可处置；历史版本只读。
      claims = claims.map((claim) => ({
        ...claim,
        current_round: claim.source_id === communication.current_version.id,
      }))
      return { items: claims, total: claims.length, current_job_id: null }
    },
  },
  {
    method: "POST",
    pattern: "claims/:clid/dispose",
    handler: ({ params, body }) => {
      const claim = mockClaims.byId(params.clid)
      if (claim === undefined) {
        throw notFound()
      }
      const record = asRecord(body)
      const rawAction = record?.action
      const action =
        typeof rawAction === "string" &&
        (CLAIM_DISPOSE_ACTIONS as readonly string[]).includes(rawAction)
          ? (rawAction as ClaimDisposeAction)
          : null
      if (action === null) {
        throw mockError(422, "VALIDATION_FAILED", "条目处置参数校验失败", [
          {
            field: "action",
            issue: rawAction === undefined ? "required" : "invalid",
          },
        ])
      }

      const targetDisposition = CLAIM_DISPOSE_DISPOSITIONS[action]
      if (claim.disposition !== "pending") {
        if (claim.disposition === targetDisposition) {
          return claim
        }
        throw mockError(409, "STATE_ILLEGAL", "条目已处置，不能再次执行其他动作")
      }
      if (!claim.current_round) {
        throw mockError(409, "STATE_ILLEGAL", "历史轮次只读，不能处置该轮候选")
      }
      // B-05-2：看房条目只开放三种处置（archive/create_issue/keep），不套用沟通 Claims 的 link_issue/ignore。
      if (claim.source_kind === "viewing_observation" && claim.source_id !== undefined) {
        const sourceViewing = viewingForObservation(claim.source_id)
        if (sourceViewing !== undefined && isHistoricalViewing(sourceViewing)) {
          throw mockError(409, "STATE_ILLEGAL", "历史轮次只读，不能处置该轮候选")
        }
        if (action === "ignore") {
          throw mockError(422, "VALIDATION_FAILED", "看房条目只开放写入档案、转为问题、仅保留", [
            { field: "action", issue: "invalid" },
          ])
        }
      }
      if (action === "link_issue" && claim.source_kind === "viewing_observation") {
        throw mockError(422, "VALIDATION_FAILED", "看房条目不能关联已有问题", [
          { field: "action", issue: "invalid" },
        ])
      }

      const rawContent = record?.content
      if (rawContent !== undefined && rawContent !== null && typeof rawContent !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "条目处置参数校验失败", [
          { field: "content", issue: "type" },
        ])
      }
      const trimmedContent = typeof rawContent === "string" ? rawContent.trim() : ""
      const content =
        trimmedContent !== "" ? trimmedContent : claim.content ?? claim.excerpt ?? ""
      const originalContent = claim.content ?? ""
      const contentChanged = trimmedContent !== "" && trimmedContent !== originalContent

      let resultingItemId: string | null = null
      let resultingIssueId: string | null = null
      if (action === "archive") {
        const rawValue = record?.value
        if (rawValue === null || typeof rawValue !== "object" || Array.isArray(rawValue)) {
          throw mockError(422, "VALIDATION_FAILED", "入档参数校验失败", [
            { field: "value", issue: "required" },
          ])
        }
        const fields = archiveValueFields(rawValue as ArchiveValueInput)
        const targetItemId = record?.target_item_id
        const rawNewItem = record?.new_item
        const hasTarget = typeof targetItemId === "string" && targetItemId !== ""
        const hasNewItem = rawNewItem !== null && typeof rawNewItem === "object" && !Array.isArray(rawNewItem)
        if (hasTarget === hasNewItem) {
          throw mockError(422, "VALIDATION_FAILED", "入档必须且只能指定目标信息项或新信息项", [
            { field: "target_item_id", issue: "invalid" },
          ])
        }
        if (hasNewItem) {
          const data = rawNewItem as Record<string, unknown>
          const name = typeof data.name === "string" ? data.name.trim() : ""
          const category = typeof data.category === "string" ? data.category.trim() : ""
          const nature = typeof data.nature === "string" ? data.nature.trim() : ""
          const valueType = data.value_type
          if (
            name === "" ||
            category === "" ||
            nature === "" ||
            typeof valueType !== "string" ||
            !["text", "number", "boolean", "enum"].includes(valueType)
          ) {
            throw mockError(422, "VALIDATION_FAILED", "新信息项参数校验失败", [
              { field: "new_item", issue: "invalid" },
            ])
          }
          const item = archiveClaimToNewItem(
            claim,
            content,
            {
              item_code: typeof data.item_code === "string" ? data.item_code : null,
              name,
              category,
              nature,
              value_type: valueType as ArchiveNewItemInput["value_type"],
              unit: typeof data.unit === "string" ? data.unit : null,
              condition_label: typeof data.condition_label === "string" ? data.condition_label : null,
              group_id: typeof data.group_id === "string" ? data.group_id : null,
            },
            fields,
          )
          resultingItemId = item.id
        } else {
          const target = mockItems.byId(targetItemId as string)
          if (target === undefined || target.property_id !== claim.property_id) {
            throw notFound()
          }
          const expectedRaw = record?.expected_item_version
          const expected =
            typeof expectedRaw === "number" && Number.isInteger(expectedRaw) ? expectedRaw : null
          const confirmReplace = record?.confirm_replace === true
          if (confirmReplace && expected === null) {
            throw mockError(422, "VALIDATION_FAILED", "确认替换需要提供 expected_item_version", [
              { field: "expected_item_version", issue: "required" },
            ])
          }
          const item = archiveClaimToItem(claim, content, target, fields, {
            expectedVersion: expected,
            confirmReplace,
          })
          resultingItemId = item.id
        }
      } else if (action === "create_issue") {
        const issue = createIssueForClaim(claim, content)
        resultingIssueId = issue.id
      } else if (action === "link_issue") {
        const rawIssueId = record?.issue_id
        if (typeof rawIssueId !== "string" || rawIssueId === "") {
          throw mockError(422, "VALIDATION_FAILED", "关联问题参数校验失败", [
            { field: "issue_id", issue: rawIssueId === undefined ? "required" : "type" },
          ])
        }
        const issue = linkIssueForClaim(claim, rawIssueId, content)
        resultingIssueId = issue.id
      }

      const updated = mockClaims.update(claim.id, {
        disposition: targetDisposition,
        content: content === "" ? claim.content : content,
        content_modified: contentChanged ? true : claim.content_modified === true,
        resulting_item_id: resultingItemId,
        resulting_issue_id: resultingIssueId,
        available_for_verification:
          action === "archive" || (action === "keep" && claim.claim_type === "commitment"),
      })
      return updated ?? claim
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid/issues",
    handler: ({ params, query }) => {
      requireProperty(params.pid)
      const status = query.status
      validateEnumFilter(status, "status", ISSUE_STATUSES)
      let issues = mockIssues.all().filter((issue) => issue.property_id === params.pid)
      if (status !== undefined) {
        issues = issues.filter((issue) => issue.status === status)
      }
      return { items: issues }
    },
  },
  {
    method: "POST",
    pattern: "properties/:pid/issues",
    handler: ({ params, body }) => {
      const property = requireProperty(params.pid)
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const rawTitle = record?.title
      if (typeof rawTitle !== "string") {
        issues.push({ field: "title", issue: rawTitle === undefined ? "required" : "type" })
      } else if (rawTitle.length > 200) {
        issues.push({ field: "title", issue: "max_length" })
      }
      const description = optionalNullableText(record?.description, "description", issues)
      if (issues.length > 0 || typeof rawTitle !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "问题校验失败", issues)
      }
      const issue: Issue = {
        id: crypto.randomUUID(),
        property_id: property.id,
        title: rawTitle,
        description,
        status: "tracking",
        created_at: nowIso(),
        links: [],
        logs: [],
      }
      mockIssues.add(issue)
      return { status: 201, body: issue }
    },
  },
  {
    method: "GET",
    pattern: "issues/:iid",
    handler: ({ params }) => {
      const issue = mockIssues.byId(params.iid)
      if (issue === undefined) {
        throw notFound()
      }
      return issue
    },
  },
  {
    method: "PATCH",
    pattern: "issues/:iid",
    handler: ({ params, body }) => {
      const issue = mockIssues.byId(params.iid)
      if (issue === undefined) {
        throw notFound()
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const nextStatus = asIssueStatus(record?.status)
      if (nextStatus === null) {
        issues.push({
          field: "status",
          issue: record?.status === undefined ? "required" : "invalid",
        })
      }
      if (issues.length > 0 || nextStatus === null) {
        throw mockError(422, "VALIDATION_FAILED", "问题状态校验失败", issues)
      }
      if (issue.status === "resolved" && nextStatus === "closed_unresolved") {
        throw mockError(409, "STATE_ILLEGAL", "已解决的问题不能直接关闭为未解决")
      }
      if (issue.status === "closed_unresolved" && nextStatus !== "closed_unresolved") {
        throw mockError(409, "STATE_ILLEGAL", "已关闭的问题不能再变更状态")
      }
      const updated = mockIssues.update(issue.id, { status: nextStatus })
      if (updated === undefined) {
        throw notFound()
      }
      return updated
    },
  },
  {
    method: "POST",
    pattern: "issues/:iid/logs",
    handler: ({ params, body }) => {
      const issue = mockIssues.byId(params.iid)
      if (issue === undefined) {
        throw notFound()
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const rawContent = record?.content
      if (typeof rawContent !== "string") {
        issues.push({
          field: "content",
          issue: rawContent === undefined ? "required" : "type",
        })
      } else if (rawContent.length > 2000) {
        issues.push({ field: "content", issue: "max_length" })
      }
      if (issues.length > 0 || typeof rawContent !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "问题日志校验失败", issues)
      }
      mockIssues.update(issue.id, {
        logs: [
          ...(issue.logs ?? []),
          { id: nextMockIssueLogId(), content: rawContent, created_at: nowIso() },
        ],
      })
      return { status: 201, body: null }
    },
  },
  {
    method: "POST",
    pattern: "issues/:iid/links",
    handler: ({ params, body }) => {
      const issue = mockIssues.byId(params.iid)
      if (issue === undefined) {
        throw notFound()
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const targetType = asIssueLinkTargetType(record?.target_type)
      if (targetType === null) {
        issues.push({
          field: "target_type",
          issue: record?.target_type === undefined ? "required" : "invalid",
        })
      }
      const rawTargetId = record?.target_id
      if (typeof rawTargetId !== "string" || rawTargetId === "") {
        issues.push({
          field: "target_id",
          issue: rawTargetId === undefined ? "required" : "type",
        })
      }
      if (issues.length > 0 || targetType === null || typeof rawTargetId !== "string") {
        throw mockError(422, "VALIDATION_FAILED", "问题依据校验失败", issues)
      }
      const target = findIssueLinkTarget(targetType, rawTargetId)
      if (target === undefined) {
        throw notFound()
      }
      const existing = (issue.links ?? []).some(
        (link) => link.target_type === targetType && link.target_id === rawTargetId,
      )
      if (existing) {
        throw mockError(409, "STATE_ILLEGAL", "问题依据已关联")
      }
      const link: IssueLink = {
        target_type: targetType,
        target_id: rawTargetId,
        label: target.label,
      }
      mockIssues.update(issue.id, { links: [...(issue.links ?? []), link] })
      return { status: 201, body: null }
    },
  },
  {
    method: "GET",
    pattern: "properties/:pid/verifications",
    handler: ({ params }) => {
      requireProperty(params.pid)
      // 契约响应仅声明 id/material_id/status；不把 items 明细带入列表。
      const items = mockVerificationTasks
        .all()
        .filter((task) => task.property_id === params.pid)
        .map((task) => ({
          id: task.id,
          material_id: task.material_id,
          status: task.status,
          closed_reason: task.closed_reason ?? null,
          supersedes_task_id: task.supersedes_task_id ?? null,
        }))
      return { items }
    },
  },
  {
    method: "POST",
    pattern: "properties/:pid/verifications",
    handler: ({ params, body, headers }) => {
      // F07：发起核对。正式契约支持 JSON {material_id} 与 multipart {file} 两种分支。
      // Mock multipart 会创建一条 origin=contract 的材料记录（自动关联当前房源），
      // 再初始化固定十项；不解析文件内容，也不伪造法律结论。
      const property = requireProperty(params.pid)
      const idempotencyKey =
        headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? ""
      const replayKey = `${property.id}:${idempotencyKey}`
      if (idempotencyKey !== "") {
        const existing = mockVerificationCreates.get(replayKey)
        if (existing !== undefined) {
          return {
            status: 200,
            body: { ...existing, replayed: true },
          }
        }
      }

      let material: Material
      const multipart = body instanceof FormData
      if (multipart) {
        const file = body.get("file")
        if (!(file instanceof File)) {
          throw mockError(422, "VALIDATION_FAILED", "核对任务校验失败", [
            { field: "file", issue: "required" },
          ])
        }
        if (file.size <= 0) {
          throw mockError(422, "VALIDATION_FAILED", "核对任务校验失败", [
            { field: "file", issue: "empty" },
          ])
        }
        if (file.size > MAX_UPLOAD_BYTES) {
          throw mockError(413, "PAYLOAD_TOO_LARGE", "文件不能超过 20MB")
        }
        const filename = file.name.trim() === "" ? "合同文件" : file.name
        const mimeType = file.type.trim() === "" ? "application/octet-stream" : file.type
        material = {
          id: crypto.randomUUID(),
          plan_id: property.plan_id,
          origin: "contract",
          original_filename: filename,
          mime_type: mimeType,
          byte_size: file.size,
          // Mock 无法真实解析文件；任务已完成时材料标记为已解析，仅用于演示状态。
          parse_status: "parsed",
          parse_error: null,
          is_deleted: false,
          latest_job: null,
          created_at: nowIso(),
        }
        mockMaterials.add(material)
        addMockMaterialLink({
          material_id: material.id,
          target_type: "property",
          target_id: property.id,
          label: property.name,
          created_at: nowIso(),
        })
      } else {
        const record = asRecord(body)
        const materialId =
          typeof record?.material_id === "string" ? record.material_id : ""
        if (materialId === "") {
          throw mockError(422, "VALIDATION_FAILED", "核对任务校验失败", [
            {
              field: "material_id",
              issue: record?.material_id === undefined ? "required" : "type",
            },
          ])
        }
        const found = mockMaterials.byId(materialId)
        if (
          found === undefined ||
          found.plan_id !== property.plan_id ||
          found.is_deleted
        ) {
          throw mockError(404, "OVERREACH", "资源不存在")
        }
        material = found
      }

      const itemCodes: readonly VerificationItemCode[] = [
        "rent",
        "deposit",
        "payment_cycle",
        "other_fees",
        "lease_term",
        "handover",
        "repair",
        "usage_limit",
        "early_exit",
        "deposit_refund",
      ]
      const items: VerificationItem[] = itemCodes.map((itemCode) => ({
        id: crypto.randomUUID(),
        item_code: itemCode,
        found: false,
        excerpt: null,
        locator: null,
        archive_link_status: "unlinked",
        text_match: null,
        archive_value: null,
        archive_item_id: null,
        evidence: [],
        disposition: "pending",
        disposition_note: null,
        manual_excerpt: null,
        display_hint: "未检索到相关条款",
      }))
      const task: VerificationTask = {
        id: crypto.randomUUID(),
        property_id: property.id,
        material_id: material.id,
        status: "processing",
        closed_reason: null,
        supersedes_task_id: null,
        items,
        unlinked_claims: [],
      }
      mockVerificationTasks.add(task)
      const timestamp = nowIso()
      const job: Job = {
        id: crypto.randomUUID(),
        task_type: "extract_contract_items",
        status: "queued",
        attempt: 0,
        max_attempts: 3,
        target_type: "verification_task",
        target_id: task.id,
        error_code: null,
        error_message: null,
        result_summary: null,
        replayed: false,
        queued_at: timestamp,
        started_at: null,
        finished_at: null,
        authorized: false,
        authorization_generation: null,
      }
      mockJobs.add(job)
      if (multipart) {
        // 上传分支创建的材料挂上本次核对任务；JSON 分支不改动已有材料任务。
        mockMaterials.update(material.id, { latest_job: job })
      }
      if (idempotencyKey !== "") {
        mockVerificationCreates.set(replayKey, {
          verification_id: task.id,
          job_id: job.id,
        })
      }
      return {
        status: 202,
        body: { verification_id: task.id, job_id: job.id, replayed: false },
      }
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
    method: "POST",
    pattern: "verifications/:vid/recheck",
    handler: ({ params }) => {
      const task = mockVerificationTasks.byId(params.vid)
      if (task === undefined) {
        throw notFound()
      }
      if (task.status === "completed") {
        throw mockError(409, "STATE_ILLEGAL", "核验任务已完成")
      }
      if (task.status === "closed") {
        throw mockError(409, "STATE_ILLEGAL", "核验任务已关闭")
      }
      // 契约：仅当关联的合同检索 Job 为 failed/cancelled 时才允许用户重核。
      const contractJob = mockJobs
        .all()
        .find(
          (job) =>
            job.task_type === "extract_contract_items" &&
            job.target_type === "verification_task" &&
            job.target_id === task.id,
        )
      if (contractJob === undefined) {
        throw mockError(409, "STATE_ILLEGAL", "核验任务尚无可重核的终态任务")
      }
      if (contractJob.status !== "failed" && contractJob.status !== "cancelled") {
        throw mockError(409, "STATE_ILLEGAL", "核验任务尚未进入可重核终态")
      }
      const now = nowIso()
      const newTask: VerificationTask = {
        ...task,
        id: crypto.randomUUID(),
        status: "processing",
        closed_reason: null,
        supersedes_task_id: task.id,
        unlinked_claims: task.unlinked_claims ?? [],
        items: task.items.map((item) => ({
          ...item,
          id: crypto.randomUUID(),
          found: false,
          excerpt: null,
          locator: null,
          archive_link_status: "unlinked",
          archive_value: null,
          archive_item_id: null,
          evidence: [],
          text_match: null,
          disposition: "pending",
          disposition_note: null,
          manual_excerpt: null,
          display_hint: "未检索到相关条款",
        })),
      }
      mockVerificationTasks.update(task.id, {
        status: "closed",
        closed_reason: "user_recheck",
      })
      mockVerificationTasks.add(newTask)
      const jobId = crypto.randomUUID()
      mockJobs.add({
        id: jobId,
        task_type: "extract_contract_items",
        status: "queued",
        attempt: 1,
        max_attempts: 3,
        target_type: "verification_task",
        target_id: newTask.id,
        error_code: null,
        error_message: null,
        result_summary: null,
        replayed: false,
        queued_at: now,
        started_at: null,
        finished_at: null,
        authorized: false,
        authorization_generation: null,
      })
      return {
        status: 202,
        body: {
          verification_id: newTask.id,
          job_id: jobId,
          replayed: false,
        },
      }
    },
  },
  {
    method: "GET",
    pattern: "verification-items/:viid",
    handler: ({ params }) => {
      for (const task of mockVerificationTasks.all()) {
        const item = task.items.find((candidate) => candidate.id === params.viid)
        if (item !== undefined) {
          return item
        }
      }
      throw notFound()
    },
  },
  {
    method: "POST",
    pattern: "verification-items/:viid/archive-link",
    handler: ({ params, body }) => {
      const record = asRecord(body)
      const archiveItemId = record?.archive_item_id
      if (typeof archiveItemId !== "string" || archiveItemId === "") {
        throw mockError(422, "VALIDATION_FAILED", "档案关联校验失败", [
          { field: "archive_item_id", issue: "required" },
        ])
      }
      for (const task of mockVerificationTasks.all()) {
        const item = task.items.find((candidate) => candidate.id === params.viid)
        if (item === undefined) {
          continue
        }
        const archiveItem = mockItems.byId(archiveItemId)
        if (archiveItem === undefined || archiveItem.property_id !== task.property_id) {
          throw notFound()
        }
        const value =
          archiveItem.value_text ??
          (archiveItem.value_number !== null && archiveItem.value_number !== undefined
            ? `${archiveItem.value_number}${archiveItem.value_unit ? ` ${archiveItem.value_unit}` : ""}`
            : archiveItem.value_bool === true
              ? "是"
              : archiveItem.value_bool === false
                ? "否"
                : null)
        item.archive_link_status = "linked"
        item.archive_item_id = archiveItem.id
        item.archive_value = value
        item.text_match = item.text_match ?? "undetermined"
        return item
      }
      throw notFound()
    },
  },
  {
    method: "DELETE",
    pattern: "verification-items/:viid/archive-link",
    handler: ({ params }) => {
      for (const task of mockVerificationTasks.all()) {
        const item = task.items.find((candidate) => candidate.id === params.viid)
        if (item === undefined) {
          continue
        }
        item.archive_link_status = "unlinked"
        item.archive_item_id = null
        item.archive_value = null
        item.text_match = item.found ? null : item.text_match
        return item
      }
      throw notFound()
    },
  },
  {
    method: "POST",
    pattern: "verification-items/:viid/disposition",
    handler: ({ params, body }) => {
      const record = asRecord(body)
      const action = record?.action
      const actions = ["accept", "modify", "ignore", "manual"] as const
      if (
        typeof action !== "string" ||
        !actions.includes(action as (typeof actions)[number])
      ) {
        throw mockError(422, "VALIDATION_FAILED", "核对处置校验失败", [
          { field: "action", issue: action === undefined ? "required" : "invalid" },
        ])
      }
      const issues: ValidationIssue[] = []
      const excerpt = optionalNullableText(record?.excerpt, "excerpt", issues)
      const note = optionalNullableText(record?.note, "note", issues)
      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "核对处置校验失败", issues)
      }
      for (const task of mockVerificationTasks.all()) {
        const item = task.items.find((candidate) => candidate.id === params.viid)
        if (item === undefined) {
          continue
        }
        if (action === "manual" && (excerpt === null || excerpt.trim() === "")) {
          throw mockError(422, "VALIDATION_FAILED", "手填摘录不能为空", [
            { field: "excerpt", issue: "required" },
          ])
        }
        if (action === "accept") {
          item.disposition = "accepted"
        } else if (action === "ignore") {
          item.disposition = "ignored"
        } else if (action === "modify") {
          item.disposition = "modified"
          if (excerpt !== null) {
            item.excerpt = excerpt
          }
        } else {
          item.disposition = "modified"
          item.manual_excerpt = excerpt
        }
        item.disposition_note = note
        return item
      }
      throw notFound()
    },
  },
  {
    method: "GET",
    pattern: "plans/:planId/comparisons",
    handler: ({ params }) => {
      if (mockPlans.byId(params.planId) === undefined) {
        throw notFound()
      }
      const items = mockComparisonPlans
        .all()
        .filter((plan) => plan.plan_id === params.planId)
      return { items }
    },
  },
  {
    method: "POST",
    pattern: "plans/:planId/comparisons",
    handler: ({ params, body }) => {
      const plan = mockPlans.byId(params.planId)
      if (plan === undefined) {
        throw notFound()
      }
      const record = asRecord(body)
      const issues: ValidationIssue[] = []
      const name = typeof record?.name === "string" ? record.name.trim() : ""
      if (name === "") {
        issues.push({
          field: "name",
          issue: record?.name === undefined ? "required" : "type",
        })
      }
      const rawPropertyIds = record?.property_ids
      let propertyIds: string[] = []
      if (rawPropertyIds !== undefined) {
        if (
          !Array.isArray(rawPropertyIds) ||
          rawPropertyIds.some((id) => typeof id !== "string")
        ) {
          issues.push({ field: "property_ids", issue: "type" })
        } else {
          propertyIds = rawPropertyIds as string[]
        }
      }
      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "比较方案校验失败", issues)
      }
      for (const propertyId of propertyIds) {
        const property = mockProperties.byId(propertyId)
        if (property === undefined || property.plan_id !== plan.id) {
          throw mockError(422, "VALIDATION_FAILED", "参与房源不属于当前计划", [
            { field: "property_ids", issue: "invalid" },
          ])
        }
      }
      const comparison: ComparisonPlan = {
        id: crypto.randomUUID(),
        plan_id: plan.id,
        name,
        dimensions: cloneDimensions(DEFAULT_COMPARISON_DIMENSIONS),
        property_ids: propertyIds,
      }
      mockComparisonPlans.add(comparison)
      return { status: 201, body: comparison }
    },
  },
  {
    method: "GET",
    pattern: "comparisons/:cid",
    handler: ({ params }) => requireComparisonPlan(params.cid),
  },
  {
    method: "PATCH",
    pattern: "comparisons/:cid",
    handler: ({ params, body }) => {
      const comparison = requireComparisonPlan(params.cid)
      const record = asRecord(body)
      if (record === null || record.dimensions === undefined) {
        throw mockError(422, "VALIDATION_FAILED", "比较维度校验失败", [
          { field: "dimensions", issue: "required" },
        ])
      }
      const dimensions = asComparisonDimensions(record.dimensions)
      if (dimensions === null) {
        throw mockError(422, "VALIDATION_FAILED", "比较维度校验失败", [
          { field: "dimensions", issue: "invalid" },
        ])
      }
      const updated = mockComparisonPlans.update(comparison.id, { dimensions })
      if (updated === undefined) {
        throw notFound()
      }
      return updated
    },
  },
  {
    method: "POST",
    pattern: "comparisons/:cid/properties",
    handler: ({ params, body }) => {
      const comparison = requireComparisonPlan(params.cid)
      const record = asRecord(body)
      const propertyId =
        typeof record?.property_id === "string" ? record.property_id : ""
      if (propertyId === "") {
        throw mockError(422, "VALIDATION_FAILED", "参与房源校验失败", [
          {
            field: "property_id",
            issue: record?.property_id === undefined ? "required" : "type",
          },
        ])
      }
      const property = mockProperties.byId(propertyId)
      if (
        property === undefined ||
        property.plan_id !== comparison.plan_id
      ) {
        throw mockError(422, "VALIDATION_FAILED", "房源不存在或不属于当前计划", [
          { field: "property_id", issue: "invalid" },
        ])
      }
      if (comparison.property_ids.includes(propertyId)) {
        throw mockError(422, "VALIDATION_FAILED", "房源已在比较方案中", [
          { field: "property_id", issue: "duplicate" },
        ])
      }
      const updated = mockComparisonPlans.update(comparison.id, {
        property_ids: [...comparison.property_ids, propertyId],
      })
      if (updated === undefined) {
        throw notFound()
      }
      return updated
    },
  },
  {
    method: "DELETE",
    pattern: "comparisons/:cid/properties/:property_id",
    handler: ({ params }) => {
      const comparison = requireComparisonPlan(params.cid)
      if (!comparison.property_ids.includes(params.property_id)) {
        throw notFound()
      }
      mockComparisonPlans.update(comparison.id, {
        property_ids: comparison.property_ids.filter(
          (propertyId) => propertyId !== params.property_id,
        ),
      })
      return { status: 204, body: null }
    },
  },
  {
    method: "POST",
    pattern: "comparisons/:cid/generate",
    handler: ({ params, headers }) => {
      const comparison = requireComparisonPlan(params.cid)
      if (comparison.property_ids.length < 2) {
        throw mockError(422, "VALIDATION_FAILED", "参与房源不足两套", [
          { field: "property_ids", issue: "too_few" },
        ])
      }
      const idempotencyKey =
        headers["Idempotency-Key"] ?? headers["idempotency-key"] ?? ""
      const replayKey = `${comparison.id}:${idempotencyKey}`
      if (idempotencyKey !== "") {
        const existingId = mockComparisonGenerates.get(replayKey)
        const existing =
          existingId === undefined ? undefined : mockComparisonResults.byId(existingId)
        if (existing !== undefined) {
          return { status: 200, body: { ...existing, replayed: true } }
        }
      }
      const result = buildComparisonResult(comparison)
      mockComparisonResults.add(result)
      if (idempotencyKey !== "") {
        mockComparisonGenerates.set(replayKey, result.id)
      }
      return { status: 200, body: { ...result, replayed: false } }
    },
  },
  {
    method: "GET",
    pattern: "comparisons/:cid/results",
    handler: ({ params }) => {
      requireComparisonPlan(params.cid)
      const items = mockComparisonResults
        .all()
        .filter((result) => result.comparison_id === params.cid)
        .sort((left, right) => right.created_at.localeCompare(left.created_at))
        .map((result) => ({
          id: result.id,
          created_at: result.created_at,
          stale: result.stale,
        }))
      return { items }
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
    pattern: "ai/status",
    handler: () => mockAiStatusForUser(getSessionUser()),
  },
  {
    method: "POST",
    pattern: "ai/binding-codes",
    handler: () => {
      const user = getSessionUser()
      if (user === null || user.role !== "user") {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      const body: AiBindingCode = {
        code: "ABCD-EFGH-JKLM",
        expires_at: new Date(Date.now() + 300_000).toISOString(),
      }
      return body
    },
  },
  {
    method: "POST",
    pattern: "jobs/:jobId/authorize",
    handler: ({ params }) => {
      const user = getSessionUser()
      if (user === null || user.role !== "user") {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      const job = mockJobs.byId(params.jobId)
      if (job === undefined) {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      if (!MOCK_MODEL_TASK_TYPES.has(job.task_type)) {
        throw mockError(422, "VALIDATION_FAILED", "任务不支持智能识别授权")
      }
      if (job.status !== "queued") {
        throw mockError(409, "STATE_ILLEGAL", "任务已结束，不能重复授权")
      }
      const authorizedAt = nowIso()
      job.authorized = true
      job.authorization_generation = MOCK_AI_GENERATION
      finishMockModelJob(job)
      return {
        job_id: job.id,
        task_type: job.task_type,
        authorized: true,
        replayed: false,
        authorized_at: authorizedAt,
      }
    },
  },
  {
    method: "GET",
    pattern: "jobs",
    handler: ({ query }) => {
      // 契约要求 target_type + target_id 必填；没有“当前用户全部任务”的泛列表。
      const targetType = query.target_type
      const targetId = query.target_id
      const issues: ValidationIssue[] = []
      if (typeof targetType !== "string" || targetType === "") {
        issues.push({ field: "target_type", issue: "required" })
      }
      if (typeof targetId !== "string" || targetId === "") {
        issues.push({ field: "target_id", issue: "required" })
      }
      if (issues.length > 0) {
        throw mockError(422, "VALIDATION_FAILED", "任务查询参数校验失败", issues)
      }
      const items = mockJobs
        .all()
        .filter(
          (job) => job.target_type === targetType && job.target_id === targetId,
        )
        .sort((left, right) =>
          (right.queued_at ?? "").localeCompare(left.queued_at ?? ""),
        )
      return { items }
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
    pattern: "admin/jobs",
    handler: ({ query }) => {
      // 非 admin 一律 404（与 admin/overview 相同的防枚举语义）
      const user = getSessionUser()
      if (user === null || user.role !== "admin") {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      validateEnumFilter(query.status, "status", JOB_STATUSES)
      const { page, size } = parsePaging(query)
      const items =
        query.status === undefined
          ? mockJobs.all()
          : mockJobs.all().filter((job) => job.status === query.status)
      // 最新 AdminJobSummary 安全投影：不返回 result_summary / error_message。
      return paged(
        items.map((job) => ({
          id: job.id,
          task_type: job.task_type,
          status: job.status,
          target_type: job.target_type ?? "",
          target_id: job.target_id ?? "",
          attempt: job.attempt,
          max_attempts: job.max_attempts,
          error_code: job.error_code ?? null,
          error_summary: job.error_message ?? null,
          queued_at: job.queued_at ?? job.started_at ?? job.finished_at ?? nowIso(),
          started_at: job.started_at ?? null,
          finished_at: job.finished_at ?? null,
        })),
        page,
        size,
      )
    },
  },
  {
    method: "GET",
    pattern: "admin/overview",
    handler: () => {
      // 非 admin 一律 404（yaml:1932 + ERROR_CODE_V1 §3 admin 行；
      // 提示"不存在"以符合 OVERREACH 防枚举语义）
      const user = getSessionUser()
      if (user === null || user.role !== "admin") {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      const overview: AdminOverview = getMockAdminOverview()
      return overview
    },
  },
  {
    method: "POST",
    pattern: "admin/demo/reset",
    handler: ({ body }) => {
      const user = getSessionUser()
      if (user === null || user.role !== "admin") {
        throw mockError(404, "OVERREACH", "资源不存在")
      }
      const record = asRecord(body)
      const scope = record?.scope
      if (scope !== undefined && scope !== null && scope !== "demo_only") {
        throw mockError(422, "VALIDATION_FAILED", "重置范围校验失败", [
          { field: "scope", issue: "invalid" },
        ])
      }
      const result = resetMockDemoData()
      return { reset: true, plans: result.plans }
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
