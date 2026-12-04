/**
 * 材料状态展示（批次 1A / B6）
 *
 * 规则：
 *   - 图片只保存、不解析、不提取、不进入轮询；
 *   - 图片固定展示“已保存（图片不解析）”，不得回落 pending/parsed 等旧语义；
 *   - parse_status=stored/material_type 尚未进入当前 OpenAPI，本模块只用 mime_type 兼容；
 *   - 已删除材料优先显示“已删除”。
 */

import type { Material } from "../types/api"
import { MATERIAL_PARSE_STATUS_TEXT } from "../types/enums"

export const IMAGE_MATERIAL_STATUS_TEXT = "已保存（图片不解析）"

type MaterialStatusLike = Pick<Material, "mime_type" | "parse_status" | "is_deleted">

export function isImageMaterial(material: Pick<Material, "mime_type">): boolean {
  return material.mime_type.trim().toLowerCase().startsWith("image/")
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
  if (isImageMaterial(material)) {
    return "success"
  }
  if (material.parse_status === "parsed") {
    return "success"
  }
  return "warning"
}

/** 图片/已删除材料不提供重新提取入口 */
export function canOfferReextract(material: Pick<Material, "mime_type" | "is_deleted">): boolean {
  return !material.is_deleted && !isImageMaterial(material)
}

/** 图片/已删除材料不轮询 Job；其余仅在 queued/running 时轮询 */
export function shouldPollMaterialJob(material: Material): boolean {
  if (isImageMaterial(material) || material.is_deleted) {
    return false
  }
  const job = material.latest_job
  return job !== undefined && job !== null && (job.status === "queued" || job.status === "running")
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
