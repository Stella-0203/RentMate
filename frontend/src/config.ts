function readApiBase(): string {
  const value = import.meta.env.VITE_API_BASE
  if (typeof value !== "string") {
    return ""
  }
  return value.trim().replace(/\/$/, "")
}

export const apiBase = readApiBase()

/**
 * Mock 模式开关（02 方案 §9：请求层统一开关，页面不感知）。
 *
 * 取值规则：
 *   - 未设置（或空串）：开发环境（import.meta.env.DEV）默认 true，生产默认 false，
 *     与"生产构建强制关闭 Mock"的持续集成约定一致；
 *   - 显式 "true" / "false"（忽略首尾空白与大小写）：优先于默认值；
 *   - 其他取值视为配置错误：模块加载时直接抛出异常，绝不静默转换
 *     （不能用 Boolean() —— 字符串 "false" 会被误判为 true）。
 */
function readUseMock(): boolean {
  const raw = import.meta.env.VITE_USE_MOCK
  if (raw === undefined || raw === "") {
    // 未设置：开发环境默认开启 Mock，生产环境默认关闭（两种环境显式判断）
    if (import.meta.env.DEV) {
      return true
    }
    if (import.meta.env.PROD) {
      return false
    }
    // Vite 中 DEV 与 PROD 互斥且必居其一，此行为穷尽性兜底，与生产口径一致
    return false
  }
  const normalized = raw.trim().toLowerCase()
  if (normalized === "true") {
    return true
  }
  if (normalized === "false") {
    return false
  }
  throw new Error(
    `VITE_USE_MOCK 配置非法：${JSON.stringify(raw)}。仅支持 "true" / "false"（忽略大小写与首尾空白），或留空（开发默认开启、生产默认关闭）。`,
  )
}

export const useMock = readUseMock()

/** 逐接口路由配置的一节：方法 + 业务路径（VITE_REAL_API 的单条） */
export interface RealApiEndpoint {
  /** 归一化为大写的方法（GET / POST / PATCH / PUT / DELETE） */
  method: string
  /** 业务路径，不含 /api/v1 前缀与查询串；允许 :param / {param} 整段通配 */
  path: string
}

const REAL_API_METHODS = ["GET", "POST", "PATCH", "PUT", "DELETE"] as const

/** 解析单条 "METHOD /path"；格式非法时抛错，绝不静默跳过（避免"以为真实、实际 Mock"） */
function parseRealApiEntry(rawEntry: string): RealApiEndpoint {
  const match = /^([A-Za-z]+)\s+(\S+)$/.exec(rawEntry.trim())
  if (match === null) {
    throw new Error(
      `VITE_REAL_API 配置非法：${JSON.stringify(rawEntry)}。每条格式应为 "METHOD /path"（如 "GET /auth/me"），多条以逗号分隔。`,
    )
  }
  const method = match[1].toUpperCase()
  if (!(REAL_API_METHODS as readonly string[]).includes(method)) {
    throw new Error(
      `VITE_REAL_API 配置非法：${JSON.stringify(rawEntry)}。不支持的方法 ${JSON.stringify(match[1])}，仅支持 ${REAL_API_METHODS.join(" / ")}。`,
    )
  }
  const path = match[2]
  if (path.includes("?")) {
    throw new Error(
      `VITE_REAL_API 配置非法：${JSON.stringify(rawEntry)}。路径不能携带查询串（查询参数不参与路由决策）。`,
    )
  }
  return { method, path }
}

/**
 * 逐接口真实路由清单（Sprint 3-1 混合模式）。
 *
 * 取值规则：
 *   - 未设置（或空串）：空清单，不改变 VITE_USE_MOCK 的全局语义；
 *   - 逗号分隔的 "METHOD /path"：命中者走真实后端，其余仍按全局开关走 Mock；
 *   - 任一节非法：模块加载时直接抛错，与 VITE_USE_MOCK 的严格解析保持一致。
 *
 * 语义：清单只把请求从 Mock "提升"为真实。VITE_USE_MOCK=false 时全部请求本来就是真实，
 * 清单不再起作用（保持旧配置含义不变）。路径匹配规则见 api/endpoint-mode.ts。
 */
function readRealApiEndpoints(): readonly RealApiEndpoint[] {
  const raw = import.meta.env.VITE_REAL_API
  if (raw === undefined || raw.trim() === "") {
    return []
  }
  return raw
    .split(",")
    .map((entry) => entry.trim())
    .filter((entry) => entry !== "")
    .map(parseRealApiEntry)
}

export const realApiEndpoints = readRealApiEndpoints()
