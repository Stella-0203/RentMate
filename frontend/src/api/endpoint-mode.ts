/**
 * 请求级真实/Mock 选择（Sprint 3-1 混合模式）
 *
 * 职责：把 config.ts 的 VITE_REAL_API 清单翻译成"当前 method + path 是否走真实后端"的判定。
 *
 * 边界：
 *   - 只读静态配置，不发起请求、不读写会话与 Cookie；
 *   - 方法不区分大小写（统一转大写）；路径区分大小写；
 *   - 路径按段匹配且段数必须相等："/plans" 不会命中 "/plans/{plan_id}/requirements"，
 *     反之亦然——动态路径不会吞掉更深层路径；
 *   - 通配只支持整段（":name" / "{name}"），不支持段内通配、前缀通配或正则；
 *     配合段数一致，清单项只能命中同层路径，不会吞掉更深层或其他资源。
 */

import { realApiEndpoints, useMock } from "../config"
import type { RealApiEndpoint } from "../config"

/** 归一化为段数组：剥查询串、/api/v1 前缀、空段与尾斜杠 */
function splitPathSegments(rawPath: string): string[] {
  let path = rawPath.split("?")[0] ?? ""
  if (path === "/api/v1" || path === "/api/v1/") {
    path = ""
  } else if (path.startsWith("/api/v1/")) {
    path = path.slice("/api/v1".length)
  }
  return path.split("/").filter((segment) => segment !== "")
}

/** 整段通配：":id" 或 "{id}"（两种写法等价，只认整段） */
function isWildcardSegment(segment: string): boolean {
  return segment.startsWith(":") || (segment.startsWith("{") && segment.endsWith("}"))
}

/** 单条清单项匹配：方法一致 + 段数一致 + 每段字面量一致或为通配 */
function matchesEndpoint(endpoint: RealApiEndpoint, method: string, path: string): boolean {
  if (endpoint.method !== method) {
    return false
  }
  const patternSegments = splitPathSegments(endpoint.path)
  const pathSegments = splitPathSegments(path)
  if (patternSegments.length !== pathSegments.length) {
    return false
  }
  return patternSegments.every(
    (patternSegment, index) => isWildcardSegment(patternSegment) || patternSegment === pathSegments[index],
  )
}

/* ---------------------------------------------------------------------------
 * 认证四接口成组校验
 * ------------------------------------------------------------------------- */

/**
 * 认证四接口：login/register 建立会话，me 恢复会话，logout 撤销会话。
 * 四者构成完整状态机；只切换其中一部分会导致刷新恢复或登出撤销失真，
 * 因此必须成组配置（四个全真实或四个全 Mock）。
 */
const AUTH_ENDPOINT_GROUP = [
  ["POST", "/auth/login"],
  ["POST", "/auth/register"],
  ["GET", "/auth/me"],
  ["POST", "/auth/logout"],
] as const

/** 统计认证四接口被真实清单命中的数量（复用 matchesEndpoint，不另写路径匹配） */
function countRealAuthEndpoints(): number {
  return AUTH_ENDPOINT_GROUP.filter(([method, path]) =>
    realApiEndpoints.some((endpoint) => matchesEndpoint(endpoint, method, path)),
  ).length
}

// Mock 全局开启时才存在"部分真实认证"的风险；VITE_USE_MOCK=false 时全部请求本就真实，跳过校验
if (useMock) {
  const realAuthCount = countRealAuthEndpoints()
  if (realAuthCount !== 0 && realAuthCount !== AUTH_ENDPOINT_GROUP.length) {
    const endpoints = AUTH_ENDPOINT_GROUP.map(([method, path]) => `${method} ${path}`).join("、")
    throw new Error(
      `VITE_REAL_API 认证接口必须成组配置（当前命中 ${realAuthCount}/${AUTH_ENDPOINT_GROUP.length}）。` +
        `请同时配置或同时省略以下四个接口：${endpoints}。`,
    )
  }
  if (realAuthCount === 0 && realApiEndpoints.length > 0) {
    throw new Error(
      "VITE_REAL_API 配置了真实业务接口，但认证四接口仍走 Mock；真实后端会话尚未建立，" +
        "业务请求会全部 401。请同时配置 POST /auth/login、POST /auth/register、GET /auth/me、POST /auth/logout。",
    )
  }
}

/**
 * 当前请求是否走真实后端。
 *   - VITE_USE_MOCK=false：恒为 true（保持"全局真实"旧语义，清单不再起作用）；
 *   - Mock 全局开启：仅清单命中者为 true，其余保持 Mock。
 */
export function shouldUseRealApi(method: string, path: string): boolean {
  if (!useMock) {
    return true
  }
  const normalizedMethod = method.toUpperCase()
  return realApiEndpoints.some((endpoint) => matchesEndpoint(endpoint, normalizedMethod, path))
}

/**
 * 混合模式：Mock 全局开启且至少配置了一个真实接口。
 * 只有混合模式需要"真实认证 + Mock 业务"的会话桥接；纯 Mock / 全真实都不需要。
 */
export function isMixedApiMode(): boolean {
  return useMock && realApiEndpoints.length > 0
}
