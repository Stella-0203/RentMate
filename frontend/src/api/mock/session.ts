/**
 * Mock 会话模块（D1-S2-3B-2-1）
 *
 * 职责：维护当前 Mock 会话（用户 + CSRF Token），并提供 sessionStorage 持久化——
 * 刷新页面后恢复会话，关闭标签页后随存储失效。
 *
 * 边界：
 *   - 与 db.ts 业务内存态零耦合：会话读写不影响业务数据，业务写操作不影响会话；
 *   - 不保存密码（登录/注册的凭证仅在认证处理器内即时校验后丢弃，不进入本模块）；
 *   - 不保存业务数据与幂等键（幂等键为会话级内存，属写路由层职责）；
 *   - sessionStorage 访问全部走安全包装：环境缺失（非浏览器）或隐私模式抛异常时
 *     降级为"仅内存会话"，不产生未处理异常；
 *   - 对外返回的都是安全副本，内部对象引用不可被外部修改。
 *
 * Token 生成不在本模块职责内（由认证路由使用 crypto.randomUUID 生成后传入）。
 */

import type { User } from "../../types/api"

/** 当前 Mock 会话：用户快照 + CSRF Token（契约双提交中的 csrf_token 模拟） */
export interface MockSession {
  user: User
  csrfToken: string
}

const STORAGE_KEY = "rentmate.mock.session"

let memorySession: MockSession | null = null
/** 恢复只尝试一次：失败（损坏/缺失）后不再反复读取，避免重复解析 */
let restoreAttempted = false

/* ---------------------------------------------------------------------------
 * sessionStorage 安全包装
 * ------------------------------------------------------------------------- */

/** 获取可用的 sessionStorage；环境缺失或访问即抛异常（隐私模式等）时返回 null */
function safeStorage(): Storage | null {
  try {
    const storage = globalThis.sessionStorage
    if (!storage) {
      return null
    }
    // 触发一次真实读取，暴露延迟抛错的存储实现
    void storage.length
    return storage
  } catch {
    return null
  }
}

/** 持久化会话或清除存储键；写失败时静默降级（内存会话仍有效） */
function persist(session: MockSession | null): void {
  const storage = safeStorage()
  if (storage === null) {
    return
  }
  try {
    if (session === null) {
      storage.removeItem(STORAGE_KEY)
    } else {
      storage.setItem(STORAGE_KEY, JSON.stringify(session))
    }
  } catch {
    // 写入失败（配额/隐私模式）：仅持久化降级，不影响内存会话
  }
}

/** 运行时形状校验：结构不合法的会话数据视为无效并清理 */
function isValidSessionShape(value: unknown): value is MockSession {
  if (value === null || typeof value !== "object") {
    return false
  }
  const record = value as Record<string, unknown>
  if (typeof record.csrfToken !== "string" || record.csrfToken === "") {
    return false
  }
  const user = record.user
  if (user === null || typeof user !== "object") {
    return false
  }
  const u = user as Record<string, unknown>
  return (
    typeof u.id === "string" &&
    typeof u.email === "string" &&
    typeof u.display_name === "string" &&
    (u.role === "user" || u.role === "admin") &&
    typeof u.created_at === "string"
  )
}

/** 从 sessionStorage 恢复；损坏或形状不合法时清理无效数据并返回 null */
function restoreFromStorage(): MockSession | null {
  const storage = safeStorage()
  if (storage === null) {
    return null
  }
  try {
    const raw = storage.getItem(STORAGE_KEY)
    if (raw === null) {
      return null
    }
    const parsed = JSON.parse(raw) as unknown
    if (!isValidSessionShape(parsed)) {
      persist(null)
      return null
    }
    // JSON.parse 的结果为全新对象，入内存后对外只暴露副本
    return parsed
  } catch {
    // JSON 损坏：清理无效数据
    persist(null)
    return null
  }
}

/** 安全副本：User 为扁平原始字段，浅拷贝即完全隔离 */
function copyUser(user: User): User {
  return { ...user }
}

/* ---------------------------------------------------------------------------
 * 对外接口
 * ------------------------------------------------------------------------- */

/** 设置当前会话（认证路由登录/注册成功后调用）；同步写入 sessionStorage */
export function setSession(user: User, csrfToken: string): void {
  const session: MockSession = { user: copyUser(user), csrfToken }
  memorySession = session
  persist(session)
}

/** 获取当前会话安全副本；首次读取时尝试从 sessionStorage 恢复；无会话返回 null */
export function getSession(): MockSession | null {
  if (memorySession !== null) {
    return { user: copyUser(memorySession.user), csrfToken: memorySession.csrfToken }
  }
  if (!restoreAttempted) {
    restoreAttempted = true
    const restored = restoreFromStorage()
    if (restored !== null) {
      memorySession = restored
      return { user: copyUser(restored.user), csrfToken: restored.csrfToken }
    }
  }
  return null
}

/** 清除会话（登出时调用）；只清会话与存储键，不影响 db.ts 业务数据 */
export function clearSession(): void {
  memorySession = null
  restoreAttempted = true
  persist(null)
}

/** 当前会话用户的安全副本；无会话返回 null */
export function getSessionUser(): User | null {
  const session = getSession()
  return session === null ? null : copyUser(session.user)
}

/** 当前会话 CSRF Token；无会话返回 null */
export function getCsrfToken(): string | null {
  const session = getSession()
  return session === null ? null : session.csrfToken
}

/**
 * CSRF 双提交校验：仅当存在有效会话且传入 Token 与会话 Token 完全一致时为 true。
 * 缺失、空串、不匹配一律 false；不做大小写转换、trim 或模糊匹配。
 */
export function validateCsrf(token: string | null | undefined): boolean {
  const session = getSession()
  if (session === null) {
    return false
  }
  if (token === null || token === undefined || token === "") {
    return false
  }
  return token === session.csrfToken
}
