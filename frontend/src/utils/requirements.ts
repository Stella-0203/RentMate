/**
 * 需求展示辅助：把 API 里的 dimension/operator 等技术字段转成普通用户能读懂的自然语言。
 *
 * 只做展示，不改变任何请求/响应字段，也不参与"是否符合"的判断。
 */
import type { Requirement } from "../types/api"

export function isDateText(value: string | null | undefined): boolean {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)
}

export function numberOperatorText(operator: string | null | undefined): string {
  const raw = (operator ?? "").trim().toLowerCase()
  if (raw === "lte" || raw === "<=" || raw === "不超过") {
    return "不超过"
  }
  if (raw === "gte" || raw === ">=" || raw === "不少于") {
    return "不少于"
  }
  if (raw === "eq" || raw === "=" || raw === "等于") {
    return "等于"
  }
  return ""
}

export function dateOperatorText(operator: string | null | undefined): string {
  const raw = (operator ?? "").trim().toLowerCase()
  if (raw === "gte" || raw === ">=" || raw === "不早于") {
    return "不早于"
  }
  if (raw === "eq" || raw === "=" || raw === "就是") {
    return "就是"
  }
  return "不晚于"
}

/** 例：预算 → "不超过 8000 元/月"；入住时间 → "不晚于 2026-12-20"；户型 → "两房" */
export function requirementSummary(requirement: Requirement): string {
  const unit = requirement.unit ? ` ${requirement.unit}` : ""
  if (requirement.value_number !== null && requirement.value_number !== undefined) {
    const prefix = numberOperatorText(requirement.operator)
    return `${prefix ? `${prefix} ` : ""}${requirement.value_number}${unit}`.trim()
  }
  if (
    requirement.value_text !== null &&
    requirement.value_text !== undefined &&
    requirement.value_text !== ""
  ) {
    if (isDateText(requirement.value_text)) {
      return `${dateOperatorText(requirement.operator)} ${requirement.value_text}`
    }
    return requirement.value_text
  }
  return requirement.dimension
}

/** 例：预算 → "月租预算：不超过 8000 元/月"（有具体摘要时带上名称） */
export function requirementSentence(requirement: Requirement): string {
  const summary = requirementSummary(requirement)
  if (summary === "" || summary === requirement.dimension) {
    return requirement.name
  }
  return `${requirement.name}：${summary}`
}
