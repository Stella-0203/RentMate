/**
 * P3.2-A 智能识别授权状态展示辅助。
 *
 * 原则：
 *   - 任务是否可执行由服务端 Job 授权字段 + GET /ai/status 的真实状态共同决定；
 *   - 未授权、配置变化、未配置、未绑定、已关闭、服务不可用、已授权等待、运行与终态
 *     使用不同文案，不把“已排队”误写成“正在识别”，也不把“未配置”写成“失败”；
 *   - 前端只展示状态与引导，不持有 API Key、不读取本机配置文件。
 */
import type { AiRuntimeState, AiStatus, Job, JobStatus } from "../types/api"

export const MAX_OUTPUT_TOKENS = 4096

export type AiTone = "neutral" | "brand" | "info" | "success" | "warning" | "danger"

export const AI_STATE_TEXT: Record<AiRuntimeState, string> = {
  ineligible: "管理员账号不可授权智能识别",
  unconfigured: "智能识别未配置",
  config_error: "智能识别配置不可用",
  disabled: "智能识别已关闭",
  unauthorized: "当前账号未绑定智能识别",
  worker_unavailable: "识别服务不可用",
  ready: "智能识别可用",
}

export function aiStateLabel(status: AiStatus | null): string {
  if (status === null) {
    return "正在读取智能识别状态"
  }
  return AI_STATE_TEXT[status.state] ?? "智能识别状态未知"
}

export function aiStateGuidance(status: AiStatus | null): string | null {
  if (status === null) {
    return null
  }
  switch (status.state) {
    case "ready":
      return null
    case "ineligible":
      return "管理员账号不能代替普通用户授权或执行智能识别；请使用普通用户账号。"
    case "unconfigured":
      return "请在个人运行包根目录双击 ConfigureAI.bat，保存 API Key 并开启智能识别。"
    case "config_error":
      return "请双击 ConfigureAI.bat 检查配置，或重新保存 API Key。"
    case "disabled":
      return "智能识别已关闭；请在 ConfigureAI.bat 中开启后再授权。"
    case "unauthorized":
      return "请在右上角账号菜单生成绑定码，并在 ConfigureAI.bat 中绑定当前 RentMate 普通用户账号。"
    case "worker_unavailable":
      return "识别服务未运行；请运行 Start.bat 启动 RentMate 服务与识别 Worker。"
  }
}

export function isAiReady(status: AiStatus | null): boolean {
  return status?.state === "ready"
}

/** 生成安全的授权状态文案；不向用户暴露密钥、内部路径或技术堆栈。 */
export function aiStatusSummary(status: AiStatus | null): string {
  if (status === null) {
    return "正在读取智能识别状态"
  }
  if (status.state !== "ready") {
    return aiStateLabel(status)
  }
  const rawProvider = status.provider.trim() || "DeepSeek"
  const provider = rawProvider.toLowerCase() === "deepseek" ? "DeepSeek" : rawProvider
  const model = status.model.trim() || "deepseek-flash"
  return `智能识别可用（${provider} / ${model}）`
}

export type AiJobPhase =
  | "none"
  | "unauthorized"
  | "stale"
  | "authorized_waiting"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "needs_manual"
  | "unconfigured"
  | "config_error"
  | "disabled"
  | "unbound"
  | "service_unavailable"
  | "ineligible"

export type AiJobContext = "material" | "communication" | "viewing" | "verification"

/**
 * 结合 Job 真实字段与 AI 状态派生阶段。
 * - 真实 API 的 Job 始终包含 authorized 布尔值；
 * - queued 且 authorized !== true 一律视为未授权（fail-closed）；
 * - 已授权但本机配置代次变化，视为授权失效，必须重新授权。
 */
export function jobAuthorizationPhase(
  job: Job | null | undefined,
  aiStatus: AiStatus | null,
): AiJobPhase {
  if (job === undefined || job === null) {
    return "none"
  }
  const status: JobStatus = job.status
  if (status === "running" || status === "succeeded" || status === "failed" || status === "cancelled" || status === "needs_manual") {
    return status
  }
  if (status !== "queued") {
    return "none"
  }
  if (job.authorized !== true) {
    return "unauthorized"
  }
  if (
    aiStatus !== null &&
    aiStatus.config_generation !== null &&
    job.authorization_generation !== undefined &&
    job.authorization_generation !== null &&
    job.authorization_generation !== aiStatus.config_generation
  ) {
    return "stale"
  }
  if (aiStatus === null) {
    return "authorized_waiting"
  }
  switch (aiStatus.state) {
    case "ready":
      return "authorized_waiting"
    case "unconfigured":
      return "unconfigured"
    case "config_error":
      return "config_error"
    case "disabled":
      return "disabled"
    case "unauthorized":
      return "unbound"
    case "worker_unavailable":
      return "service_unavailable"
    case "ineligible":
      return "ineligible"
  }
}

export function jobPhaseLabel(phase: AiJobPhase, context: AiJobContext): string {
  switch (phase) {
    case "none":
      switch (context) {
        case "material":
          return "暂无智能识别任务"
        case "communication":
          return "暂无提取任务"
        case "viewing":
          return "尚未整理"
        case "verification":
          return "暂无自动检索任务"
      }
    case "unauthorized":
      return "等待授权"
    case "stale":
      return "授权已失效，需重新授权"
    case "authorized_waiting":
      switch (context) {
        case "material":
          return "已授权，等待识别"
        case "communication":
          return "已授权，等待提取"
        case "viewing":
          return "已授权，等待整理"
        case "verification":
          return "已授权，等待自动检索"
      }
    case "running":
      switch (context) {
        case "material":
          return "正在识别"
        case "communication":
          return "正在提取"
        case "viewing":
          return "正在整理"
        case "verification":
          return "正在检索合同内容"
      }
    case "succeeded":
      switch (context) {
        case "material":
          return "识别完成，待查看"
        case "communication":
          return "提取完成"
        case "viewing":
          return "整理完成"
        case "verification":
          return "自动检索已完成"
      }
    case "failed":
      switch (context) {
        case "material":
          return "识别失败"
        case "communication":
          return "提取失败"
        case "viewing":
          return "整理失败"
        case "verification":
          return "自动检索未完成"
      }
    case "cancelled":
      switch (context) {
        case "material":
          return "识别已取消"
        case "communication":
          return "提取已取消"
        case "viewing":
          return "整理已取消"
        case "verification":
          return "自动检索已取消"
      }
    case "needs_manual":
      switch (context) {
        case "material":
          return "识别需人工处理"
        case "communication":
          return "提取需人工处理"
        case "viewing":
          return "整理需人工处理"
        case "verification":
          return "自动检索需人工处理"
      }
    case "unconfigured":
      return "智能识别未配置"
    case "config_error":
      return "智能识别配置不可用"
    case "disabled":
      return "智能识别已关闭"
    case "unbound":
      return "当前账号未绑定智能识别"
    case "service_unavailable":
      return "识别服务不可用"
    case "ineligible":
      return "管理员账号不可授权"
  }
}

export function jobPhaseTone(phase: AiJobPhase): AiTone {
  switch (phase) {
    case "unauthorized":
    case "stale":
    case "needs_manual":
      return "warning"
    case "authorized_waiting":
      return "info"
    case "running":
      return "brand"
    case "succeeded":
      return "success"
    case "failed":
    case "config_error":
    case "ineligible":
      return "danger"
    case "service_unavailable":
    case "disabled":
    case "unconfigured":
    case "unbound":
      return "warning"
    case "cancelled":
    case "none":
      return "neutral"
  }
}

function failureHint(job: Job | null | undefined, context: AiJobContext): string {
  const code = (job?.error_code ?? "").trim().toLowerCase()
  if (code === "authorization_invalid" || code === "authorization_mismatch") {
    return "授权已失效或任务内容已变化，请重新授权后再识别。"
  }
  if (code === "input_too_large") {
    return "输入内容超过长度限制，无法进行智能识别；请缩短材料或合同内容后重试。"
  }
  if (code === "model_call_budget_exhausted" || code === "model_call_budget_unavailable") {
    const message = (job?.error_message ?? "").trim()
    if (
      message.startsWith("schema_invalid:") ||
      message.startsWith("output_truncated") ||
      message.startsWith("empty_content")
    ) {
      return "本次智能识别返回的数据格式不符合要求，未能生成有效结果。为避免额外费用，系统未自动再次调用模型。"
    }
    return "本次任务的模型调用预算已用尽或不可用，请稍后重新发起任务。"
  }
  if (code === "schema") {
    const message = (job?.error_message ?? "").trim()
    if (message.includes("repair_blocked_by=")) {
      return "本次智能识别返回的数据格式不符合要求，未能生成有效结果。为避免额外费用，系统未自动再次调用模型。"
    }
    return "本次智能识别返回的数据格式不符合要求，未能生成有效结果。如需重试，请重新发起任务并授权。"
  }
  switch (context) {
    case "material":
      return "智能识别未完成，可稍后重新识别，或直接手动维护房源信息。"
    case "communication":
      return "沟通内容提取未完成；如需重试，请追加新的沟通版本后再授权提取。"
    case "viewing":
      return "观察整理未完成，可稍后重新整理，或手动处理候选条目。"
    case "verification":
      return "自动检索未完成，可在任务仍处理中时使用“重新核对”，或手动填写核对项。"
  }
}

export function jobPhaseHint(
  phase: AiJobPhase,
  context: AiJobContext,
  job?: Job | null,
  aiStatus?: AiStatus | null,
): string | null {
  switch (phase) {
    case "none":
      return null
    case "unauthorized":
      return "该任务尚未获得你的授权；调用外部模型前需要你明确确认并同意费用与隐私说明。"
    case "stale":
      return "授权已失效（智能识别配置或密钥已变更），旧授权不会自动执行，请重新授权本次任务。"
    case "authorized_waiting":
      return "已授权；识别服务处理完成后会自动更新结果。"
    case "running":
      switch (context) {
        case "material":
          return "正在识别材料内容，请稍候。"
        case "communication":
          return "正在提取沟通候选，请稍候。"
        case "viewing":
          return "正在整理观察内容，请稍候。"
        case "verification":
          return "正在检索合同内容，请稍候。"
      }
    case "succeeded":
      return null
    case "failed":
      return failureHint(job, context)
    case "cancelled":
      switch (context) {
        case "material":
          return "智能识别任务已取消，可重新发起并授权。"
        case "communication":
          return "沟通内容提取已取消；如需重试，请追加新的沟通版本。"
        case "viewing":
          return "观察整理已取消，可重新整理并授权。"
        case "verification":
          return "自动检索已取消；可在任务仍处理中时重新核对。"
      }
    case "needs_manual":
      switch (context) {
        case "material":
          return "智能识别需要人工查看，请查看材料内容或直接手动维护房源信息。"
        case "communication":
          return "提取需要人工查看，可手动处理现有候选。"
        case "viewing":
          return "整理需要人工查看，可手动处理现有候选。"
        case "verification":
          return "自动检索需要人工查看，可手动填写或处置核对项。"
      }
    case "unconfigured":
    case "config_error":
    case "disabled":
    case "unbound":
    case "service_unavailable":
    case "ineligible":
      return aiStatusGuidanceForPhase(phase, aiStatus)
  }
}

function aiStatusGuidanceForPhase(phase: AiJobPhase, aiStatus?: AiStatus | null): string | null {
  if (phase === "unconfigured") {
    return "请在个人运行包根目录双击 ConfigureAI.bat，保存 API Key 并开启智能识别。"
  }
  if (phase === "config_error") {
    return "请双击 ConfigureAI.bat 检查配置，或重新保存 API Key。"
  }
  if (phase === "disabled") {
    return "智能识别已关闭；请在 ConfigureAI.bat 中开启后再授权。"
  }
  if (phase === "unbound") {
    return "请在右上角账号菜单生成绑定码，并在 ConfigureAI.bat 中绑定当前 RentMate 普通用户账号。"
  }
  if (phase === "service_unavailable") {
    return "识别服务未运行；请运行 Start.bat 启动 RentMate 服务与识别 Worker。"
  }
  if (phase === "ineligible") {
    return "管理员账号不能代替普通用户授权或执行智能识别；请使用普通用户账号。"
  }
  return aiStateGuidance(aiStatus ?? null)
}

export function jobPhasePollable(phase: AiJobPhase): boolean {
  return phase === "authorized_waiting" || phase === "running"
}

/** 该阶段下点击入口是否应打开统一授权确认弹窗。 */
export function jobPhaseActionable(phase: AiJobPhase, context: AiJobContext): boolean {
  switch (context) {
    case "material":
      return phase !== "authorized_waiting" && phase !== "running"
    case "communication":
      return phase === "unauthorized" || phase === "stale"
    case "viewing":
      return (
        phase === "none" ||
        phase === "unauthorized" ||
        phase === "stale" ||
        phase === "succeeded" ||
        phase === "failed" ||
        phase === "cancelled" ||
        phase === "needs_manual" ||
        phase === "unconfigured" ||
        phase === "config_error" ||
        phase === "disabled" ||
        phase === "unbound" ||
        phase === "service_unavailable" ||
        phase === "ineligible"
      )
    case "verification":
      return phase === "unauthorized" || phase === "stale"
  }
}

export function jobPhaseActionLabel(phase: AiJobPhase, context: AiJobContext): string | null {
  switch (context) {
    case "material":
      if (phase === "unauthorized") return "授权智能识别"
      if (phase === "stale") return "重新授权"
      if (phase === "succeeded") return "重新识别内容"
      if (phase === "failed" || phase === "cancelled" || phase === "needs_manual" || phase === "none") {
        return "识别材料内容"
      }
      if (
        phase === "unconfigured" ||
        phase === "config_error" ||
        phase === "disabled" ||
        phase === "unbound" ||
        phase === "service_unavailable" ||
        phase === "ineligible"
      ) {
        return "查看识别设置"
      }
      return null
    case "communication":
      if (phase === "unauthorized") return "授权提取沟通内容"
      if (phase === "stale") return "重新授权提取"
      return null
    case "viewing":
      if (phase === "unauthorized") return "授权整理观察"
      if (phase === "stale") return "重新授权整理"
      if (phase === "failed" || phase === "cancelled" || phase === "needs_manual") {
        return "重新整理观察"
      }
      if (phase === "succeeded") return "再次整理观察"
      return "整理观察"
    case "verification":
      if (phase === "unauthorized") return "授权自动检索"
      if (phase === "stale") return "重新授权自动检索"
      return null
  }
}

export function formatBindingCode(code: string): string {
  const normalized = code.replace(/[^A-Z0-9]/gi, "").toUpperCase()
  const groups: string[] = []
  for (let index = 0; index < normalized.length; index += 4) {
    groups.push(normalized.slice(index, index + 4))
  }
  return groups.join("-")
}
