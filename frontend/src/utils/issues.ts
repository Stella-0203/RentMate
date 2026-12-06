/**
 * F26/F27 问题状态迁移（ENUM_DICTIONARY §9 / API_CONTRACT §2.8 / TC-ISS-01）
 *
 * 正式规则：
 *   - 两种终态（resolved / closed_unresolved）都只能从 tracking 进入；
 *   - resolved 可重新打开为 tracking；
 *   - resolved → closed_unresolved 返回 409 STATE_ILLEGAL，页面不提供该入口；
 *   - 正式文档未定义 closed_unresolved 的重新打开操作（Mock 对任何变更返回 409），
 *     页面不提供该动作，也不把它展示成可恢复状态。
 *
 * 状态变更只改 Issue.status，不确认、不修改任何信息项（关闭 ≠ 解决）。
 */
import type { Issue, IssueStatus } from "../types/api"
import type { ConfirmActionOptions } from "./confirm"

/**
 * 复制 Issue 及其 links/logs 数组。
 *
 * Mock 的 collection.update 会原地 Object.assign 同一个对象；若页面直接持有该引用，
 * 二次 GET 返回的仍是同一对象，ref 赋值不产生新身份，computed 不会重新计算。
 * 页面边界统一复制，保证响应式更新且不与 Mock 内部状态共享引用。
 */
export function cloneIssue(issue: Issue): Issue {
  return {
    ...issue,
    links: (issue.links ?? []).map((link) => ({ ...link })),
    logs: (issue.logs ?? []).map((log) => ({ ...log })),
  }
}

export type IssueStatusTone = "brand" | "success" | "neutral"

export const ISSUE_STATUS_TONE: Record<IssueStatus, IssueStatusTone> = {
  tracking: "brand",
  resolved: "success",
  closed_unresolved: "neutral",
}

export type IssueStatusActionType = "primary" | "success" | "danger"

export interface IssueStatusAction {
  status: IssueStatus
  label: string
  type: IssueStatusActionType
  confirm?: ConfirmActionOptions
}

/** 当前状态允许的迁移动作；空数组表示页面不提供状态操作 */
export function allowedIssueStatusActions(status: IssueStatus): IssueStatusAction[] {
  switch (status) {
    case "tracking":
      return [
        { status: "resolved", label: "标记为已解决", type: "success" },
        {
          status: "closed_unresolved",
          label: "关闭问题（未解决）",
          type: "danger",
          confirm: {
            title: "关闭问题",
            message: "关闭表示不再跟踪，但不代表问题已解决；关闭不会确认或修改任何信息项。",
            confirmText: "关闭问题",
            cancelText: "取消",
          },
        },
      ]
    case "resolved":
      return [{ status: "tracking", label: "重新打开问题", type: "primary" }]
    case "closed_unresolved":
      return []
  }
}

/** 状态说明：在详情页状态区展示，避免把“关闭”误读为“解决” */
export function issueStatusHint(status: IssueStatus): string {
  switch (status) {
    case "tracking":
      return "问题处理完后可标记为已解决，或关闭为未解决；两种终态都不改变信息项状态。"
    case "resolved":
      return "已解决的问题可重新打开继续跟踪；不得直接改为已关闭但未解决。"
    case "closed_unresolved":
      return "关闭不等于解决；该状态不改变任何信息项，页面不提供进一步的状态操作。"
  }
}
