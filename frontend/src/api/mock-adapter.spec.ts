import { describe, expect, it } from "vitest"
import { adoptMockSessionUser, clearMockSession, dispatchMockRequest, getMockCsrfToken } from "./mock-adapter"

describe("development mock adapter", () => {
  it("keeps the existing mock session and dispatch behavior for dev/test", () => {
    clearMockSession()
    expect(getMockCsrfToken()).toBeNull()
    expect(dispatchMockRequest({ method: "GET", path: "/plans" }).status).toBe(401)

    adoptMockSessionUser({
      id: "6b1f0c9a-2f3e-4d5b-8a7c-1d2e3f4a5b6c",
      email: "stella@example.com",
      display_name: "Stella",
      role: "user",
      created_at: "2026-11-26T13:34:00+08:00",
    })
    expect(getMockCsrfToken()).not.toBeNull()
    const me = dispatchMockRequest<{ email: string }>({ method: "GET", path: "/auth/me" })
    expect(me.status).toBe(200)
    expect(me.body.email).toBe("stella@example.com")

    clearMockSession()
    expect(getMockCsrfToken()).toBeNull()
  })
})
