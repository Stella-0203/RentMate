import { describe, expect, it } from "vitest"
import { resolvePostAuthPath, sanitizeRedirectTarget } from "./post-auth"

describe("sanitizeRedirectTarget", () => {
  it("keeps a valid internal path", () => {
    expect(sanitizeRedirectTarget("/plans/123?tab=materials")).toBe("/plans/123?tab=materials")
  })

  it("takes the first value when the query repeats", () => {
    expect(sanitizeRedirectTarget(["/admin", "/plans"])).toBe("/admin")
  })

  it("rejects external, protocol-relative, empty and non-string values", () => {
    expect(sanitizeRedirectTarget("https://example.com")).toBeNull()
    expect(sanitizeRedirectTarget("//example.com")).toBeNull()
    expect(sanitizeRedirectTarget("")).toBeNull()
    expect(sanitizeRedirectTarget(undefined)).toBeNull()
    expect(sanitizeRedirectTarget([null, "/plans"])).toBeNull()
  })
})

describe("resolvePostAuthPath", () => {
  it("sends an admin to /admin when no redirect was requested", () => {
    expect(resolvePostAuthPath("admin", null)).toBe("/admin")
  })

  it("keeps the ordinary user default at /plans", () => {
    expect(resolvePostAuthPath("user", null)).toBe("/plans")
    expect(resolvePostAuthPath(undefined, null)).toBe("/plans")
  })

  it("treats an empty redirect as no redirect", () => {
    expect(resolvePostAuthPath("admin", "")).toBe("/admin")
  })

  it("preserves a valid redirect for admins", () => {
    expect(resolvePostAuthPath("admin", "/plans/123")).toBe("/plans/123")
  })

  it("preserves a valid redirect for ordinary users", () => {
    expect(resolvePostAuthPath("user", "/admin")).toBe("/admin")
  })
})
