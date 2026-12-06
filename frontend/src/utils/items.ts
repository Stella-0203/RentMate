/**
 * 信息项候选值/确认条件（A-04 失效来源确认保护）
 *
 * 正式规则（D-97 / A-01 / A-02）：
 *   - 来源全部失效（source_status=unavailable）的候选值已被按规则清除，不能重新确认入档；
 *   - 候选值为空时不能用“按原值确认”，但允许“修改后确认”填写值（F16 手工录入可为空）；
 *   - 只有 pending 走普通确认；confirmed/recheck 由待复核出口处理。
 *
 * 本模块只做判定与文案，不发起请求；页面守卫与 Mock 守卫使用同一口径。
 */
import type { Item } from "../types/api"

/** 按 value_type 判断是否存在候选值（与 formatItemValue 的“未填写”口径一致） */
export function itemHasCandidateValue(item: Item): boolean {
  if (item.value_type === "number") {
    return item.value_number !== null && item.value_number !== undefined
  }
  if (item.value_type === "boolean") {
    return item.value_bool !== null && item.value_bool !== undefined
  }
  return (item.value_text ?? "").trim() !== ""
}

/**
 * 普通确认前的业务守卫；不满足时返回可直接展示的原因，满足返回 null。
 *
 * @param hasProvidedValue 是否随确认请求提交了用户填写的值（修改后确认）
 */
export function candidateConfirmBlockReason(
  item: Item,
  hasProvidedValue = false,
): string | null {
  if (item.source_status === "unavailable") {
    return "该候选的来源已删除或全部失效，候选值已按删除规则清除，不能确认。"
  }
  if (!hasProvidedValue && !itemHasCandidateValue(item)) {
    return "候选值为空，不能直接确认；请使用“修改后确认”填写值。"
  }
  return null
}
