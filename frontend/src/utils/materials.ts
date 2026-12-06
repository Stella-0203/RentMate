/**
 * 材料状态展示（批次 1A / B6；已对齐最新 OpenAPI）
 *
 * 规则：
 *   - 图片只保存、不解析、不提取、不进入轮询；
 *   - 图片固定展示“已保存（图片不解析）”，不得回落 pending/parsed 等旧语义；
 *   - OpenAPI 已加入 material_type 与 parse_status=stored；mime_type 仍作为兼容兜底；
 *   - 已删除材料优先显示“已删除”。
 */

import type { Material, MaterialType } from "../types/api"
import { MATERIAL_PARSE_STATUS_TEXT } from "../types/enums"

export const IMAGE_MATERIAL_STATUS_TEXT = "已保存（图片不解析）"

type MaterialStatusLike = Pick<Material, "mime_type" | "parse_status" | "is_deleted"> & {
  material_type?: MaterialType
}

export function isImageMaterial(
  material: Pick<Material, "mime_type"> & { material_type?: MaterialType },
): boolean {
  return material.material_type === "image" || material.mime_type.trim().toLowerCase().startsWith("image/")
}

export function materialStatusText(material: MaterialStatusLike): string {
  if (material.is_deleted) {
    return "已删除"
  }
  if (isImageMaterial(material)) {
    return IMAGE_MATERIAL_STATUS_TEXT
  }
  return MATERIAL_PARSE_STATUS_TEXT[material.parse_status]
}

export function materialStatusTone(
  material: MaterialStatusLike,
): "neutral" | "success" | "warning" | "danger" {
  if (material.is_deleted || material.parse_status === "parse_failed" || material.parse_status === "extraction_failed") {
    return "danger"
  }
  if (isImageMaterial(material) || material.parse_status === "parsed" || material.parse_status === "stored") {
    return "success"
  }
  return "warning"
}

/**
 * 可重新提取的材料：已解析（重新提取）或提取失败（修复后重试），且非图片、未删除。
 * 与后端 extract 状态校验一致；parse_failed（解析失败）不在其列。
 */
export function canOfferReextract(
  material: Pick<Material, "mime_type" | "is_deleted" | "parse_status"> & {
    material_type?: MaterialType
  },
): boolean {
  if (material.is_deleted || isImageMaterial(material)) {
    return false
  }
  return material.parse_status === "parsed" || material.parse_status === "extraction_failed"
}

/** 图片/已删除材料不轮询 Job；其余仅在 queued/running 时轮询 */
export function shouldPollMaterialJob(material: Material): boolean {
  if (isImageMaterial(material) || material.is_deleted) {
    return false
  }
  const job = material.latest_job
  return job !== undefined && job !== null && (job.status === "queued" || job.status === "running")
}

/** 面向用户的材料格式，不直接展示 MIME */
export function materialFormatLabel(material: Pick<Material, "mime_type"> & { material_type?: MaterialType }): string {
  if (isImageMaterial(material)) {
    return "图片"
  }
  const mime = material.mime_type.trim().toLowerCase()
  if (mime === "application/pdf") {
    return "PDF"
  }
  if (mime.includes("word") || mime.includes("officedocument.wordprocessingml")) {
    return "Word 文档"
  }
  if (mime.startsWith("text/")) {
    return "文本"
  }
  return "其他文件"
}

export function formatMaterialSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) {
    return "—"
  }
  if (bytes < 1024) {
    return `${bytes} B`
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
