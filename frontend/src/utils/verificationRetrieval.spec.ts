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
import type { Job, VerificationItem } from "../types/api"

function makeJob(status: Job["status"]): Job {
  return {
    id: "job-1",
    task_type: "extract_contract_items",
    status,
    attempt: 0,
    max_attempts: 3,
    target_type: "verification_task",
    target_id: "v1",
    replayed: false,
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
    expect(deriveRetrievalKind([makeJob("queued")], false, null)).toBe("queued")
    expect(deriveRetrievalKind([makeJob("running")], false, null)).toBe("running")
    expect(deriveRetrievalKind([makeJob("succeeded")], false, null)).toBe("succeeded")
    expect(deriveRetrievalKind([makeJob("failed")], false, null)).toBe("failed")
    expect(deriveRetrievalKind([makeJob("cancelled")], false, null)).toBe("cancelled")
    expect(deriveRetrievalKind([makeJob("needs_manual")], false, null)).toBe("needs_manual")
  })

  it("合同 queued 且 found=false：显示等待自动检索，不宣称未检索到相关条款", () => {
    const item = makeItem({ found: false, display_hint: "未检索到相关条款" })
    const badge = verificationRetrievalBadge("queued", item)
    expect(badge.text).toBe("等待自动检索")
    expect(verificationRetrievalResultText("queued", item)).toBe("等待自动检索")
    const preview = verificationItemPreview(item, "queued")
    expect(preview).not.toContain("未检索到相关条款")
    expect(preview).toContain("排队")
    expect(verificationItemDisplayHint(item, "queued")).toBeNull()
    expect(verificationExcerptEmptyText("queued")).toContain("等待自动检索")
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
    expect(verificationRetrievalBadge("queued", item).text).toBe("等待自动检索")
    const notice = verificationTaskNotice("completed", "queued")
    expect(notice).toContain("已完成人工核对")
    expect(notice).toContain("处置结果不受影响")
    expect(verificationTaskNotice("completed", "succeeded")).toBeNull()
    expect(verificationTaskNotice("processing", "queued")).toContain("正在排队")
  })
})
