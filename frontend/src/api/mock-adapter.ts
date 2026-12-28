/**
 * Development/test adapter for the request layer.
 *
 * This is the only module that connects client.ts / auth-bridge.ts to the
 * development Mock implementation (mock/routes.ts + mock/session.ts). The
 * production build resolves "./mock-adapter" to mock-adapter.prod.ts instead
 * (see vite.config.ts), so Mock code and fixtures never enter the release
 * bundle, while development, mixed API mode and Vitest keep the existing
 * behavior unchanged.
 */

import { dispatchMockRequest as dispatchMockRoute } from "./mock/routes"
import type { MockRequest, MockRouteResult } from "./mock/routes"
import { clearSession, getCsrfToken as readMockCsrfToken, getSession, setSession } from "./mock/session"
import type { User } from "../types/api"

export type { MockRequest, MockRouteResult }

export interface DevDemoAccount {
  email: string
  password: string
  hint: string
  fillLabel: string
}

export interface DevAdminAccount {
  email: string
  password: string
  buttonText: string
  hintText: string
}

/** Development-only demo account hint; production adapter returns null. */
export function getDevDemoAccount(): DevDemoAccount | null {
  const email = "stella@example.com"
  return {
    email,
    password: "demo-password",
    hint: `开发演示登录规则：邮箱 ${email}，密码任意非空字符串。仅适用于 Mock 演示环境，不代表真实生产环境的认证方式。`,
    fillLabel: "填入演示账号",
  }
}

/** Admin test identity appears only in development Mock builds with explicit env vars. */
export function getDevAdminAccount(): DevAdminAccount | null {
  if (!import.meta.env.DEV) {
    return null
  }
  const rawEmail = import.meta.env.VITE_DEV_ADMIN_EMAIL
  const rawPassword = import.meta.env.VITE_DEV_ADMIN_PASSWORD
  const email = typeof rawEmail === "string" ? rawEmail.trim() : ""
  const password = typeof rawPassword === "string" ? rawPassword : ""
  if (email === "" || password === "") {
    return null
  }
  return {
    email,
    password,
    buttonText: "填入管理员测试账号（仅开发 Mock）",
    hintText:
      "管理员测试账号由开发环境变量 VITE_DEV_ADMIN_EMAIL / VITE_DEV_ADMIN_PASSWORD 提供；" +
      "仅用于开发环境验证后台页与演示数据重置，不会进入生产构建，也不会改变普通用户角色。",
  }
}

export function dispatchMockRequest<T = unknown>(request: MockRequest): MockRouteResult<T> {
  return dispatchMockRoute<T>(request)
}

export function getMockCsrfToken(): string | null {
  return readMockCsrfToken()
}

/** Mirror the real authenticated user into the Mock business session (mixed mode only). */
export function adoptMockSessionUser(user: User): void {
  const existing = getSession()
  if (existing !== null && existing.user.id === user.id) {
    return
  }
  setSession(user, crypto.randomUUID())
}

export function clearMockSession(): void {
  clearSession()
}
