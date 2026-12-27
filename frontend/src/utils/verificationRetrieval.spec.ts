import { describe, expect, it } from "vitest"
import {
  deriveRetrievalKind,
  verificationExcerptEmptyText,
  verificationItemDisplayHint,
  verificationItemPreview,
  verificationItemSourceText,
  verificationRetrievalBadge,
  verificationRetrievalResultText,
  verificationTaskNotice,
} from "./verificationRetrieval"
import { verificationDispositionLabel } from "./verifications"
import type { AiStatus, Job, VerificationItem } from "../types/api"

function makeJob(status: Job["status"], overrides: Partial<Job> = {}): Job {
  return {
    id: "job-1",
    task_type: "extract_contract_items",
    status,
    attempt: 0,
    max_attempts: 3,
    target_type: "verification_task",
    target_id: "v1",
    replayed: false,
    ...overrides,
  }
}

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

function makeItem(overrides: Partial<VerificationItem> = {}): VerificationItem {
  return {
    id: "vi-1",
    item_code: "rent",
    found: false,
    excerpt: null,
    locator: null,
    archive_link_status: "unlinked",
    text_match: null,
    archive_value: null,
    evidence: [],
    disposition: "pending",
    display_hint: "未检索到相关条款",
    ...overrides,
  }
}

describe("verificationRetrieval", () => {
  it("按关联 Job 状态派生自动检索状态；无 Job/多条/错误均 fail-closed 为未知", () => {
    expect(deriveRetrievalKind([], false, null)).toBe("unknown")
    expect(deriveRetrievalKind([], true, null)).toBe("loading")
    expect(deriveRetrievalKind([makeJob("queued")], false, "err")).toBe("unknown")
    expect(deriveRetrievalKind([makeJob("queued"), makeJob("queued")], false, null)).toBe("unknown")
    expect(deriveRetrievalKind([makeJob("queued", { authorized: true })], false, null)).toBe("queued")
    expect(deriveRetrievalKind([makeJob("queued", { authorized: false })], false, null)).toBe("unauthorized")
    expect(deriveRetrievalKind([makeJob("running")], false, null)).toBe("running")
    expect(deriveRetrievalKind([makeJob("succeeded")], false, null)).toBe("succeeded")
    expect(deriveRetrievalKind([makeJob("failed")], false, null)).toBe("failed")
    expect(deriveRetrievalKind([makeJob("cancelled")], false, null)).toBe("cancelled")
    expect(deriveRetrievalKind([makeJob("needs_manual")], false, null)).toBe("needs_manual")
  })

  it("合同已授权 queued 且 found=false：显示已授权等待自动检索，不宣称未检索到相关条款", () => {
    const item = makeItem({ found: false, display_hint: "未检索到相关条款" })
    const badge = verificationRetrievalBadge("queued", item)
    expect(badge.text).toBe("已授权，等待自动检索")
    expect(verificationRetrievalResultText("queued", item)).toBe("已授权，等待自动检索")
    const preview = verificationItemPreview(item, "queued")
    expect(preview).not.toContain("未检索到相关条款")
    expect(preview).toContain("排队")
    expect(verificationItemDisplayHint(item, "queued")).toBeNull()
    expect(verificationExcerptEmptyText("queued")).toContain("等待自动检索")
  })

  it("未授权 queued：显示等待授权，与已授权等待和已完成区分", () => {
    const item = makeItem({ found: false, display_hint: "未检索到相关条款" })
    expect(verificationRetrievalBadge("unauthorized", item).text).toBe("等待授权自动检索")
    expect(verificationRetrievalResultText("unauthorized", item)).toBe("等待授权自动检索")
    expect(verificationItemPreview(item, "unauthorized")).toContain("尚未获得授权")
    expect(verificationItemPreview(item, "unauthorized")).not.toContain("未检索到相关条款")
    expect(verificationExcerptEmptyText("unauthorized")).toContain("授权")
    const notice = verificationTaskNotice("completed", "unauthorized")
    expect(notice).toContain("已完成人工核对")
    expect(notice).toContain("尚未授权")
    expect(notice).toContain("处置结果不受影响")
  })

  it("配置变化/未配置/未绑定/关闭/服务不可用/管理员分别派生准确状态", () => {
    const stale = makeJob("queued", {
      authorized: true,
      authorization_generation: "gen-old",
    })
    expect(deriveRetrievalKind([stale], false, null, makeAiStatus({ config_generation: "gen-new" }))).toBe("stale")
    expect(
      deriveRetrievalKind([makeJob("queued", { authorized: true, authorization_generation: "gen-1" })], false, null, makeAiStatus({ config_generation: "gen-1" })),
    ).toBe("queued")
    for (const [state, expected] of [
      ["unconfigured", "ai_unconfigured"],
      ["unauthorized", "ai_unbound"],
      ["disabled", "ai_disabled"],
      ["worker_unavailable", "ai_unavailable"],
      ["config_error", "ai_error"],
      ["ineligible", "ai_ineligible"],
    ] as const) {
      expect(
        deriveRetrievalKind(
          [makeJob("queued", { authorized: true, authorization_generation: "gen-1" })],
          false,
          null,
          makeAiStatus({ config_generation: "gen-1", state }),
        ),
      ).toBe(expected)
    }
    expect(verificationRetrievalBadge("stale", makeItem()).text).toBe("授权已失效，需重新授权")
    expect(verificationRetrievalBadge("ai_disabled", makeItem()).text).toBe("智能识别已关闭")
    expect(verificationRetrievalBadge("ai_unavailable", makeItem()).text).toBe("识别服务不可用")
    expect(verificationRetrievalBadge("ai_ineligible", makeItem()).text).toBe("管理员账号不可授权")
    expect(verificationExcerptEmptyText("ai_unbound", true)).not.toContain("手动填写")
  })

  it("只读空摘录不会提示“你也可以手动填写”", () => {
    expect(verificationExcerptEmptyText("queued", false)).toContain("你也可以手动填写")
    expect(verificationExcerptEmptyText("queued", true)).not.toContain("手动填写")
    expect(verificationExcerptEmptyText("failed", true)).not.toContain("手动填写")
    expect(verificationExcerptEmptyText("unauthorized", true)).not.toContain("手动填写")
  })

  it("合同成功且 found=false：才展示未检索到相关条款", () => {
    const item = makeItem({ found: false, display_hint: "未检索到相关条款" })
    const badge = verificationRetrievalBadge("succeeded", item)
    expect(badge.text).toBe("未检索到相关条款")
    expect(verificationRetrievalResultText("succeeded", item)).toBe("未检索到相关条款")
    expect(verificationItemPreview(item, "succeeded")).toBe("未检索到相关条款")
    expect(verificationItemDisplayHint(item, "succeeded")).toBe("未检索到相关条款")
    expect(verificationExcerptEmptyText("succeeded")).toBe("未检索到相关条款时不提供摘录。")
  })

  it("合同成功且 found=true：显示实际摘录与来源", () => {
    const item = makeItem({
      found: true,
      excerpt: "月租金 4500 元",
      locator: { page: 2, char_start: 10, char_end: 20 },
      evidence: [{ role: "archive", label: "档案有效信息" }],
      display_hint: null,
    })
    expect(verificationRetrievalBadge("succeeded", item).text).toBe("已找到相关条款")
    expect(verificationItemPreview(item, "succeeded")).toBe("月租金 4500 元")
    expect(verificationItemSourceText(item)).toBe("来源：第 2 页 · 档案有效信息")
  })

  it("其他自动检索状态使用准确且中性的文案", () => {
    const item = makeItem()
    expect(verificationRetrievalBadge("running", item).text).toBe("正在检索合同内容")
    expect(verificationRetrievalBadge("failed", item).text).toBe("自动检索未完成")
    expect(verificationRetrievalBadge("cancelled", item).text).toBe("自动检索已取消")
    expect(verificationRetrievalBadge("unknown", item).text).toBe("自动检索状态未知")
    expect(verificationRetrievalResultText("failed", item)).toBe("自动检索未完成")
    expect(verificationRetrievalResultText("cancelled", item)).toBe("自动检索已取消")
    expect(verificationRetrievalResultText("unknown", item)).toBe("自动检索状态未知")
    expect(verificationItemPreview(item, "failed")).not.toContain("未检索到相关条款")
    expect(verificationItemPreview(item, "unknown")).not.toContain("未检索到相关条款")
  })

  it("人工已完成处置与自动检索排队并存：保留人工状态与手填内容，任务完成状态不被改写", () => {
    const item = makeItem({
      disposition: "modified",
      manual_excerpt: "押金为一个月租金",
      display_hint: "未检索到相关条款",
    })
    expect(verificationDispositionLabel(item.disposition)).toBe("已修改")
    expect(verificationItemPreview(item, "queued")).toContain("手填摘录：押金为一个月租金")
    expect(verificationRetrievalBadge("queued", item).text).toBe("已授权，等待自动检索")
    const notice = verificationTaskNotice("completed", "queued")
    expect(notice).toContain("已完成人工核对")
    expect(notice).toContain("处置结果不受影响")
    expect(verificationTaskNotice("completed", "succeeded")).toBeNull()
    expect(verificationTaskNotice("processing", "queued")).toContain("正在排队")
  })
})
