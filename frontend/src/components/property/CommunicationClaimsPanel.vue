<script setup lang="ts">
/**
 * F23 沟通候选条目与五档处置
 *
 * 契约：GET /communications/{cid}/claims；POST /claims/{clid}/dispose
 * 五档：archive（写入档案，创建已确认信息项+断言）、create_issue、link_issue、
 *       keep（仅保留）、ignore（忽略）。
 *
 * 业务边界：
 *   - 候选条目不是已确认事实；未处置前不得表述为已落实约定；
 *   - 修改后入档以修改后内容为准，原始 excerpt 保留；
 *   - 终态不可改；相同 action 重复提交按契约幂等返回现状；
 *   - 看房条目 link_issue 由 Mock/后端返回 422（本页只处理沟通条目）。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import {
  describeApiError,
  isConflictError,
  isNotFoundError,
  isValidationError,
} from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import {
  CLAIM_DISPOSITION_TEXT,
  CLAIM_SOURCE_KIND_TEXT,
  CLAIM_TYPE_TEXT,
  ISSUE_STATUS_TEXT,
} from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import type {
  Claim,
  ClaimDisposeAction,
  Communication,
  Issue,
} from "../../types/api"

const props = defineProps<{
  communication: Communication | null
  pid: string
}>()

const claims = ref<Claim[]>([])
const loading = ref(false)
const error = ref<string | null>(null)

const issues = ref<Issue[]>([])
const issuesLoading = ref(false)
const issuesError = ref<string | null>(null)

const draftContents = reactive<Record<string, string>>({})
const busyClaimId = ref<string | null>(null)
const actionError = ref<string | null>(null)

const linkClaimId = ref<string | null>(null)
const linkIssueId = ref("")

let claimsSeq = 0
let issuesSeq = 0

const pendingCount = computed(
  () => claims.value.filter((claim) => claim.disposition === "pending").length,
)

/**
 * B-04 V1.1：沟通 Claim 入档暂停。
 * 正式字段映射与 archive 契约完成前，不允许把沟通原文直接写成 confirmed Item；
 * 已有入档记录仍可查看，其他四档处置（新建问题/关联已有问题/仅保留/忽略）不受影响。
 */
const COMMUNICATION_ARCHIVE_PAUSED = true

const versionById = computed(() => {
  const map = new Map<string, number>()
  const communication = props.communication
  if (communication === null) {
    return map
  }
  for (const version of communication.versions ?? []) {
    map.set(version.id, version.version_no)
  }
  if (!map.has(communication.current_version.id)) {
    map.set(communication.current_version.id, communication.current_version.version_no)
  }
  return map
})

function isPending(claim: Claim): boolean {
  return claim.disposition === "pending"
}

function isBusy(claim: Claim): boolean {
  return busyClaimId.value === claim.id
}

function isInteractionLocked(): boolean {
  return busyClaimId.value !== null
}

function versionLabel(claim: Claim): string {
  if (claim.source_kind === "viewing_observation") {
    return "看房观察"
  }
  if (claim.source_id === undefined) {
    return "来源版本未知"
  }
  const versionNo = versionById.value.get(claim.source_id)
  if (versionNo === undefined) {
    return "历史版本"
  }
  const current = props.communication?.current_version.id === claim.source_id
  return `v${versionNo}${current ? "（当前版本）" : "（历史版本）"}`
}

function claimContent(claim: Claim): string {
  const content = claim.content?.trim() ?? ""
  return content === "" ? claim.excerpt?.trim() ?? "" : content
}

function ensureDraft(claim: Claim): string {
  if (draftContents[claim.id] === undefined) {
    draftContents[claim.id] = claimContent(claim)
  }
  return draftContents[claim.id] ?? ""
}

function contentFor(claim: Claim): string {
  return ensureDraft(claim).trim()
}

function applyClaim(updated: Claim): void {
  // Mock 返回的是内存库同一对象引用；必须克隆并替换数组，否则 computed 不会重算。
  const next = { ...updated }
  claims.value = claims.value.map((claim) => (claim.id === next.id ? next : claim))
  draftContents[next.id] = next.content ?? next.excerpt ?? ""
  if (linkClaimId.value === next.id) {
    linkClaimId.value = null
    linkIssueId.value = ""
  }
}

async function loadClaims(): Promise<void> {
  const communication = props.communication
  if (communication === null) {
    claims.value = []
    return
  }
  claimsSeq += 1
  const seq = claimsSeq
  loading.value = true
  error.value = null
  try {
    const response = await apiRequest<{ items: Claim[] }>({
      path: `/communications/${communication.id}/claims`,
    })
    if (seq !== claimsSeq) {
      return
    }
    if (response.body === null) {
      error.value = "候选条目响应为空，请重试"
      return
    }
    claims.value = response.body.items
    for (const claim of claims.value) {
      draftContents[claim.id] = claim.content ?? claim.excerpt ?? ""
    }
  } catch (err) {
    if (seq === claimsSeq) {
      error.value = describeApiError(err)
    }
  } finally {
    if (seq === claimsSeq) {
      loading.value = false
    }
  }
}

async function loadIssues(): Promise<void> {
  if (props.pid === "") {
    return
  }
  issuesSeq += 1
  const seq = issuesSeq
  issuesLoading.value = true
  issuesError.value = null
  try {
    const response = await apiRequest<{ items: Issue[] }>({
      path: `/properties/${props.pid}/issues`,
    })
    if (seq !== issuesSeq) {
      return
    }
    if (response.body === null) {
      issuesError.value = "问题列表响应为空"
      return
    }
    issues.value = response.body.items
  } catch (err) {
    if (seq === issuesSeq) {
      issuesError.value = describeApiError(err)
    }
  } finally {
    if (seq === issuesSeq) {
      issuesLoading.value = false
    }
  }
}

function refreshAll(): void {
  void loadClaims()
  void loadIssues()
}

async function performDispose(
  claim: Claim,
  action: ClaimDisposeAction,
  content: string,
  issueId?: string,
): Promise<void> {
  if (busyClaimId.value !== null) {
    return
  }
  if (action === "archive" && COMMUNICATION_ARCHIVE_PAUSED) {
    actionError.value = "沟通条目写入档案暂停：等待正式字段映射与 archive 接口支持。"
    return
  }
  const needsContent = action === "archive" || action === "create_issue" || action === "keep"
  if (needsContent && content.trim() === "") {
    actionError.value = "条目内容不能为空"
    return
  }
  busyClaimId.value = claim.id
  actionError.value = null
  try {
    const body: {
      action: ClaimDisposeAction
      content?: string
      issue_id?: string
    } = { action }
    if (needsContent) {
      body.content = content.trim()
    }
    if (action === "link_issue") {
      if (issueId === undefined || issueId === "") {
        actionError.value = "请选择要关联的问题"
        return
      }
      body.issue_id = issueId
    }
    const response = await apiRequest<Claim>({
      method: "POST",
      path: `/claims/${claim.id}/dispose`,
      body,
    })
    if (response.body === null) {
      actionError.value = "处置响应为空，请重试"
      return
    }
    applyClaim(response.body)
    if (action === "archive") {
      ElMessage.success("已写入档案：创建了已确认信息项")
    } else if (action === "create_issue") {
      ElMessage.success("已新建问题并关联该条目")
      void loadIssues()
    } else if (action === "link_issue") {
      ElMessage.success("已关联已有问题")
    } else if (action === "keep") {
      ElMessage.success("已仅保留条目")
    } else {
      ElMessage.success("已忽略条目")
    }
  } catch (err) {
    if (isConflictError(err)) {
      actionError.value = "条目已处置或状态冲突，已刷新候选条目。"
      await loadClaims()
    } else if (isNotFoundError(err)) {
      actionError.value = "条目或问题不存在，已刷新候选条目。"
      await loadClaims()
    } else if (isValidationError(err)) {
      actionError.value = describeApiError(err)
    } else {
      actionError.value = describeApiError(err)
    }
  } finally {
    busyClaimId.value = null
  }
}

function disposeTitle(action: ClaimDisposeAction): string {
  if (action === "archive") {
    return "写入档案"
  }
  if (action === "create_issue") {
    return "新建问题"
  }
  if (action === "link_issue") {
    return "关联已有问题"
  }
  if (action === "keep") {
    return "仅保留"
  }
  return "忽略条目"
}

function disposeMessage(claim: Claim, action: ClaimDisposeAction): string {
  if (action === "archive") {
    if (claim.claim_type === "commitment") {
      return "写入档案将记录该承诺或条件本身（已确认信息项），不代表承诺已经履行或已成为事实；原始摘录仍保留。请核对候选内容后再确认。"
    }
    if (claim.claim_type === "open_question") {
      return "该条目是待确认事项；写入档案只记录当前表述，不代表事实已确认。若信息不明确，建议转为问题或仅保留。原始摘录仍保留。"
    }
    return "写入档案后将创建一条已确认信息项，不再属于待处置候选。原始摘录仍保留。"
  }
  if (action === "create_issue") {
    return "将以当前内容新建一个跟踪中的问题，并关联该条目。"
  }
  if (action === "keep") {
    return claim.claim_type === "commitment"
      ? "仅保留在沟通记录中；该承诺条目可作为“沟通记录中的单方陈述”参与核对，但不是已确认事实。"
      : "仅保留在沟通记录中；该条目类型不参与合同核对。"
  }
  return "忽略后将保留忽略结果；该条目不参与合同核对。"
}

async function requestDispose(claim: Claim, action: ClaimDisposeAction): Promise<void> {
  if (!isPending(claim) || isInteractionLocked()) {
    return
  }
  if (action === "archive" && COMMUNICATION_ARCHIVE_PAUSED) {
    actionError.value = "沟通条目写入档案暂停：等待正式字段映射与 archive 接口支持。"
    return
  }
  if (action === "link_issue") {
    linkClaimId.value = claim.id
    linkIssueId.value = ""
    if (issues.value.length === 0 && !issuesLoading.value) {
      void loadIssues()
    }
    return
  }
  const confirmed = await confirmAction({
    title: disposeTitle(action),
    message: disposeMessage(claim, action),
    confirmText: disposeTitle(action),
  })
  if (!confirmed) {
    return
  }
  await performDispose(claim, action, contentFor(claim))
}

async function confirmLinkIssue(claim: Claim): Promise<void> {
  if (linkIssueId.value === "") {
    actionError.value = "请选择要关联的问题"
    return
  }
  await performDispose(claim, "link_issue", claimContent(claim), linkIssueId.value)
}

function cancelLinkIssue(): void {
  linkClaimId.value = null
  linkIssueId.value = ""
}

function issueLabel(issue: Issue): string {
  return `${issue.title}（${ISSUE_STATUS_TEXT[issue.status]}）`
}

function dispositionNote(claim: Claim): string {
  if (claim.disposition === "archived") {
    return "已入档（已确认信息项）"
  }
  if (claim.disposition === "issue_created") {
    return "已新建问题"
  }
  if (claim.disposition === "issue_linked") {
    return "已关联问题"
  }
  if (claim.disposition === "kept") {
    return claim.claim_type === "commitment"
      ? "仅保留（沟通记录中的单方陈述）"
      : "仅保留（不参与核对）"
  }
  if (claim.disposition === "ignored") {
    return "已忽略"
  }
  return "待处置"
}

watch(
  [() => props.communication?.id, () => props.communication?.current_version.id],
  () => {
    linkClaimId.value = null
    linkIssueId.value = ""
    actionError.value = null
    void loadClaims()
  },
  { immediate: true },
)

watch(
  () => props.pid,
  () => {
    issues.value = []
    void loadIssues()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  claimsSeq += 1
  issuesSeq += 1
})
</script>

<template>
  <section class="claims-panel" aria-label="沟通候选条目与处置">
    <header class="section-head">
      <div>
        <h4 class="section-title">候选承诺与条目</h4>
        <p class="section-desc">
          Agent 提取的候选不是已确认事实；未审核不是已落实约定。沟通条目写入档案已暂停，
          等待正式字段映射与 archive 接口支持。
        </p>
      </div>
      <div class="section-actions">
        <span class="section-count">待处置 {{ pendingCount }} / 共 {{ claims.length }}</span>
        <el-button size="small" :disabled="loading" @click="refreshAll">刷新</el-button>
      </div>
    </header>

    <el-alert
      v-if="COMMUNICATION_ARCHIVE_PAUSED"
      type="info"
      title="沟通条目写入档案暂停"
      show-icon
      :closable="false"
    >
      <p class="archive-paused-note">
        当前接口尚未提供 V1.1 所需的 Claim 结构化候选值与字段映射，沟通原文不能直接写成
        confirmed Item。仍可使用新建问题、关联已有问题、仅保留或忽略；已有入档记录与原文可继续查看。
      </p>
    </el-alert>

    <el-alert
      v-if="actionError !== null"
      type="error"
      :title="actionError"
      show-icon
      :closable="false"
    />
    <el-alert
      v-if="issuesError !== null"
      type="warning"
      :title="`问题列表加载失败，“关联已有问题”暂不可用：${issuesError}`"
      show-icon
      :closable="false"
    />

    <p v-if="loading" class="section-loading">正在加载候选条目…</p>
    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="候选条目加载失败，请重试。"
      @retry="loadClaims"
    />
    <EmptyState
      v-else-if="claims.length === 0"
      title="暂无候选条目"
      description="新沟通或新版本可能需要 Agent 提取；当前没有可处置条目。"
      compact
    />

    <div v-else class="claim-list">
      <article v-for="claim in claims" :key="claim.id" class="claim-card">
        <header class="claim-head">
          <div class="claim-badges">
            <StatusBadge :text="CLAIM_TYPE_TEXT[claim.claim_type]" />
            <StatusBadge
              :text="CLAIM_DISPOSITION_TEXT[claim.disposition]"
              :tone="claim.disposition === 'pending' ? 'warning' : 'neutral'"
            />
            <StatusBadge :text="versionLabel(claim)" />
            <StatusBadge
              v-if="claim.source_kind !== undefined"
              :text="`来源：${CLAIM_SOURCE_KIND_TEXT[claim.source_kind]}`"
            />
            <StatusBadge
              v-if="claim.available_for_verification"
              text="可用于核对"
              tone="brand"
            />
            <StatusBadge v-if="claim.content_modified" text="内容已修改" tone="warning" />
          </div>
        </header>

        <template v-if="isPending(claim)">
          <el-input
            v-model="draftContents[claim.id]"
            type="textarea"
            :rows="2"
            placeholder="条目内容（新建问题以修改后内容为准）"
          />
          <p class="claim-note">
            原始摘录保留；新建问题以当前内容为准。
          </p>
        </template>
        <p v-else class="claim-content">{{ claimContent(claim) }}</p>

        <p v-if="claim.excerpt && claim.excerpt.trim() !== ''" class="claim-excerpt">
          原文摘录：{{ claim.excerpt }}
        </p>

        <p class="claim-disposition">{{ dispositionNote(claim) }}</p>
        <p v-if="claim.resulting_item_id" class="claim-result">
          已入档信息项：<code>{{ claim.resulting_item_id }}</code>
        </p>
        <p v-if="claim.resulting_issue_id" class="claim-result">
          关联问题：<code>{{ claim.resulting_issue_id }}</code>
        </p>

        <div v-if="isPending(claim)" class="claim-actions">
          <el-button
            v-if="!COMMUNICATION_ARCHIVE_PAUSED"
            size="small"
            type="primary"
            class="rm-brand-btn"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'archive')"
          >
            写入档案
          </el-button>
          <el-button
            size="small"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'create_issue')"
          >
            新建问题
          </el-button>
          <el-button
            size="small"
            :disabled="isInteractionLocked() || issuesLoading || issues.length === 0"
            @click="requestDispose(claim, 'link_issue')"
          >
            关联已有问题
          </el-button>
          <el-button
            size="small"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'keep')"
          >
            仅保留
          </el-button>
          <el-button
            size="small"
            text
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'ignore')"
          >
            忽略
          </el-button>
        </div>
        <p v-if="isBusy(claim)" class="claim-busy">正在提交处置…</p>

        <div v-if="linkClaimId === claim.id" class="link-issue-row">
          <el-select
            v-model="linkIssueId"
            class="link-issue-select"
            filterable
            :loading="issuesLoading"
            placeholder="选择已有问题"
          >
            <el-option
              v-for="issue in issues"
              :key="issue.id"
              :label="issueLabel(issue)"
              :value="issue.id"
            />
          </el-select>
          <el-button size="small" @click="cancelLinkIssue">取消</el-button>
          <el-button
            size="small"
            type="primary"
            :disabled="linkIssueId === '' || isInteractionLocked()"
            @click="confirmLinkIssue(claim)"
          >
            确认关联
          </el-button>
        </div>
        <p v-if="linkClaimId === claim.id && issuesError !== null" class="field-error">
          {{ issuesError }}
        </p>
        <p v-if="linkClaimId === claim.id && !issuesLoading && issues.length === 0 && issuesError === null" class="field-error">
          暂无可关联问题；可先用“新建问题”创建。
        </p>
      </article>
    </div>

    <el-alert
      type="info"
      title="仅保留且类型为“承诺”的条目，才以“沟通记录中的单方陈述”身份参与合同核对；未处置、忽略、建/关问题及条件类条目不参与。"
      show-icon
      :closable="false"
    />
  </section>
</template>

<style scoped>
.claims-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid #eef1f5;
}

.section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}

.section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.section-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.section-count {
  font-size: 12px;
  color: #6b7280;
}

.section-loading {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
}

.claim-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.claim-card {
  padding: 10px 12px;
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  background: #ffffff;
}

.claim-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.claim-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.claim-content {
  margin: 8px 0 0;
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.claim-note {
  margin: 4px 0 0;
  font-size: 11px;
  color: #9ca3af;
  line-height: 1.6;
}

.archive-paused-note {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.claim-excerpt {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.claim-disposition {
  margin: 6px 0 0;
  font-size: 12px;
  color: #4b5563;
  line-height: 1.6;
}

.claim-result {
  margin: 4px 0 0;
  font-size: 11px;
  color: #6b7280;
  overflow-wrap: anywhere;
}

.claim-result code {
  font-size: 11px;
}

.claim-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
}

.claim-busy {
  margin: 6px 0 0;
  font-size: 11px;
  color: #6b7280;
}

.link-issue-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
  padding: 8px;
  border: 1px solid #dbeafe;
  border-radius: 4px;
  background: #f8fbff;
}

.link-issue-select {
  flex: 1;
  min-width: 160px;
}

.field-error {
  margin: 6px 0 0;
  font-size: 12px;
  color: #b91c1c;
}

@media (max-width: 768px) {
  .section-head {
    flex-direction: column;
  }

  .section-actions {
    width: 100%;
  }

  .section-actions :deep(.el-button) {
    flex: 1;
  }

  .claim-actions :deep(.el-button) {
    flex: 1 1 45%;
  }

  .link-issue-row {
    align-items: stretch;
    flex-direction: column;
  }

  .link-issue-select {
    width: 100%;
  }
}
</style>
