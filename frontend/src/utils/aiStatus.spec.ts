import { describe, expect, it } from "vitest"
import {
  aiStateGuidance,
  aiStateLabel,
  aiStatusSummary,
  formatBindingCode,
  jobAuthorizationPhase,
  jobPhaseActionLabel,
  jobPhaseActionable,
  jobPhaseHint,
  jobPhaseLabel,
  jobPhasePollable,
  type AiJobContext,
} from "./aiStatus"
import type { AiStatus, Job } from "../types/api"

function makeAiStatus(overrides: Partial<AiStatus> = {}): AiStatus {
  return {
    configured: true,
    enabled: true,
    provider: "deepseek",
    model: "deepseek-flash",
    key_configured: true,
    installation_id: "inst",
    bound: true,
    bound_to_current_user: true,
    bound_user: { display_name: "u", email: "u@example.com" },
    state: "ready",
    config_generation: "gen-1",
    max_calls_per_job: 1,
    timeout_seconds: 120,
    max_context_chars: 64000,
    worker: {
      running: true,
      status: "running",
      heartbeat_at: null,
      mode: "cleanup+ai",
      ai_state: "ready",
    },
    ...overrides,
  }
}

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: "job-1",
    task_type: "extract_material",
    status: "queued",
    attempt: 0,
    max_attempts: 3,
    target_type: "material",
    target_id: "m-1",
    replayed: false,
    ...overrides,
  }
}

describe("aiStatus 授权状态派生", () => {
  it("queued 未授权一律 fail-closed 为 unauthorized", () => {
    expect(jobAuthorizationPhase(null, null)).toBe("none")
    expect(jobAuthorizationPhase(makeJob({ authorized: false }), makeAiStatus())).toBe(
      "unauthorized",
    )
    expect(jobAuthorizationPhase(makeJob({}), makeAiStatus())).toBe("unauthorized")
  })

  it("已授权 queued 按配置代次与 AI 状态细分", () => {
    const ready = makeAiStatus()
    const authorized = makeJob({ authorized: true, authorization_generation: "gen-1" })
    expect(jobAuthorizationPhase(authorized, ready)).toBe("authorized_waiting")
    expect(jobAuthorizationPhase(authorized, null)).toBe("authorized_waiting")
    expect(
      jobAuthorizationPhase(
        makeJob({ authorized: true, authorization_generation: "gen-old" }),
        ready,
      ),
    ).toBe("stale")
    for (const [state, expected] of [
      ["unconfigured", "unconfigured"],
      ["config_error", "config_error"],
      ["disabled", "disabled"],
      ["unauthorized", "unbound"],
      ["worker_unavailable", "service_unavailable"],
      ["ineligible", "ineligible"],
    ] as const) {
      expect(
        jobAuthorizationPhase(authorized, makeAiStatus({ state, config_generation: "gen-1" })),
      ).toBe(expected)
    }
  })

  it("running 与终态直接按 Job 状态展示", () => {
    expect(jobAuthorizationPhase(makeJob({ status: "running" }), null)).toBe("running")
    expect(jobAuthorizationPhase(makeJob({ status: "succeeded" }), null)).toBe("succeeded")
    expect(jobAuthorizationPhase(makeJob({ status: "failed" }), null)).toBe("failed")
    expect(jobAuthorizationPhase(makeJob({ status: "cancelled" }), null)).toBe("cancelled")
    expect(jobAuthorizationPhase(makeJob({ status: "needs_manual" }), null)).toBe("needs_manual")
  })

  it("不同业务入口的等待/运行/成功文案不同", () => {
    const contexts: AiJobContext[] = ["material", "communication", "viewing", "verification"]
    expect(contexts.map((context) => jobPhaseLabel("unauthorized", context))).toEqual([
      "等待授权",
      "等待授权",
      "等待授权",
      "等待授权",
    ])
    expect(jobPhaseLabel("authorized_waiting", "material")).toBe("已授权，等待识别")
    expect(jobPhaseLabel("authorized_waiting", "communication")).toBe("已授权，等待提取")
    expect(jobPhaseLabel("authorized_waiting", "viewing")).toBe("已授权，等待整理")
    expect(jobPhaseLabel("authorized_waiting", "verification")).toBe("已授权，等待自动检索")
    expect(jobPhaseLabel("running", "material")).toBe("正在识别")
    expect(jobPhaseLabel("running", "verification")).toBe("正在检索合同内容")
    expect(jobPhaseLabel("succeeded", "verification")).toBe("自动检索已完成")
    expect(jobPhaseLabel("failed", "verification")).toBe("自动检索未完成")
  })

  it("授权动作只对可操作阶段开放；运行/已授权等待不重复创建", () => {
    expect(jobPhaseActionable("unauthorized", "material")).toBe(true)
    expect(jobPhaseActionable("stale", "material")).toBe(true)
    expect(jobPhaseActionable("authorized_waiting", "material")).toBe(false)
    expect(jobPhaseActionable("running", "material")).toBe(false)
    expect(jobPhaseActionable("unauthorized", "communication")).toBe(true)
    expect(jobPhaseActionable("succeeded", "communication")).toBe(false)
    expect(jobPhaseActionable("unauthorized", "viewing")).toBe(true)
    expect(jobPhaseActionable("succeeded", "viewing")).toBe(true)
    expect(jobPhaseActionable("authorized_waiting", "viewing")).toBe(false)
    expect(jobPhaseActionable("unauthorized", "verification")).toBe(true)
    expect(jobPhaseActionable("failed", "verification")).toBe(false)
    expect(jobPhaseActionLabel("unauthorized", "verification")).toBe("授权自动检索")
    expect(jobPhaseActionLabel("stale", "communication")).toBe("重新授权提取")
    expect(jobPhaseActionLabel("unauthorized", "viewing")).toBe("授权整理观察")
    expect(jobPhaseActionLabel("unauthorized", "material")).toBe("授权智能识别")
  })

  it("失败原因给出可理解提示，不暴露技术错误", () => {
    const mismatch = makeJob({ status: "failed", error_code: "authorization_mismatch" })
    expect(jobPhaseHint("failed", "material", mismatch, null)).toContain("重新授权")
    const tooLarge = makeJob({ status: "failed", error_code: "input_too_large" })
    expect(jobPhaseHint("failed", "material", tooLarge, null)).toContain("长度限制")
    const budget = makeJob({ status: "failed", error_code: "model_call_budget_exhausted" })
    expect(jobPhaseHint("failed", "material", budget, null)).toContain("预算")
    const schemaWithBlockedRepair = makeJob({
      status: "failed",
      error_code: "schema",
      error_message:
        "schema_invalid:claims[2].locator:model_type;repair_blocked_by=model_call_budget_exhausted",
    })
    const schemaHint = jobPhaseHint("failed", "communication", schemaWithBlockedRepair, null)
    expect(schemaHint).toContain("数据格式")
    expect(schemaHint).toContain("未自动再次调用模型")
    expect(schemaHint).not.toContain("预算")
    const legacyBudgetWithSchemaDetail = makeJob({
      status: "failed",
      error_code: "model_call_budget_exhausted",
      error_message:
        "schema_invalid:claims[0].locator:model_type;repair_blocked_by=model_call_budget_exhausted",
    })
    expect(jobPhaseHint("failed", "communication", legacyBudgetWithSchemaDetail, null)).toContain(
      "数据格式",
    )
    const plainSchema = makeJob({ status: "failed", error_code: "schema" })
    expect(jobPhaseHint("failed", "viewing", plainSchema, null)).toContain("数据格式")
  })

  it("AI 状态与引导文案完整且不含密钥/技术细节", () => {
    expect(aiStateLabel(null)).toContain("正在读取")
    expect(aiStateGuidance(makeAiStatus())).toBeNull()
    expect(aiStateGuidance(makeAiStatus({ state: "unconfigured" }))).toContain("ConfigureAI.bat")
    expect(aiStateGuidance(makeAiStatus({ state: "unauthorized" }))).toContain("绑定码")
    expect(aiStateGuidance(makeAiStatus({ state: "worker_unavailable" }))).toContain("Start.bat")
    expect(aiStateGuidance(makeAiStatus({ state: "ineligible" }))).toContain("管理员")
    expect(aiStatusSummary(makeAiStatus())).toContain("DeepSeek")
    expect(aiStatusSummary(makeAiStatus({ state: "disabled" }))).toBe("智能识别已关闭")
    expect(jobPhasePollable("authorized_waiting")).toBe(true)
    expect(jobPhasePollable("running")).toBe(true)
    expect(jobPhasePollable("unauthorized")).toBe(false)
    expect(formatBindingCode("abcdefghjklm")).toBe("ABCD-EFGH-JKLM")
  })
})
