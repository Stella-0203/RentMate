/**
 * 材料解析状态与智能识别状态展示辅助（P3.1-U1）
 *
 * 边界：
 *   - 文件解析状态（parse_status）由 MaterialStatusBadge 原样展示；
 *   - 本模块只把 latest_job 的真实状态翻译成普通用户能理解的“智能识别”提示，
 *     不根据 queued_at、LLM_ENABLED 或任何本机配置推断识别服务是否运行；
 *   - 图片（stored）仅保存：不产生等待识别提示，也不提供识别入口；
 *   - 解析失败只展示安全可理解的业务提示，不暴露 parse_failed / INTERNAL_ERROR /
 *     原始异常堆栈或内部服务错误。
 */
import type { Job, JobStatus, Material } from "../types/api"
import { isImageMaterial } from "./materials"

export type RecognitionTone = "neutral" | "brand" | "info" | "success" | "warning" | "danger"

export type MaterialRecognitionKind =
  | "stored"
  | "none"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "needs_manual"

export interface MaterialRecognitionView {
  kind: MaterialRecognitionKind
  label: string
  tone: RecognitionTone
  hint: string | null
  /** true 仅表示仍有真实 queued/running 任务可刷新，不代表任何服务运行状态 */
  pollable: boolean
}

export const PARSE_FAILURE_FALLBACK_TEXT = "文件解析失败，请检查文件内容或格式后重试。"
export const PARSE_TIMEOUT_TEXT = "文件解析超时，请稍后重试，或检查文件内容与格式。"

export const RECOGNITION_QUEUED_EXPLANATION =
  "文件已解析，智能识别任务正在排队。识别服务未运行时，任务将保留在队列中。你也可以直接手动维护房源信息。"

const RECOGNITION_RUNNING_HINT = "正在识别材料内容，请稍候。"
const RECOGNITION_FAILED_HINT = "智能识别未完成，可稍后重新识别，或直接手动维护房源信息。"
const RECOGNITION_CANCELLED_HINT = "智能识别任务已取消，可重新识别，或直接手动维护房源信息。"
const RECOGNITION_MANUAL_HINT = "智能识别需要人工查看，请查看材料内容或直接手动维护房源信息。"

const TECHNICAL_ERROR_PATTERN =
  /(parse_failed|parse_timeout|internal_error|traceback|exception|stack\s*trace|errno|socket|\.py\b|\.java\b|\bline\s+\d+|error\s*:|errno\s*:|500|502|503)/i

/**
 * 解析失败文案：优先保留后端已提供的安全中文业务提示；
 * 错误码、英文内部标识、堆栈/技术细节一律转成用户可理解的固定提示。
 */
export function safeParseFailureText(parseError: string | null | undefined): string {
  const raw = (parseError ?? "").trim()
  if (raw === "") {
    return PARSE_FAILURE_FALLBACK_TEXT
  }
  const normalized = raw.toLowerCase()
  if (normalized === "parse_timeout") {
    return PARSE_TIMEOUT_TEXT
  }
  if (normalized === "parse_failed" || normalized === "internal_error") {
    return PARSE_FAILURE_FALLBACK_TEXT
  }
  if (raw.includes("\n") || raw.includes("\r") || raw.length > 120) {
    return PARSE_FAILURE_FALLBACK_TEXT
  }
  if (TECHNICAL_ERROR_PATTERN.test(raw)) {
    return PARSE_FAILURE_FALLBACK_TEXT
  }
  // 保留已有可理解的中文业务提示（如“扫描版无文本层，需手动录入”）
  if (/[\u4e00-\u9fff]/.test(raw)) {
    return raw
  }
  return PARSE_FAILURE_FALLBACK_TEXT
}

/** 仅把 extract_material 类型的 Job 视为材料智能识别任务 */
function recognitionJob(material: Material): Job | null {
  const job = material.latest_job ?? null
  if (job === null || job.task_type !== "extract_material") {
    return null
  }
  return job
}

function recognitionForJobStatus(status: JobStatus): MaterialRecognitionView {
  switch (status) {
    case "queued":
      return {
        kind: "queued",
        label: "等待智能识别",
        tone: "info",
        hint: RECOGNITION_QUEUED_EXPLANATION,
        pollable: true,
      }
    case "running":
      return {
        kind: "running",
        label: "正在识别",
        tone: "brand",
        hint: RECOGNITION_RUNNING_HINT,
        pollable: true,
      }
    case "succeeded":
      return {
        kind: "succeeded",
        label: "识别完成，待查看",
        tone: "success",
        hint: null,
        pollable: false,
      }
    case "failed":
      return {
        kind: "failed",
        label: "识别失败",
        tone: "danger",
        hint: RECOGNITION_FAILED_HINT,
        pollable: false,
      }
    case "cancelled":
      return {
        kind: "cancelled",
        label: "识别已取消",
        tone: "neutral",
        hint: RECOGNITION_CANCELLED_HINT,
        pollable: false,
      }
    case "needs_manual":
      return {
        kind: "needs_manual",
        label: "识别需人工处理",
        tone: "warning",
        hint: RECOGNITION_MANUAL_HINT,
        pollable: false,
      }
  }
}

/**
 * 返回材料当前可展示的智能识别状态；已删除材料返回 null。
 * 图片、尚未解析完成、以及没有 extract_material 任务的材料返回非任务型状态，
 * 避免把其他类型 Job 或未发生的任务描述成“等待识别”。
 */
export function materialRecognition(material: Material): MaterialRecognitionView | null {
  if (material.is_deleted) {
    return null
  }
  if (isImageMaterial(material)) {
    return {
      kind: "stored",
      label: "仅保存，不进行智能识别",
      tone: "neutral",
      hint: null,
      pollable: false,
    }
  }
  if (material.parse_status === "pending") {
    return {
      kind: "none",
      label: "等待文件解析",
      tone: "neutral",
      hint: null,
      pollable: false,
    }
  }
  if (material.parse_status === "parse_failed") {
    return {
      kind: "none",
      label: "未开始智能识别",
      tone: "neutral",
      hint: null,
      pollable: false,
    }
  }

  const job = recognitionJob(material)
  if (job !== null) {
    return recognitionForJobStatus(job.status)
  }
  if (material.parse_status === "extraction_failed") {
    return {
      kind: "failed",
      label: "识别失败",
      tone: "danger",
      hint: RECOGNITION_FAILED_HINT,
      pollable: false,
    }
  }
  return {
    kind: "none",
    label: "暂无智能识别任务",
    tone: "neutral",
    hint: null,
    pollable: false,
  }
}

/** 列表中仅对真实 Job 状态展示识别提示；图片/解析失败不追加识别行 */
export function cardRecognition(material: Material): MaterialRecognitionView | null {
  const view = materialRecognition(material)
  if (view === null) {
    return null
  }
  if (
    view.kind === "queued" ||
    view.kind === "running" ||
    view.kind === "succeeded" ||
    view.kind === "failed" ||
    view.kind === "cancelled" ||
    view.kind === "needs_manual"
  ) {
    return view
  }
  return null
}

/** 列表级批量刷新条件：存在未结束的 extract_material 任务才轮询 */
export function shouldPollMaterialList(materials: readonly Material[]): boolean {
  return materials.some((material) => !material.is_deleted && materialRecognition(material)?.pollable === true)
}

/** 上传成功后的即时反馈文案：区分解析失败、图片仅保存与智能识别排队 */
export function materialUploadFeedback(material: Material): string {
  if (isImageMaterial(material)) {
    return "图片已保存（不解析）；材料列表已更新"
  }
  if (material.parse_status === "parse_failed") {
    const normalized = (material.parse_error ?? "").trim().toLowerCase()
    if (normalized === "parse_timeout") {
      return "文件已保存，但解析超时，请稍后重试或检查文件内容与格式。"
    }
    return "文件已保存，但解析失败，请检查文件内容或格式后重试。"
  }
  if (material.parse_status === "pending") {
    return "材料已上传，文件正在等待解析；解析状态以列表为准。"
  }
  const job = recognitionJob(material)
  if (job === null) {
    return "材料已上传并完成解析；可在列表中查看智能识别状态。"
  }
  switch (job.status) {
    case "queued":
      return "文件已解析；智能识别任务已进入等待队列，你也可以直接手动维护房源信息。"
    case "running":
      return "文件已解析；智能识别正在进行中。"
    case "succeeded":
      return "文件已解析；智能识别已完成，可查看候选信息。"
    case "failed":
      return "文件已解析；智能识别未完成，可稍后重新识别或直接手动维护房源信息。"
    case "cancelled":
      return "文件已解析；智能识别任务已取消，可重新识别或直接手动维护房源信息。"
    case "needs_manual":
      return "文件已解析；智能识别需要人工处理，可直接手动维护房源信息。"
  }
}
