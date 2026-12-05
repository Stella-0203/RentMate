/**
 * RentMate 枚举中文展示文案
 *
 * 文案唯一来源：ENUM_DICTIONARY_V1.md（仓库根目录）
 *   - 规则：API 与数据库统一使用"下划线小写码值"；前端展示使用中文文案；码值不得本地化
 *   - 码值集合以 api.ts 中的字面量联合类型为准（源自 API_OPENAPI_V1.yaml）
 *   - Record<枚举类型, string> 保证键完整：新增/删改枚举值时此处必然编译报错
 *
 * 维护规则：
 *   1. 文案必须与字典逐字一致，不得改写或自造；
 *   2. 字典未提供文案的枚举（AssertionSourceStatus / HistoryEventType /
 *      VerificationTaskStatus / StaleReason）**不建映射**，待字典补充——见 D1-S1 实施报告遗留问题；
 *   3. Error.code 不建映射：前端按 code 分支，展示文案由服务端 message 提供（ERROR_CODE_V1 §1）。
 */

import type {
  AssertionRole,
  AssertionSourceType,
  ChecklistItemSourceType,
  ClaimDisposition,
  ClaimSourceKind,
  ClaimType,
  CommunicationChannel,
  ComparisonDimensionSource,
  ComparisonInfoStatus,
  ComparisonMatchStatus,
  DifferenceResolutionType,
  DifferenceStatus,
  HistoryActor,
  IssueLinkTargetType,
  IssueStatus,
  ItemConfirmStatus,
  ItemSourceStatus,
  ItemValueType,
  JobStatus,
  JobTaskType,
  MaterialOrigin,
  MaterialParseStatus,
  MaterialLinkTargetType,
  PropertyStatus,
  RequirementImportance,
  RequirementKind,
  RequirementStatus,
  UserRole,
  VerificationDisposition,
  VerificationEvidenceRole,
  VerificationItemCode,
  VerificationTextMatch,
} from "./api"

/* ENUM_DICTIONARY §1 会话与账户 */
export const USER_ROLE_TEXT: Record<UserRole, string> = {
  user: "普通用户",
  admin: "管理员",
}

/* ENUM_DICTIONARY §2 计划与需求 */
export const REQUIREMENT_KIND_TEXT: Record<RequirementKind, string> = {
  hard: "硬性条件",
  preference: "偏好",
}

export const REQUIREMENT_STATUS_TEXT: Record<RequirementStatus, string> = {
  active: "生效中",
  shelved: "已暂搁",
  deleted: "已删除",
}

/** 重要度 1/2/3：仅排序展示，不做权重 */
export const REQUIREMENT_IMPORTANCE_TEXT: Record<RequirementImportance, string> = {
  1: "低",
  2: "中",
  3: "高",
}

/* ENUM_DICTIONARY §3 房源 */
export const PROPERTY_STATUS_TEXT: Record<PropertyStatus, string> = {
  to_learn: "待了解",
  considering: "考虑中",
  abandoned: "已放弃",
  signed: "已签约",
}

/* ENUM_DICTIONARY §4 材料 */
export const MATERIAL_ORIGIN_TEXT: Record<MaterialOrigin, string> = {
  upload: "用户上传",
  communication: "沟通附件",
  viewing: "看房附件",
  contract: "合同",
  other: "其他",
}

export const MATERIAL_PARSE_STATUS_TEXT: Record<MaterialParseStatus, string> = {
  pending: "待处理",
  parsed: "已解析",
  parse_failed: "解析失败",
  extraction_failed: "提取失败",
  stored: "已保存（仅保存，不解析）",
}

/* ENUM_DICTIONARY §4 material_link.target_type（仅此六值） */
export const MATERIAL_LINK_TARGET_TYPE_TEXT: Record<MaterialLinkTargetType, string> = {
  property: "房源",
  communication: "沟通记录",
  viewing_record: "看房记录",
  viewing_observation: "看房观察",
  verification_task: "核对任务",
  issue: "问题",
}

/* ENUM_DICTIONARY §5 信息项（三维状态不得合并为单枚举） */
export const ITEM_VALUE_TYPE_TEXT: Record<ItemValueType, string> = {
  text: "文本",
  number: "数值",
  boolean: "是否",
  enum: "枚举",
}

export const ITEM_CONFIRM_STATUS_TEXT: Record<ItemConfirmStatus, string> = {
  pending: "待确认",
  confirmed: "已确认",
  recheck: "待复核",
  excluded: "已排除",
}

export const ITEM_SOURCE_STATUS_TEXT: Record<ItemSourceStatus, string> = {
  available: "来源可用",
  partial_deleted: "部分来源已删除",
  unavailable: "来源不可查证",
}

export const ASSERTION_SOURCE_TYPE_TEXT: Record<AssertionSourceType, string> = {
  material: "材料",
  communication: "沟通",
  viewing_observation: "看房观察",
  manual: "手工",
}

/* ENUM_DICTIONARY §5/§6 历史 */
export const HISTORY_ACTOR_TEXT: Record<HistoryActor, string> = {
  user: "用户",
  system: "系统",
  agent: "代理",
}

/* ENUM_DICTIONARY §6 差异 */
export const DIFFERENCE_STATUS_TEXT: Record<DifferenceStatus, string> = {
  open: "待处理",
  resolved: "已处理",
}

export const DIFFERENCE_RESOLUTION_TYPE_TEXT: Record<DifferenceResolutionType, string> = {
  keep_baseline: "维持原值",
  adopt_new: "采用新值",
  split_conditions: "拆成多条件",
}

export const ASSERTION_ROLE_TEXT: Record<AssertionRole, string> = {
  baseline: "原确认值来源",
  challenger: "新来源",
  additional: "补充来源",
}

/* ENUM_DICTIONARY §8 看房与沟通 */
export const CHECKLIST_ITEM_SOURCE_TYPE_TEXT: Record<ChecklistItemSourceType, string> = {
  requirement: "需求",
  confirmed_item: "已确认档案信息",
  pending_item: "待确认事项",
  difference_item: "存在差异项",
}

export const CLAIM_TYPE_TEXT: Record<ClaimType, string> = {
  condition: "条件",
  commitment: "承诺",
  open_question: "待确认事项",
}

export const CLAIM_DISPOSITION_TEXT: Record<ClaimDisposition, string> = {
  pending: "待处置",
  archived: "已入档",
  issue_created: "已建问题",
  issue_linked: "已关联问题",
  kept: "仅保留",
  ignored: "已忽略",
}

export const CLAIM_SOURCE_KIND_TEXT: Record<ClaimSourceKind, string> = {
  communication: "沟通",
  viewing_observation: "看房观察",
}

export const COMMUNICATION_CHANNEL_TEXT: Record<CommunicationChannel, string> = {
  wechat: "微信",
  phone: "电话",
  offline: "线下",
  other: "其他",
}

/* ENUM_DICTIONARY §9 问题 */
export const ISSUE_STATUS_TEXT: Record<IssueStatus, string> = {
  tracking: "跟踪中",
  resolved: "已解决",
  closed_unresolved: "已关闭但未解决",
}

export const ISSUE_LINK_TARGET_TYPE_TEXT: Record<IssueLinkTargetType, string> = {
  information_item: "信息项",
  material: "材料",
  viewing_record: "看房记录",
  extracted_claim: "提取条目",
  verification_item: "核对项",
}

/* ENUM_DICTIONARY §10 合同核对 */
export const VERIFICATION_ITEM_CODE_TEXT: Record<VerificationItemCode, string> = {
  rent: "租金",
  deposit: "押金",
  payment_cycle: "付款周期",
  other_fees: "其他费用",
  lease_term: "租期",
  handover: "交付条件",
  repair: "维修责任",
  usage_limit: "使用限制",
  early_exit: "退租条件",
  deposit_refund: "押金退还",
}

export const VERIFICATION_TEXT_MATCH_TEXT: Record<VerificationTextMatch, string> = {
  match: "字面一致",
  mismatch: "字面不一致",
  undetermined: "无法对照",
}

export const VERIFICATION_DISPOSITION_TEXT: Record<VerificationDisposition, string> = {
  pending: "待处置",
  accepted: "已接受",
  modified: "已修改",
  ignored: "已忽略",
}

export const VERIFICATION_EVIDENCE_ROLE_TEXT: Record<VerificationEvidenceRole, string> = {
  archive: "档案有效信息",
  communication_claim: "沟通记录中的单方陈述",
}

/* ENUM_DICTIONARY §11 比较 */
export const COMPARISON_DIMENSION_SOURCE_TEXT: Record<ComparisonDimensionSource, string> = {
  default: "系统默认",
  custom: "用户自定义",
}

export const COMPARISON_INFO_STATUS_TEXT: Record<ComparisonInfoStatus, string> = {
  confirmed: "已确认",
  pending: "待确认",
  no_info: "暂无信息",
  difference: "存在差异",
  not_applicable: "不适用",
}

export const COMPARISON_MATCH_STATUS_TEXT: Record<ComparisonMatchStatus, string> = {
  match: "符合",
  mismatch: "不符合",
  undetermined: "待判断",
}

/* ENUM_DICTIONARY §12 Agent 任务 */
export const JOB_TASK_TYPE_TEXT: Record<JobTaskType, string> = {
  extract_material: "材料信息提取",
  extract_commitments: "沟通承诺提取",
  organize_observation: "看房观察整理",
  extract_contract_items: "合同十项检索",
  summarize_comparison: "比较摘要",
  cleanup_material_file: "清理材料文件",
  suggest_issues: "问题建议",
}

export const JOB_STATUS_TEXT: Record<JobStatus, string> = {
  queued: "排队中",
  running: "执行中",
  succeeded: "已成功",
  failed: "已失败",
  needs_manual: "需人工处理",
  cancelled: "已取消",
}
