/**
 * F24/F25 核对展示辅助
 *
 * ENUM_DICTIONARY 未提供 verification_task.status 文案（yaml 只有 processing/completed），
 * 本文件为前端临时展示映射；处置状态与证据角色文案仍使用 types/enums.ts 的字典映射。
 *
 * M08 暂缓：页面只读展示接口返回的任务与十项，不推断完成、不生成签约安全结论。
 */
import type {
  VerificationDisposition,
  VerificationTaskStatus,
  VerificationTextMatch,
} from "../types/api"

export type VerificationTone = "neutral" | "brand" | "success" | "warning" | "danger"

export const VERIFICATION_TASK_STATUS_TEXT: Record<VerificationTaskStatus, string> = {
  processing: "处理中",
  completed: "已完成",
}

export function verificationTaskStatusTone(status: VerificationTaskStatus): VerificationTone {
  return status === "completed" ? "success" : "brand"
}

export function verificationDispositionTone(
  disposition: VerificationDisposition,
): VerificationTone {
  switch (disposition) {
    case "accepted":
      return "success"
    case "modified":
      return "brand"
    case "ignored":
      return "neutral"
    case "pending":
      return "warning"
  }
}

export function verificationTextMatchTone(match: VerificationTextMatch): VerificationTone {
  switch (match) {
    case "match":
      return "success"
    case "mismatch":
      return "danger"
    case "undetermined":
      return "warning"
  }
}
