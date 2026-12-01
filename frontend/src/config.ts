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
