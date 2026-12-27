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
}

/** Development-only demo account hint; production adapter returns null. */
export function getDevDemoAccount(): DevDemoAccount | null {
  return { email: "stella@example.com", password: "demo-password" }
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
