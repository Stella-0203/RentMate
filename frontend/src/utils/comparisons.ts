/**
 * F09/F10 比较展示辅助（ENUM_DICTIONARY §11 / API_OPENAPI Result）
 *
 * 边界：
 *   - `stale`、`stale_reason`、`info_status`、`match_status` 只渲染接口返回值，
 *     前端不推断过期、不重算匹配结论；
 *   - ENUM_DICTIONARY 未提供 stale_reason 文案，本文件为前端临时展示映射；
 *   - 缺信息（no_info）、待确认（pending）、差异（difference）必须与已确认区分，
 *     不得把 `undetermined` 展示成“不符合”。
 */
import type {
  ComparisonInfoStatus,
  ComparisonMatchStatus,
  StaleReason,
} from "../types/api"

export const STALE_REASON_TEXT: Record<StaleReason, string> = {
  requirement_changed: "需求已变化",
  item_changed: "信息项已变化",
  dimension_changed: "比较维度已变化",
}

export type ComparisonTone = "neutral" | "brand" | "success" | "warning" | "danger"

export function comparisonInfoTone(status: ComparisonInfoStatus): ComparisonTone {
  switch (status) {
    case "confirmed":
      return "success"
    case "pending":
      return "warning"
    case "difference":
      return "danger"
    case "no_info":
      return "neutral"
    case "not_applicable":
      return "neutral"
  }
}

export function comparisonMatchTone(status: ComparisonMatchStatus): ComparisonTone {
  switch (status) {
    case "match":
      return "success"
    case "mismatch":
      return "danger"
    case "undetermined":
      return "warning"
  }
}
