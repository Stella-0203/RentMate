/**
 * 422 details → 表单项错误（Day 1 基础补齐）
 *
 * Mock 与契约的字段级问题结构为 { field, issue }；页面把 issue 翻译成中文并
 * 挂到对应 el-form-item 的 error 上。字段中文名由调用方提供，避免通用层耦合业务。
 */

/** 服务端 issue 码 → 中文提示 */
export const ISSUE_TEXTS: Record<string, string> = {
  required: "为必填项",
  type: "类型不正确",
  min_length: "长度不足",
  max_length: "长度超出限制",
  invalid: "取值不正确",
  duplicate: "已存在",
  format: "格式不正确",
}

/**
 * 把 422 details 写入 target（键 = 表单 prop）。
 * 非数组、非对象元素与空 field/issue 一律跳过，不抛错——错误提示不能盖过原异常。
 */
export function applyServerFieldErrors(
  details: unknown,
  target: Record<string, string>,
  labels: Record<string, string>,
): void {
  if (!Array.isArray(details)) {
    return
  }
  for (const item of details) {
    if (item === null || typeof item !== "object") {
      continue
    }
    const record = item as Record<string, unknown>
    const field = typeof record.field === "string" ? record.field : ""
    const issue = typeof record.issue === "string" ? record.issue : ""
    if (field === "" || issue === "") {
      continue
    }
    target[field] = `${labels[field] ?? field}${ISSUE_TEXTS[issue] ?? "校验未通过"}`
  }
}

/** 清空字段错误（重新提交或关闭弹窗时调用） */
export function clearFieldErrors(target: Record<string, string>): void {
  for (const key of Object.keys(target)) {
    delete target[key]
  }
}
