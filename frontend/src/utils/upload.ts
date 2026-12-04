/**
 * 材料上传基础工具（批次 1A）
 *
 * 边界：
 *   - 只提供前端可可靠判定的空文件/大小/粘贴文本长度校验；
 *   - 文件格式是否受理由服务端 415 判定，前端不自造格式白名单；
 *   - 不包含上传页面，也不改变现有 apiRequest 的 FormData 处理。
 */

/** 契约：材料 ≤ 20MB（API_CONTRACT_V1 §3.5） */
export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024

/** 契约：粘贴文本 maxLength 20000（OpenAPI MAT-02） */
export const MAX_PASTED_TEXT_LENGTH = 20000

/** 返回可展示错误；合法返回 null */
export function validateMaterialFile(file: File): string | null {
  if (file.size <= 0) {
    return "文件为空，请重新选择"
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return "文件不能超过 20MB"
  }
  return null
}

/** multipart 上传体；Content-Type 由浏览器生成 boundary */
export function buildMaterialFileFormData(file: File): FormData {
  const formData = new FormData()
  formData.append("file", file)
  return formData
}

/** 返回可展示错误；合法返回 null */
export function validatePastedMaterialText(text: string): string | null {
  if (text.trim() === "") {
    return "请输入要保存的文本"
  }
  if (text.length > MAX_PASTED_TEXT_LENGTH) {
    return "文本不能超过 20000 个字符"
  }
  return null
}

/** 粘贴文本请求体（OpenAPI application/json 分支） */
export function buildPastedMaterialBody(
  contentText: string,
  originalFilename?: string | null,
): { content_text: string; original_filename?: string } {
  const body: { content_text: string; original_filename?: string } = { content_text: contentText }
  const filename = originalFilename?.trim() ?? ""
  if (filename !== "") {
    body.original_filename = filename
  }
  return body
}
