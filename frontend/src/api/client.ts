/**
 * 统一 API Client（D1-S2-3B-2-2；Sprint 3-1 逐接口混合模式）
 *
 * 职责：唯一的业务请求入口——屏蔽 Mock 与真实请求差异、统一错误类型与 CSRF 注入。
 *
 * 分流：
 *   - 每个请求先按 method + path 判定 viaReal（api/endpoint-mode.ts）：
 *     VITE_USE_MOCK=false 时恒为真实；否则仅 VITE_REAL_API 清单命中者真实，
 *     其余保持 Mock（默认空清单＝全部 Mock，与改造前一致）；
 *   - viaReal=true → 原生 fetch（apiBase + /api/v1，credentials: same-origin 适配同源代理）；
 *   - viaReal=false → dispatchMockRequest（routes.ts 路由表，纯数据分发）。
 *
 * CSRF（契约 §1.1 双提交）：
 *   - 需要注入的请求：除 GET 与免 CSRF 清单（POST /auth/register、POST /auth/login）
 *     之外的所有请求，包括 POST /auth/logout；
 *   - Token 来源跟随同一条请求的分流结果，两套 Token 互不混用：
 *     真实请求 → 非 HttpOnly 的 csrf_token Cookie（document.cookie 读取，
 *     契约明文：值取自非 HttpOnly 的 csrf_token Cookie）；
 *     Mock 请求 → mock/session.ts 的会话 Token（登录/注册/桥接时生成）；
 *   - 需要 CSRF 而拿不到 Token 时，在请求发出前抛 403 CSRF_INVALID，绝不静默绕过。
 *
 * 错误：
 *   - 非 2xx → ApiClientError（kind "http"，payload 为契约 ApiError）；
 *   - 响应体不是合法包络时使用安全兜底结构，原始状态码与响应文本保留在 rawBody；
 *   - 网络连接失败 → ApiClientError（kind "network"，status 0），不伪装成 HTTP 401/500；
 *   - 真实请求失败绝不自动回落 Mock 伪装成功。
 */

import { apiBase } from "../config"
import { isMixedApiMode, shouldUseRealApi } from "./endpoint-mode"
import { dispatchMockRequest } from "./mock/routes"
import { getCsrfToken } from "./mock/session"
import { notifyAuthExpired } from "./session-events"
import type { ApiError, ErrorCode } from "../types/api"

/* ---------------------------------------------------------------------------
 * 对外类型
 * ------------------------------------------------------------------------- */

export interface ApiRequestOptions {
  method?: string
  /** 业务路径，允许携带或不携带 /api/v1 前缀与查询串（本模块归一化，不重复拼接） */
  path: string
  query?: Record<string, string>
  /** 写请求体；FormData 按原样传递（不设置 multipart Content-Type，由浏览器生成 boundary） */
  body?: unknown
  headers?: Record<string, string>
}

export interface ApiResponse<T> {
  status: number
  /** 204 无正文时为 null；其余 2xx 为解析后的响应体 */
  body: T | null
}

export type ApiErrorKind = "http" | "network"

export class ApiClientError extends Error {
  readonly status: number
  readonly payload: ApiError
  readonly kind: ApiErrorKind
  /** 调试保留：无法解析为契约包络时的原始响应文本（网络错误时为 undefined） */
  readonly rawBody?: unknown

  constructor(status: number, payload: ApiError, kind: ApiErrorKind = "http", rawBody?: unknown) {
    super(payload.message)
    this.name = "ApiClientError"
    this.status = status
    this.payload = payload
    this.kind = kind
    this.rawBody = rawBody
  }
}

/* ---------------------------------------------------------------------------
 * 内部工具
 * ------------------------------------------------------------------------- */

let clientRequestIdCounter = 0

function clientRequestId(): string {
  clientRequestIdCounter += 1
  return `req_client_${String(clientRequestIdCounter).padStart(3, "0")}`
}

function clientError(status: number, code: ErrorCode, message: string, kind: ApiErrorKind = "http", rawBody?: unknown): ApiClientError {
  return new ApiClientError(status, { code, message, details: null, request_id: clientRequestId() }, kind, rawBody)
}

/** 不可信对象的安全兜底判定：code/message 为字符串即视为契约包络 */
function isApiErrorShape(value: unknown): value is ApiError {
  if (value === null || typeof value !== "object") {
    return false
  }
  const record = value as Record<string, unknown>
  return typeof record.code === "string" && typeof record.message === "string"
}

/** 归一化业务路径：剥查询串、/api/v1 前缀与尾斜杠；返回不含前缀的 "/plans" 形态 */
function normalizeClientPath(rawPath: string): string {
  let path = rawPath.split("?")[0] ?? ""
  if (path === "/api/v1" || path === "/api/v1/") {
    path = ""
  } else if (path.startsWith("/api/v1/")) {
    path = path.slice("/api/v1".length)
  }
  while (path.length > 1 && path.endsWith("/")) {
    path = path.slice(0, -1)
  }
  if (path === "/") {
    path = ""
  }
  if (path !== "" && !path.startsWith("/")) {
    path = "/" + path
  }
  return path
}

/** 拆分路径内嵌查询串并合并显式 query（显式 query 优先）；返回归一化路径与查询参数 */
function splitPathAndQuery(
  rawPath: string,
  query?: Record<string, string>,
): { cleanPath: string; searchParams: URLSearchParams } {
  const questionIndex = rawPath.indexOf("?")
  const pathPart = questionIndex >= 0 ? rawPath.slice(0, questionIndex) : rawPath
  const searchPart = questionIndex >= 0 ? rawPath.slice(questionIndex + 1) : ""
  const searchParams = new URLSearchParams(searchPart)
  for (const [key, value] of Object.entries(query ?? {})) {
    searchParams.set(key, value)
  }
  return { cleanPath: normalizeClientPath(pathPart), searchParams }
}

/** GET 与免 CSRF 清单之外都需要 CSRF（契约 §1.1；logout 在清单之外） */
function isCsrfExempt(method: string, cleanPath: string): boolean {
  return method === "POST" && (cleanPath === "/auth/register" || cleanPath === "/auth/login")
}

/** 真实模式：从非 HttpOnly 的 csrf_token Cookie 读取 Token（契约 §1.1 双提交） */
function readCsrfCookie(): string | null {
  try {
    if (typeof document === "undefined") {
      return null
    }
    for (const cookie of document.cookie.split(";")) {
      const trimmed = cookie.trim()
      const separator = trimmed.indexOf("=")
      if (separator <= 0) {
        continue
      }
      if (trimmed.slice(0, separator) === "csrf_token") {
        return decodeURIComponent(trimmed.slice(separator + 1))
      }
    }
    return null
  } catch {
    return null
  }
}

/** 解析需要 CSRF 的请求；拿不到 Token 时抛 403 CSRF_INVALID（请求发出前失败）。
 * Token 来源必须与本次请求的实际分流一致：真实请求只读 Cookie，Mock 请求只读 Mock 会话。 */
function resolveCsrfHeaders(
  method: string,
  cleanPath: string,
  headers: Record<string, string>,
  viaReal: boolean,
): Record<string, string> {
  if (method === "GET" || isCsrfExempt(method, cleanPath)) {
    return headers
  }
  const token = viaReal ? readCsrfCookie() : getCsrfToken()
  if (token === null || token === "") {
    throw clientError(403, "CSRF_INVALID", "请求校验失败，请刷新页面后重试")
  }
  return { ...headers, "X-CSRF-Token": token }
}

/* ---------------------------------------------------------------------------
 * Mock 分支
 * ------------------------------------------------------------------------- */

function requestViaMock<T>(method: string, cleanPath: string, searchParams: URLSearchParams, headers: Record<string, string>, body: unknown): ApiResponse<T> {
  const query: Record<string, string> = {}
  for (const [key, value] of searchParams.entries()) {
    query[key] = value
  }
  const result = dispatchMockRequest<T>({ method, path: cleanPath, query, headers, body })
  // 严格 2xx 判定（与真实分支 response.ok 一致）：204/无正文统一为 null，其余 2xx 原样返回
  if (result.status >= 200 && result.status < 300) {
    return { status: result.status, body: result.status === 204 || result.body === undefined ? null : result.body }
  }
  throw isApiErrorShape(result.body)
    ? new ApiClientError(result.status, result.body, "http")
    : clientError(result.status, "INTERNAL_ERROR", "Mock 响应缺少契约错误包络", "http", result.body)
}

/* ---------------------------------------------------------------------------
 * 真实分支
 * ------------------------------------------------------------------------- */

async function requestViaFetch<T>(method: string, cleanPath: string, searchParams: URLSearchParams, headers: Record<string, string>, body: unknown): Promise<ApiResponse<T>> {
  const search = searchParams.toString()
  const url = `${apiBase}/api/v1${cleanPath}${search !== "" ? `?${search}` : ""}`

  const requestHeaders: Record<string, string> = { ...headers }
  let requestBody: BodyInit | undefined
  if (body !== undefined && body !== null) {
    if (body instanceof FormData) {
      // multipart：不手动设置 Content-Type，让浏览器生成 boundary
      requestBody = body
    } else {
      requestBody = JSON.stringify(body)
      requestHeaders["Content-Type"] = "application/json"
    }
  }

  let response: Response
  try {
    response = await fetch(url, { method, headers: requestHeaders, body: requestBody, credentials: "same-origin" })
  } catch {
    // 网络连接失败：独立错误类别，不伪装成 HTTP 401/500
    throw clientError(0, "INTERNAL_ERROR", "网络连接失败，请稍后重试", "network")
  }

  if (response.status === 204) {
    return { status: 204, body: null }
  }

  let rawText = ""
  let readOk = true
  try {
    rawText = await response.text()
  } catch {
    readOk = false
  }

  // 2xx 空正文（含 201/202 等）统一返回 null；非 2xx 空正文仍按失败处理
  if (readOk && rawText.trim() === "") {
    if (response.ok) {
      return { status: response.status, body: null }
    }
    throw clientError(response.status, "INTERNAL_ERROR", "请求失败", "http", rawText)
  }

  if (!readOk) {
    throw clientError(
      response.status,
      "INTERNAL_ERROR",
      response.ok ? "响应读取失败" : "请求失败",
      "http",
      rawText,
    )
  }

  let parsed: unknown = null
  let parseOk = false
  try {
    parsed = JSON.parse(rawText)
    parseOk = true
  } catch {
    parseOk = false
  }

  if (response.ok) {
    if (!parseOk) {
      throw clientError(response.status, "INTERNAL_ERROR", "响应格式异常", "http", rawText)
    }
    return { status: response.status, body: parsed as T }
  }

  if (parseOk && isApiErrorShape(parsed)) {
    throw new ApiClientError(response.status, parsed, "http", rawText)
  }
  throw clientError(response.status, "INTERNAL_ERROR", "请求失败", "http", rawText)
}

/* ---------------------------------------------------------------------------
 * 二进制响应（材料原文等）
 * ------------------------------------------------------------------------- */

export interface ApiBlobOptions {
  path: string
  query?: Record<string, string>
  headers?: Record<string, string>
}

export interface ApiBlobResponse {
  status: number
  blob: Blob
  contentType: string | null
  filename: string | null
  /** 响应头（小写键）；Mock 用 x-mock-placeholder 标记演示文件 */
  headers: Record<string, string>
}

/** Mock 二进制处理器返回的包装体；不进入 apiRequest 的 JSON 调用 */
interface MockBlobPayload {
  blob: Blob
  filename?: string | null
  contentType?: string | null
  headers?: Record<string, string>
}

function isMockBlobPayload(value: unknown): value is MockBlobPayload {
  if (value === null || typeof value !== "object") {
    return false
  }
  return (value as { blob?: unknown }).blob instanceof Blob
}

/** 解析 Content-Disposition 中的文件名（UTF-8 优先，其次 quoted/plain） */
function parseContentDisposition(value: string | null): string | null {
  if (value === null || value === "") {
    return null
  }
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(value)
  if (utf8 !== null && utf8[1] !== undefined) {
    try {
      return decodeURIComponent(utf8[1])
    } catch {
      return utf8[1]
    }
  }
  const quoted = /filename="([^"]+)"/i.exec(value)
  if (quoted !== null && quoted[1] !== undefined) {
    return quoted[1]
  }
  const plain = /filename=([^;]+)/i.exec(value)
  return plain !== null && plain[1] !== undefined ? plain[1].trim() : null
}

/** 响应头统一转小写键；Mock 与真实分支共用 */
function normalizeHeaders(source: Record<string, string> | undefined): Record<string, string> {
  const result: Record<string, string> = {}
  for (const [key, value] of Object.entries(source ?? {})) {
    result[key.toLowerCase()] = value
  }
  return result
}

function readFetchHeaders(source: Headers): Record<string, string> {
  const result: Record<string, string> = {}
  source.forEach((value, key) => {
    result[key.toLowerCase()] = value
  })
  return result
}

function requestBlobViaMock(
  cleanPath: string,
  searchParams: URLSearchParams,
  headers: Record<string, string>,
): ApiBlobResponse {
  const query: Record<string, string> = {}
  for (const [key, value] of searchParams.entries()) {
    query[key] = value
  }
  const result = dispatchMockRequest<unknown>({ method: "GET", path: cleanPath, query, headers })
  if (result.status >= 200 && result.status < 300) {
    if (isMockBlobPayload(result.body)) {
      return {
        status: result.status,
        blob: result.body.blob,
        contentType: result.body.contentType ?? result.body.blob.type ?? null,
        filename: result.body.filename ?? null,
        headers: normalizeHeaders(result.body.headers),
      }
    }
    throw clientError(result.status, "INTERNAL_ERROR", "Mock 未返回二进制内容", "http", result.body)
  }
  throw isApiErrorShape(result.body)
    ? new ApiClientError(result.status, result.body, "http")
    : clientError(result.status, "INTERNAL_ERROR", "Mock 响应缺少契约错误包络", "http", result.body)
}

async function requestBlobViaFetch(
  cleanPath: string,
  searchParams: URLSearchParams,
  headers: Record<string, string>,
): Promise<ApiBlobResponse> {
  const search = searchParams.toString()
  const url = `${apiBase}/api/v1${cleanPath}${search !== "" ? `?${search}` : ""}`

  let response: Response
  try {
    response = await fetch(url, { method: "GET", headers, credentials: "same-origin" })
  } catch {
    throw clientError(0, "INTERNAL_ERROR", "网络连接失败，请稍后重试", "network")
  }

  if (response.status === 204) {
    return {
      status: 204,
      blob: new Blob([]),
      contentType: null,
      filename: null,
      headers: readFetchHeaders(response.headers),
    }
  }

  if (response.ok) {
    let blob: Blob
    try {
      blob = await response.blob()
    } catch {
      throw clientError(response.status, "INTERNAL_ERROR", "响应读取失败", "http")
    }
    return {
      status: response.status,
      blob,
      contentType: response.headers.get("Content-Type"),
      filename: parseContentDisposition(response.headers.get("Content-Disposition")),
      headers: readFetchHeaders(response.headers),
    }
  }

  let rawText = ""
  try {
    rawText = await response.text()
  } catch {
    rawText = ""
  }
  let parsed: unknown = null
  let parseOk = false
  if (rawText !== "") {
    try {
      parsed = JSON.parse(rawText)
      parseOk = true
    } catch {
      parseOk = false
    }
  }
  if (parseOk && isApiErrorShape(parsed)) {
    throw new ApiClientError(response.status, parsed, "http", rawText)
  }
  throw clientError(response.status, "INTERNAL_ERROR", "请求失败", "http", rawText)
}

/** 鉴权读取二进制响应；错误仍走统一 ApiClientError/401 会话失效机制 */
export async function apiBlob(options: ApiBlobOptions): Promise<ApiBlobResponse> {
  const { cleanPath, searchParams } = splitPathAndQuery(options.path, options.query)
  // 二进制读取同样按 method + 业务路径分流；否则真实材料列表会配到 Mock 原文。
  const viaReal = shouldUseRealApi("GET", cleanPath)
  const headers = resolveCsrfHeaders("GET", cleanPath, options.headers ?? {}, viaReal)
  try {
    if (viaReal) {
      return await requestBlobViaFetch(cleanPath, searchParams, headers)
    }
    return requestBlobViaMock(cleanPath, searchParams, headers)
  } catch (error) {
    notifyIfSessionExpired(error, cleanPath, viaReal)
    throw error
  }
}

/* ---------------------------------------------------------------------------
 * 统一入口
 * ------------------------------------------------------------------------- */

/** 认证流程自身的 401 不触发"会话失效跳转"：登录失败、初始化探测、登出清理各有既定处理 */
const SESSION_EXPIRY_EXEMPT_PATHS = new Set([
  "/auth/me",
  "/auth/login",
  "/auth/register",
  "/auth/logout",
])

/** 受保护请求 401 → 广播会话失效（路由跳转由 main.ts 统一执行，避免 client ↔ router 循环依赖）。
 * 混合模式下 Mock 层 401 只说明 Mock 会话缺失，不代表真实后端会话失效；广播会清空真实登录态
 * 并跳转登录页，因此该场景仅真实请求触发（纯 Mock 模式保持原有行为）。 */
function notifyIfSessionExpired(error: unknown, cleanPath: string, viaReal: boolean): void {
  if (!(error instanceof ApiClientError) || error.kind !== "http" || error.status !== 401) {
    return
  }
  if (error.payload.code !== "AUTH_REQUIRED" && error.payload.code !== "AUTH_EXPIRED") {
    return
  }
  if (SESSION_EXPIRY_EXEMPT_PATHS.has(cleanPath)) {
    return
  }
  if (!viaReal && isMixedApiMode()) {
    return
  }
  notifyAuthExpired()
}

export async function apiRequest<T = unknown>(options: ApiRequestOptions): Promise<ApiResponse<T>> {
  const method = (options.method ?? "GET").toUpperCase()
  const { cleanPath, searchParams } = splitPathAndQuery(options.path, options.query)
  // 分流只由 method + 业务路径决定；传输方式与 CSRF Token 来源必须使用同一次判定结果
  const viaReal = shouldUseRealApi(method, cleanPath)
  const headers = resolveCsrfHeaders(method, cleanPath, options.headers ?? {}, viaReal)
  try {
    if (viaReal) {
      return await requestViaFetch<T>(method, cleanPath, searchParams, headers, options.body)
    }
    return await requestViaMock<T>(method, cleanPath, searchParams, headers, options.body)
  } catch (error) {
    notifyIfSessionExpired(error, cleanPath, viaReal)
    throw error
  }
}
