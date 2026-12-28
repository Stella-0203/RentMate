/**
 * Production-build adapter for the request layer.
 *
 * Production builds always use the real /api/v1 API. This module replaces
 * "./mock-adapter" at build time so no development Mock routes, sessions or
 * fixtures are imported into the release bundle. It fails closed if the
 * development branch were ever reached; it never fabricates a successful
 * response.
 */

import type { User } from "../types/api"

export interface MockRequest {
  method: string
  path: string
  query?: Record<string, string>
  headers?: Record<string, string>
  body?: unknown
}

export interface MockRouteResult<T = unknown> {
  status: number
  body: T
}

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

/** No development demo account exists in production builds. */
export function getDevDemoAccount(): DevDemoAccount | null {
  return null
}

/** No development admin test account exists in production builds. */
export function getDevAdminAccount(): DevAdminAccount | null {
  return null
}

export function dispatchMockRequest<T = unknown>(_request: MockRequest): MockRouteResult<T> {
  throw new Error("Development API adapter is unavailable in production builds.")
}

export function getMockCsrfToken(): string | null {
  throw new Error("Development session adapter is unavailable in production builds.")
}

/** Real-only mode never creates a secondary development session. */
export function adoptMockSessionUser(_user: User): void {}

/** Real-only mode never creates a secondary development session. */
export function clearMockSession(): void {}
