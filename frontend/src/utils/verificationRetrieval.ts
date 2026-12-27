/**
 * 合同核对自动检索状态表达辅助（P3.1-U2 / P3.2-A）
 *
 * 原则：
 *   - 自动检索是否完成只由关联的 extract_contract_items Job 真实状态证明；
 *   - 无关联 Job、加载中、多条 Job 或读取失败均为“状态未知”，使用中性提示，
 *     不得在无法证明检索完成时把 found=false 说成“未检索到相关条款”；
 *   - P3.2-A：queued 任务必须区分“等待授权”与“已授权等待”；配置/密钥变化后
 *     的旧授权视为失效，未配置/未绑定/关闭/服务不可用分别提示；
 *   - 人工处置状态（disposition / manual_excerpt / archive 关联）继续按接口展示，
 *     不因自动检索未完成而修改任务或条目的业务状态；
 *   - 不改变固定十项、item_code 精确匹配、text_match 字面比较及重核规则。
 */
import type {
  AiStatus,
  Job,
  JobTaskType,
  VerificationItem,
  VerificationTaskStatus,
} from "../types/api"
import { VERIFICATION_EVIDENCE_ROLE_TEXT } from "../types/enums"
import { jobAuthorizationPhase } from "./aiStatus"

export type RetrievalKind =
  | "loading"
  | "unknown"
  | "unauthorized"
  | "stale"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "needs_manual"
  | "ai_unconfigured"
  | "ai_unbound"
  | "ai_disabled"
  | "ai_unavailable"
  | "ai_error"
  | "ai_ineligible"

export type RetrievalTone = "neutral" | "brand" | "info" | "success" | "warning" | "danger"

export interface RetrievalBadge {
  text: string
  tone: RetrievalTone
}

/** 按关联 Job 列表、AI 安全状态与加载/错误状态派生自动检索状态（fail-closed 到 unknown） */
export function deriveRetrievalKind(
  jobs: readonly Job[],
  loading: boolean,
  error: string | null,
  aiStatus: AiStatus | null = null,
): RetrievalKind {
  if (error !== null) {
    return "unknown"
  }
  if (loading) {
    return "loading"
  }
  if (jobs.length !== 1) {
    return "unknown"
  }
  const job = jobs[0]
  if (job === undefined) {
    return "unknown"
  }
  if (job.status !== "queued") {
    switch (job.status) {
      case "running":
      case "succeeded":
      case "failed":
      case "cancelled":
      case "needs_manual":
        return job.status
      default:
        return "unknown"
    }
  }
  const phase = jobAuthorizationPhase(job, aiStatus)
  switch (phase) {
    case "unauthorized":
      return "unauthorized"
    case "stale":
      return "stale"
    case "authorized_waiting":
      return "queued"
    case "unconfigured":
      return "ai_unconfigured"
    case "unbound":
      return "ai_unbound"
    case "disabled":
      return "ai_disabled"
    case "service_unavailable":
      return "ai_unavailable"
    case "config_error":
      return "ai_error"
    case "ineligible":
      return "ai_ineligible"
    case "none":
      return "unknown"
    default:
      return "unknown"
  }
}

export function isContractRetrievalJob(job: Job): boolean {
  const taskType: JobTaskType = job.task_type
  return taskType === "extract_contract_items"
}

export function retrievalIsAuthorizationActionable(kind: RetrievalKind): boolean {
  return kind === "unauthorized" || kind === "stale"
}

export function retrievalStatusLabel(kind: RetrievalKind): string {
  switch (kind) {
    case "loading":
      return "正在读取自动检索状态"
    case "unauthorized":
      return "等待授权自动检索"
    case "stale":
      return "授权已失效，需重新授权"
    case "queued":
      return "已授权，等待自动检索"
    case "running":
      return "正在检索合同内容"
    case "succeeded":
      return "自动检索已完成"
    case "failed":
      return "自动检索未完成"
    case "cancelled":
      return "自动检索已取消"
    case "needs_manual":
      return "自动检索需人工处理"
    case "ai_unconfigured":
      return "智能识别未配置"
    case "ai_unbound":
      return "当前账号未绑定智能识别"
    case "ai_disabled":
      return "智能识别已关闭"
    case "ai_unavailable":
      return "识别服务不可用"
    case "ai_error":
      return "智能识别配置不可用"
    case "ai_ineligible":
      return "管理员账号不可授权"
    default:
      return "自动检索状态未知"
  }
}

export function verificationRetrievalBadge(
  kind: RetrievalKind,
  item: Pick<VerificationItem, "found">,
): RetrievalBadge {
  if (kind === "succeeded") {
    return item.found
      ? { text: "已找到相关条款", tone: "success" }
      : { text: "未检索到相关条款", tone: "warning" }
  }
  switch (kind) {
    case "loading":
      return { text: "正在读取自动检索状态…", tone: "neutral" }
    case "unauthorized":
      return { text: "等待授权自动检索", tone: "warning" }
    case "stale":
      return { text: "授权已失效，需重新授权", tone: "warning" }
    case "queued":
      return { text: "已授权，等待自动检索", tone: "info" }
    case "running":
      return { text: "正在检索合同内容", tone: "brand" }
    case "failed":
      return { text: "自动检索未完成", tone: "warning" }
    case "cancelled":
      return { text: "自动检索已取消", tone: "neutral" }
    case "needs_manual":
      return { text: "自动检索需人工处理", tone: "warning" }
    case "ai_unconfigured":
      return { text: "等待授权自动检索", tone: "warning" }
    case "ai_unbound":
      return { text: "等待授权自动检索", tone: "warning" }
    case "ai_disabled":
      return { text: "智能识别已关闭", tone: "warning" }
    case "ai_unavailable":
      return { text: "识别服务不可用", tone: "warning" }
    case "ai_error":
      return { text: "智能识别配置不可用", tone: "danger" }
    case "ai_ineligible":
      return { text: "管理员账号不可授权", tone: "danger" }
    default:
      return { text: "自动检索状态未知", tone: "neutral" }
  }
}

export function verificationRetrievalResultText(
  kind: RetrievalKind,
  item: Pick<VerificationItem, "found">,
): string {
  if (kind === "succeeded") {
    return item.found ? "已检索到相关条款" : "未检索到相关条款"
  }
  switch (kind) {
    case "loading":
      return "正在读取自动检索状态…"
    case "unauthorized":
      return "等待授权自动检索"
    case "stale":
      return "授权已失效，需重新授权"
    case "queued":
      return "已授权，等待自动检索"
    case "running":
      return "正在检索合同内容"
    case "failed":
      return "自动检索未完成"
    case "cancelled":
      return "自动检索已取消"
    case "needs_manual":
      return "自动检索需人工处理"
    case "ai_unconfigured":
      return "智能识别未配置"
    case "ai_unbound":
      return "当前账号未绑定智能识别"
    case "ai_disabled":
      return "智能识别已关闭"
    case "ai_unavailable":
      return "识别服务不可用"
    case "ai_error":
      return "智能识别配置不可用"
    case "ai_ineligible":
      return "管理员账号不可授权"
    default:
      return "自动检索状态未知"
  }
}

function retrievalListHint(kind: RetrievalKind): string {
  switch (kind) {
    case "loading":
      return "正在读取自动检索状态…"
    case "unauthorized":
      return "自动检索尚未获得授权，确认同意后才能调用外部模型；你也可以先手动填写或处置。"
    case "stale":
      return "智能识别配置或密钥已变更，旧授权不会自动执行；请重新授权。"
    case "queued":
      return "自动检索已授权，任务正在排队等待处理，可先手动填写或处置。"
    case "running":
      return "正在检索合同内容，请稍候。"
    case "failed":
      return "自动检索未完成，可手动填写或处置。"
    case "cancelled":
      return "自动检索已取消，可手动填写或处置。"
    case "needs_manual":
      return "自动检索需要人工查看，可手动填写或处置。"
    case "ai_unconfigured":
      return "智能识别未配置；请运行 ConfigureAI.bat 完成配置后再授权。"
    case "ai_unbound":
      return "当前账号未绑定智能识别；请在账号菜单生成绑定码并完成绑定。"
    case "ai_disabled":
      return "智能识别已关闭；请在 ConfigureAI.bat 中开启后重新授权。"
    case "ai_unavailable":
      return "识别服务不可用；请运行 Start.bat 启动识别 Worker 后再授权。"
    case "ai_error":
      return "智能识别配置不可用；请运行 ConfigureAI.bat 检查配置。"
    case "ai_ineligible":
      return "管理员账号不能代替普通用户授权自动检索。"
    case "succeeded":
      return "未检索到相关条款"
    default:
      return "自动检索状态未知，可手动填写或处置。"
  }
}

/**
 * 核对项列表/摘要预览。
 * 自动检索成功时按 found 展示真实摘录或“未检索到相关条款”；
 * 自动检索未完成时优先展示人工填写内容，否则给出中性状态提示。
 */
export function verificationItemPreview(
  item: Pick<
    VerificationItem,
    "found" | "excerpt" | "display_hint" | "manual_excerpt" | "disposition"
  >,
  kind: RetrievalKind,
): string {
  const manual = item.manual_excerpt?.trim() ?? ""
  if (kind === "succeeded") {
    if (item.found) {
      return item.excerpt?.trim() || item.display_hint?.trim() || "已找到相关条款"
    }
    if (manual !== "") {
      return `手填摘录：${manual}`
    }
    return item.display_hint?.trim() || "未检索到相关条款"
  }
  if (manual !== "") {
    return `手填摘录：${manual}`
  }
  if (item.disposition === "modified" && item.excerpt?.trim()) {
    return item.excerpt.trim()
  }
  if (item.found && item.excerpt?.trim()) {
    return item.excerpt.trim()
  }
  return retrievalListHint(kind)
}

/** 已成功找到条款时的来源/定位摘要 */
export function verificationItemSourceText(
  item: Pick<VerificationItem, "found" | "locator" | "evidence">,
): string | null {
  if (!item.found) {
    return null
  }
  const parts: string[] = []
  const locator = item.locator
  if (locator !== null && locator !== undefined) {
    if (locator.page !== null && locator.page !== undefined) {
      parts.push(`第 ${locator.page} 页`)
    } else if (locator.char_start !== null && locator.char_start !== undefined) {
      parts.push(`字符 ${locator.char_start}–${locator.char_end ?? "?"}`)
    }
  }
  const roles: string[] = []
  for (const evidence of item.evidence) {
    if (evidence.role) {
      const label = VERIFICATION_EVIDENCE_ROLE_TEXT[evidence.role]
      if (label !== undefined && !roles.includes(label)) {
        roles.push(label)
      }
    }
  }
  if (roles.length > 0) {
    parts.push(roles.join("、"))
  }
  return parts.length > 0 ? `来源：${parts.join(" · ")}` : null
}

/** 防止未证明自动检索完成时展示“未检索到相关条款”提示 */
export function verificationItemDisplayHint(
  item: Pick<VerificationItem, "found" | "display_hint">,
  kind: RetrievalKind,
): string | null {
  const hint = item.display_hint?.trim() ?? ""
  if (hint === "") {
    return null
  }
  if (kind !== "succeeded" && !item.found && hint.includes("未检索到相关条款")) {
    return null
  }
  return hint
}

/**
 * 空摘录提示。
 * readOnly=true（已完成/已关闭任务只读抽屉）不得提示“你也可以手动填写”。
 */
export function verificationExcerptEmptyText(kind: RetrievalKind, readOnly = false): string {
  switch (kind) {
    case "loading":
      return "正在读取自动检索状态…"
    case "unauthorized":
      return readOnly
        ? "自动检索尚未获得授权，没有合同摘录。"
        : "自动检索尚未授权，暂时没有合同摘录；授权后才会调用外部模型。"
    case "stale":
      return readOnly
        ? "自动检索授权已失效，没有合同摘录。"
        : "自动检索授权已失效，暂时没有合同摘录；请重新授权。"
    case "queued":
      return readOnly
        ? "自动检索已授权，等待自动检索完成后再查看合同摘录。"
        : "自动检索已授权，等待自动检索完成后再查看合同摘录；你也可以手动填写。"
    case "running":
      return "正在检索合同内容，请稍候。"
    case "failed":
      return readOnly
        ? "自动检索未完成，没有合同摘录。"
        : "自动检索未完成，暂时没有合同摘录，可手动填写。"
    case "cancelled":
      return readOnly
        ? "自动检索已取消，没有合同摘录。"
        : "自动检索已取消，暂时没有合同摘录，可手动填写。"
    case "needs_manual":
      return readOnly
        ? "自动检索需要人工查看，没有合同摘录。"
        : "自动检索需要人工查看，暂时没有合同摘录，可手动填写。"
    case "succeeded":
      return "未检索到相关条款时不提供摘录。"
    case "ai_unconfigured":
      return "智能识别未配置，尚未自动检索，没有合同摘录。"
    case "ai_unbound":
      return "当前账号未绑定智能识别，尚未自动检索，没有合同摘录。"
    case "ai_disabled":
      return "智能识别已关闭，尚未自动检索，没有合同摘录。"
    case "ai_unavailable":
      return "识别服务不可用，尚未自动检索，没有合同摘录。"
    case "ai_error":
      return "智能识别配置不可用，尚未自动检索，没有合同摘录。"
    case "ai_ineligible":
      return "管理员账号不能授权自动检索，没有合同摘录。"
    default:
      return "自动检索状态未知，暂时没有合同摘录。"
  }
}

/**
 * 任务级提示：区分人工核对是否已完成与自动检索是否完成；
 * 已完成人工核对的任务明确说明处置结果不受自动检索未完成影响。
 */
export function verificationTaskNotice(
  taskStatus: VerificationTaskStatus,
  kind: RetrievalKind,
): string | null {
  if (taskStatus !== "processing") {
    if (kind === "succeeded") {
      return null
    }
    const stateText = (() => {
      switch (kind) {
        case "loading":
          return "正在读取自动检索状态"
        case "unauthorized":
          return "自动检索尚未授权"
        case "stale":
          return "自动检索授权已失效"
        case "queued":
          return "自动检索仍在等待中"
        case "running":
          return "自动检索仍在进行中"
        case "failed":
          return "自动检索未完成"
        case "cancelled":
          return "自动检索已取消"
        case "needs_manual":
          return "自动检索需要人工处理"
        case "ai_unconfigured":
          return "智能识别未配置"
        case "ai_unbound":
          return "当前账号未绑定智能识别"
        case "ai_disabled":
          return "智能识别已关闭"
        case "ai_unavailable":
          return "识别服务不可用"
        case "ai_error":
          return "智能识别配置不可用"
        case "ai_ineligible":
          return "管理员账号不可授权自动检索"
        default:
          return "自动检索状态未知"
      }
    })()
    const prefix = taskStatus === "completed" ? "该任务已完成人工核对" : "该任务已结束"
    return `${prefix}；${stateText}，你的处置结果不受影响。`
  }
  switch (kind) {
    case "loading":
      return "正在读取自动检索状态…"
    case "unauthorized":
      return "自动检索尚未获得授权；确认同意后才能调用外部模型，你也可以先手动填写或处置。"
    case "stale":
      return "自动检索授权已失效，请重新授权本次任务；你也可以先手动填写或处置。"
    case "queued":
      return "自动检索已授权，任务正在排队，完成后会更新尚未处置的核对项；你也可以先手动填写或处置。"
    case "running":
      return "正在自动检索合同内容，完成后会更新尚未处置的核对项。"
    case "ai_unconfigured":
    case "ai_unbound":
    case "ai_disabled":
    case "ai_unavailable":
    case "ai_error":
    case "ai_ineligible":
      return "自动检索当前不可用；你仍可手动填写或处置核对项。"
    default:
      return null
  }
}
