/**
 * F24/F25 核对展示辅助
 *
 * ENUM_DICTIONARY 未提供 verification_task.status 文案（yaml 只有 processing/completed），
 * 本文件为前端临时展示映射；处置状态与证据角色文案仍使用 types/enums.ts 的字典映射。
 *
 * 页面展示接口返回的任务与十项；逐项处置只记录用户判断，不改档案，
 * 也不生成“合同有效/签约安全”结论。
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
  closed: "已关闭（已重核）",
}

export function verificationTaskStatusTone(status: VerificationTaskStatus): VerificationTone {
  if (status === "completed") {
    return "success"
  }
  if (status === "closed") {
    return "neutral"
  }
  return "brand"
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

/** 核对项状态用普通用户能理解的说法；不改契约码值 */
export function verificationDispositionLabel(disposition: VerificationDisposition): string {
  switch (disposition) {
    case "accepted":
      return "已确认"
    case "modified":
      return "已修改"
    case "ignored":
      return "已忽略"
    case "pending":
      return "待人工确认"
  }
}
