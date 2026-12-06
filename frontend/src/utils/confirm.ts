/**
 * 统一确认弹窗（Day 1 基础补齐）
 *
 * 所有"删除 / 暂搁 / 放弃填写"确认共用一套按钮文案、警告样式与窄屏宽度约束：
 * customStyle 保证 375px 视口下弹窗不溢出（与 D3 工作台弹窗的既有做法一致）。
 */
import { ElMessageBox } from "element-plus"

export interface ConfirmActionOptions {
  title: string
  message: string
  /** 确认按钮文案，默认"确认" */
  confirmText?: string
  /** 取消按钮文案，默认"取消" */
  cancelText?: string
  /** 图标类型，默认 warning */
  type?: "warning" | "info"
}

/** 打开确认弹窗；确认返回 true，取消 / 关闭返回 false（不抛错） */
export async function confirmAction(options: ConfirmActionOptions): Promise<boolean> {
  try {
    await ElMessageBox.confirm(options.message, options.title, {
      confirmButtonText: options.confirmText ?? "确认",
      cancelButtonText: options.cancelText ?? "取消",
      type: options.type ?? "warning",
      customStyle: { maxWidth: "calc(100vw - 32px)" },
    })
    return true
  } catch {
    return false
  }
}
