/**
 * 材料原文预览类型判定（F18）
 *
 * 只根据材料声明的 MIME 与响应 Content-Type/Blob 类型做技术分类：
 *   - text/* 内嵌文本；
 *   - image/* 图片预览；
 *   - application/pdf 内嵌 PDF；
 *   - 其他二进制下载；
 *   - 声明类型与响应类型不一致（Mock 占位文本）时标为 unavailable，
 *     绝不把占位文本当作真实 PDF/Word 原文展示。
 *
 * Mock 通过 x-mock-placeholder 响应头标记示例文件；界面只据此显示徽标，
 * 不改变真实接口契约。
 */

export type MaterialPreviewKind =
  | "text"
  | "image"
  | "pdf"
  | "download"
  | "unavailable"
  | "empty"

export interface MaterialPreviewShape {
  kind: MaterialPreviewKind
  reason: string | null
}

export const MOCK_PLACEHOLDER_HEADER = "x-mock-placeholder"

export function isMockPlaceholder(headers: Record<string, string>): boolean {
  return headers[MOCK_PLACEHOLDER_HEADER] === "1"
}

function normalizeMime(value: string | null | undefined): string {
  return (value ?? "").split(";")[0]?.trim().toLowerCase() ?? ""
}

export function isTextMime(mime: string): boolean {
  return normalizeMime(mime).startsWith("text/")
}

export function isImageMime(mime: string): boolean {
  return normalizeMime(mime).startsWith("image/")
}

export function isPdfMime(mime: string): boolean {
  return normalizeMime(mime) === "application/pdf"
}

export function isWordMime(mime: string): boolean {
  return normalizeMime(mime) ===
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
}

/** 文本类 Mock 占位内容识别（响应头缺失时的兜底） */
export function isMockPlaceholderText(text: string): boolean {
  return text.startsWith("Mock 原文：") && text.includes("Mock 占位内容")
}

/**
 * 分类材料内容。
 *
 * @param materialMime 材料声明的 mime_type
 * @param responseContentType 响应 Content-Type（可空）
 * @param blobType fetch/Mock 返回 Blob 的 type（可空）
 * @param mockPlaceholder 是否由 Mock 标记为示例文件
 */
export function classifyMaterialContent(
  materialMime: string,
  responseContentType: string | null,
  blobType: string | null,
  mockPlaceholder: boolean,
): MaterialPreviewShape {
  const declared = normalizeMime(materialMime)
  const response = normalizeMime(responseContentType ?? blobType ?? "")

  if (isTextMime(declared)) {
    if (response === "" || response.startsWith("text/")) {
      return { kind: "text", reason: null }
    }
    return {
      kind: "unavailable",
      reason: "接口返回的内容类型与材料声明不一致，未作为原文展示。",
    }
  }

  if (isImageMime(declared)) {
    if (response.startsWith("image/")) {
      return { kind: "image", reason: null }
    }
    return {
      kind: "unavailable",
      reason: "接口未返回图片内容，无法预览；请确认后端返回 image/* 文件流。",
    }
  }

  if (isPdfMime(declared)) {
    if (response === "application/pdf") {
      return { kind: "pdf", reason: null }
    }
    if (response === "" || response === "application/octet-stream") {
      return { kind: "download", reason: null }
    }
    return {
      kind: "unavailable",
      reason: "接口返回的内容类型不是 application/pdf，未把占位文本当作 PDF 原文展示。",
    }
  }

  if (isWordMime(declared)) {
    if (response === "" || response === "application/octet-stream" || response === declared) {
      return { kind: "download", reason: null }
    }
    return {
      kind: "unavailable",
      reason: "接口返回的内容类型与 Word 材料声明不一致，未把占位文本当作原文展示。",
    }
  }

  if (mockPlaceholder && response.startsWith("text/")) {
    return {
      kind: "unavailable",
      reason: "Mock 未提供该格式的真实文件流，无法安全预览或下载。",
    }
  }
  if (response === "" || response === "application/octet-stream" || !response.startsWith("text/")) {
    return { kind: "download", reason: null }
  }
  return {
    kind: "unavailable",
    reason: "接口返回的内容类型与材料声明不一致，无法安全预览。",
  }
}
