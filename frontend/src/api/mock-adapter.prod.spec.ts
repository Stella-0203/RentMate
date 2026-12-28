import { describe, expect, it } from "vitest"

import { getDevAdminAccount, getDevDemoAccount } from "./mock-adapter.prod"

describe("production mock adapter isolation", () => {
  it("returns no development demo or admin test account in production", () => {
    expect(getDevDemoAccount()).toBeNull()
    expect(getDevAdminAccount()).toBeNull()
  })
})
