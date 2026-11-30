/**
 * 会话失效事件（Day 1 全局错误基础）
 *
 * API Client 检测到受保护请求返回 401 AUTH_REQUIRED / AUTH_EXPIRED 时广播；
 * main.ts 统一清会话并跳转登录页。用 DOM 事件解耦，避免 client ↔ router 循环依赖。
 */
export const AUTH_EXPIRED_EVENT = "rentmate:auth-expired"

export function notifyAuthExpired(): void {
  if (typeof window === "undefined") {
    return
  }
  window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
}
