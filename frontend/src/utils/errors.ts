/**
 * 统一错误描述（Day 1 基础补齐）
 *
 * 页面不再各自复制 describeError：网络错误与契约错误使用同一套中文文案，
 * 避免同一失败在不同页面出现不同说法。
 */
import { ApiClientError } from "../api/client"

/** 把 ApiClientError / 普通 Error / 未知值统一成可展示文案 */
export function describeApiError(error: unknown): string {
  if (error instanceof ApiClientError) {
    if (error.kind === "network") {
      return "服务暂时不可用，请稍后重试"
    }
    return error.payload.message
  }
  if (error instanceof Error && error.message !== "") {
    return error.message
  }
  return "操作失败，请稍后重试"
}

/** 是否为指定 HTTP 状态（仅契约包络错误） */
export function isHttpStatus(error: unknown, status: number): boolean {
  return error instanceof ApiClientError && error.kind === "http" && error.status === status
}

/** 404：资源不存在（含后端防枚举的 OVERREACH 404） */
export function isNotFoundError(error: unknown): boolean {
  return isHttpStatus(error, 404)
}

/** 422：请求校验失败，details 为字段级问题 */
export function isValidationError(error: unknown): error is ApiClientError {
  return isHttpStatus(error, 422)
}

/** 409：冲突。调用方仍需按 payload.code / 业务场景区分具体冲突，不得统一翻译。 */
export function isConflictError(error: unknown): error is ApiClientError {
  return isHttpStatus(error, 409)
}

/** 409 STATE_ILLEGAL：状态非法（重复删除、已删除修改、非法 confirm 等） */
export function isStateIllegalError(error: unknown): error is ApiClientError {
  return isConflictError(error) && error.payload.code === "STATE_ILLEGAL"
}
