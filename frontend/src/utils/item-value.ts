/**
 * 信息项值展示（F12/F13）
 *
 * 只做展示格式化，不改变任何值，也不把 Boolean 转成提交字符串。
 * 契约：值列由 value_type 派生；文本/数值/是否分别读取对应列。
 */
import type { Item, RecheckValueSnapshot } from "../types/api"

type ValueLike = {
  value_text?: string | null
  value_number?: number | null
  value_bool?: boolean | null
  value_unit?: string | null
}

function nonEmptyText(value: string | null | undefined): string | null {
  if (value === null || value === undefined) {
    return null
  }
  const trimmed = value.trim()
  return trimmed === "" ? null : value
}

function unitSuffix(value: ValueLike): string {
  const unit = nonEmptyText(value.value_unit ?? null)
  return unit === null ? "" : ` ${unit}`
}

export function formatValueLike(value: ValueLike): string {
  if (value.value_number !== null && value.value_number !== undefined) {
    return `${value.value_number}${unitSuffix(value)}`
  }
  if (value.value_bool !== null && value.value_bool !== undefined) {
    return value.value_bool ? "是" : "否"
  }
  const text = nonEmptyText(value.value_text ?? null)
  return text === null ? "未填写" : `${text}${unitSuffix(value)}`
}

export function formatItemValue(item: Item): string {
  return formatValueLike(item)
}

export function formatRecheckSnapshot(snapshot: RecheckValueSnapshot | null | undefined): string {
  if (snapshot === null || snapshot === undefined) {
    return "未提供"
  }
  return formatValueLike(snapshot)
}
