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
  CLAIM_SOURCE_KIND_TEXT,
  CLAIM_TYPE_TEXT,
  ISSUE_STATUS_TEXT,
} from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import AiAuthorizeDialog from "../AiAuthorizeDialog.vue"
import ClaimArchiveDialog from "./ClaimArchiveDialog.vue"
import {
  jobAuthorizationPhase,
  jobPhaseActionLabel,
  jobPhaseActionable,
  jobPhaseHint,
  jobPhaseLabel,
  jobPhasePollable,
  jobPhaseTone,
} from "../../utils/aiStatus"
import { aiRuntimeState, refreshAiStatus } from "../../stores/ai"
import type {
  Claim,
  ClaimDisposeAction,
  ClaimPage,
  Communication,
  Issue,
  Job,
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

const archiveClaim = ref<Claim | null>(null)
const archiveOpen = ref(false)
const archiveDraft = ref("")

let claimsSeq = 0
let issuesSeq = 0

const aiStatus = computed(() => aiRuntimeState.status)
const versionJobs = ref<Job[]>([])
const versionJobsLoading = ref(false)
const versionJobError = ref<string | null>(null)
const authorizeOpen = ref(false)
const authorizing = ref(false)
const authorizeError = ref<string | null>(null)
let versionJobsSeq = 0
let jobPollTimer: ReturnType<typeof setTimeout> | null = null
let jobPollToken = 0

const currentVersionId = computed(() => props.communication?.current_version.id ?? null)

const currentVersionJob = computed<Job | null>(() => {
  const versionId = currentVersionId.value
  if (versionId === null) {
    return null
  }
  const jobs = versionJobs.value
    .filter(
      (job) =>
        job.task_type === "extract_commitments" &&
        job.target_type === "communication_version" &&
        job.target_id === versionId,
    )
    .slice()
    .sort((left, right) => (right.queued_at ?? "").localeCompare(left.queued_at ?? ""))
  return jobs[0] ?? null
})

const extractionPhase = computed(() =>
  jobAuthorizationPhase(currentVersionJob.value, aiStatus.value),
)
const extractionHint = computed(() => {
  if (props.communication === null) {
    return null
  }
  if (currentVersionJob.value === null) {
    return "当前版本没有可授权的提取任务；如需提取，请追加新的沟通版本后再授权。"
  }
  return jobPhaseHint(extractionPhase.value, "communication", currentVersionJob.value, aiStatus.value)
})
const extractionActionable = computed(() =>
  props.communication !== null && jobPhaseActionable(extractionPhase.value, "communication"),
)
const extractionActionLabel = computed(
  () => jobPhaseActionLabel(extractionPhase.value, "communication") ?? "授权提取沟通内容",
)

/** 待处置只统计当前轮；历史轮条目仅供查看 */
const pendingCount = computed(
  () =>
    claims.value.filter(
      (claim) => claim.disposition === "pending" && claim.current_round,
    ).length,
)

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

function canDispose(claim: Claim): boolean {
  return isPending(claim) && claim.current_round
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
    // 本面板展示该沟通的全部轮次；current_round=false 的条目只读。
    const response = await apiRequest<ClaimPage>({
      path: `/communications/${communication.id}/claims`,
      query: { include_history: "true" },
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
  action: Exclude<ClaimDisposeAction, "archive">,
  content: string,
  issueId?: string,
): Promise<void> {
  if (busyClaimId.value !== null) {
    return
  }
  const needsContent = action === "create_issue" || action === "keep"
  if (needsContent && content.trim() === "") {
    actionError.value = "条目内容不能为空"
    return
  }
  busyClaimId.value = claim.id
  actionError.value = null
  try {
    const body: {
      action: Exclude<ClaimDisposeAction, "archive">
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
    if (action === "create_issue") {
      ElMessage.success("已转为问题并关联该条目")
      void loadIssues()
    } else if (action === "link_issue") {
      ElMessage.success("已关联到已有问题")
    } else if (action === "keep") {
      ElMessage.success("已仅保留沟通记录")
    } else {
      ElMessage.success("已忽略此条")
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
    return "保存到房源档案"
  }
  if (action === "create_issue") {
    return "转为待解决问题"
  }
  if (action === "link_issue") {
    return "关联到已有问题"
  }
  if (action === "keep") {
    return "仅保留沟通记录"
  }
  return "忽略此条"
}

function disposeMessage(claim: Claim, action: ClaimDisposeAction): string {
  if (action === "archive") {
    if (claim.claim_type === "commitment") {
      return "会把这条承诺或条件保存成已确认的档案信息；这不代表承诺已经履行，原始摘录仍会保留。请核对后再保存。"
    }
    if (claim.claim_type === "open_question") {
      return "这是一条还不确定的事项；保存到档案只记录对方当时怎么说，不代表事实已经确认。信息不明确时，建议转为问题或仅保留。"
    }
    return "保存后会成为一条已确认的档案信息，不再属于待处理候选；原始摘录仍保留。"
  }
  if (action === "create_issue") {
    return "将以当前内容新建一个跟踪中的问题，并关联该条目。"
  }
  if (action === "keep") {
    return claim.claim_type === "commitment"
      ? "只留在沟通记录里；承诺类内容可以作为“沟通记录中的单方陈述”参与合同核对，但不是已确认事实。"
      : "只留在沟通记录里，这条内容不参与合同核对。"
  }
  return "忽略后会保留忽略结果，这条内容不参与合同核对。"
}

async function requestDispose(claim: Claim, action: ClaimDisposeAction): Promise<void> {
  if (!canDispose(claim) || isInteractionLocked()) {
    return
  }
  if (action === "archive") {
    archiveClaim.value = claim
    archiveDraft.value = contentFor(claim)
    archiveOpen.value = true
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

async function onArchived(updated: Claim): Promise<void> {
  archiveOpen.value = false
  archiveClaim.value = null
  applyClaim(updated)
  await loadClaims()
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

function dispositionLabel(claim: Claim): string {
  switch (claim.disposition) {
    case "archived":
      return "已保存到档案"
    case "issue_created":
      return "已转为问题"
    case "issue_linked":
      return "已关联到问题"
    case "kept":
      return "仅保留沟通记录"
    case "ignored":
      return "已忽略"
    default:
      return "待你处理"
  }
}

function dispositionNote(claim: Claim): string {
  if (claim.disposition === "archived") {
    return "已保存到档案"
  }
  if (claim.disposition === "issue_created") {
    return "已转为问题"
  }
  if (claim.disposition === "issue_linked") {
    return "已关联到问题"
  }
  if (claim.disposition === "kept") {
    return claim.claim_type === "commitment"
      ? "仅保留沟通记录（单方陈述）"
      : "仅保留沟通记录（不参与核对）"
  }
  if (claim.disposition === "ignored") {
    return "已忽略"
  }
  return "待你处理"
}

function stopJobPolling(): void {
  jobPollToken += 1
  if (jobPollTimer !== null) {
    clearTimeout(jobPollTimer)
    jobPollTimer = null
  }
}

function scheduleJobPolling(): void {
  if (jobPollTimer !== null) {
    return
  }
  if (currentVersionJob.value === null || !jobPhasePollable(extractionPhase.value)) {
    return
  }
  const token = jobPollToken
  jobPollTimer = setTimeout(() => {
    jobPollTimer = null
    if (token !== jobPollToken) {
      return
    }
    void loadVersionJobs(true)
  }, 2000)
}

async function loadVersionJobs(silent = false): Promise<void> {
  const versionId = currentVersionId.value
  versionJobsSeq += 1
  const seq = versionJobsSeq
  if (!silent) {
    versionJobsLoading.value = true
  }
  versionJobError.value = null
  if (versionId === null) {
    versionJobs.value = []
    versionJobsLoading.value = false
    stopJobPolling()
    return
  }
  const previousStatus = currentVersionJob.value?.id !== undefined ? currentVersionJob.value.status : null
  try {
    const response = await apiRequest<{ items: Job[] }>({
      path: "/jobs",
      query: { target_type: "communication_version", target_id: versionId },
    })
    if (seq !== versionJobsSeq) {
      return
    }
    if (response.body === null) {
      versionJobError.value = "提取任务状态响应为空，请刷新重试。"
      return
    }
    versionJobs.value = response.body.items
    const nextJob = currentVersionJob.value
    if (
      nextJob !== null &&
      nextJob.status === "succeeded" &&
      previousStatus !== "succeeded"
    ) {
      void loadClaims()
    }
  } catch (err) {
    if (seq === versionJobsSeq) {
      versionJobError.value = silent
        ? "暂时无法刷新提取任务状态，请稍后重试。"
        : describeApiError(err)
    }
  } finally {
    if (seq === versionJobsSeq) {
      versionJobsLoading.value = false
      scheduleJobPolling()
    }
  }
}

function openAuthorize(): void {
  if (!extractionActionable.value || currentVersionJob.value === null) {
    return
  }
  authorizeError.value = null
  authorizeOpen.value = true
  void refreshAiStatus()
}

function closeAuthorize(): void {
  if (authorizing.value) {
    return
  }
  authorizeOpen.value = false
  authorizeError.value = null
}

async function confirmAuthorize(): Promise<void> {
  const job = currentVersionJob.value
  if (authorizing.value || job === null) {
    return
  }
  authorizing.value = true
  authorizeError.value = null
  try {
    await apiRequest({
      method: "POST",
      path: `/jobs/${job.id}/authorize`,
    })
    authorizeOpen.value = false
    await loadVersionJobs()
  } catch (err) {
    authorizeError.value = describeApiError(err)
    await loadVersionJobs(true)
  } finally {
    authorizing.value = false
  }
}

watch(
  [() => props.communication?.id, () => props.communication?.current_version.id],
  () => {
    linkClaimId.value = null
    linkIssueId.value = ""
    actionError.value = null
    stopJobPolling()
    versionJobs.value = []
    versionJobError.value = null
    authorizeOpen.value = false
    authorizeError.value = null
    void loadClaims()
    void loadVersionJobs()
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
  versionJobsSeq += 1
  stopJobPolling()
})
</script>

<template>
  <section class="claims-panel" aria-label="沟通候选条目与处置">
    <header class="section-head">
      <div>
        <h4 class="section-title">AI 整理的沟通候选</h4>
        <p class="section-desc">候选不是已确认事实；只有最新一轮沟通的内容可以处理，历史版本只读。</p>
      </div>
      <div class="section-actions">
        <span class="section-count">待你处理 {{ pendingCount }} / 共 {{ claims.length }}</span>
        <StatusBadge
          v-if="props.communication !== null"
          :text="jobPhaseLabel(extractionPhase, 'communication')"
          :tone="jobPhaseTone(extractionPhase)"
          data-testid="communication-extraction-status"
        />
        <el-button
          v-if="extractionActionable"
          size="small"
          type="primary"
          class="rm-brand-btn"
          :loading="versionJobsLoading || authorizing"
          data-testid="communication-extraction-action"
          @click="openAuthorize"
        >
          {{ extractionActionLabel }}
        </el-button>
        <el-button size="small" :disabled="loading" @click="refreshAll">刷新</el-button>
      </div>
    </header>

    <p
      v-if="extractionHint !== null"
      class="section-desc"
      data-testid="communication-extraction-hint"
    >
      {{ extractionHint }}
      <template v-if="extractionPhase === 'authorized_waiting' && aiStatus?.state === 'worker_unavailable'">
        识别服务暂不可用；请运行 Start.bat 启动识别 Worker。
      </template>
    </p>
    <el-alert
      v-if="versionJobError !== null"
      type="warning"
      :title="versionJobError"
      show-icon
      :closable="false"
    />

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
              :text="dispositionLabel(claim)"
              :tone="claim.disposition === 'pending' ? 'warning' : 'neutral'"
            />
            <StatusBadge :text="versionLabel(claim)" />
            <StatusBadge
              v-if="claim.source_kind !== undefined"
              :text="`来源：${CLAIM_SOURCE_KIND_TEXT[claim.source_kind]}`"
            />
            <StatusBadge
              v-if="!claim.current_round"
              text="历史轮（只读）"
              tone="neutral"
            />
            <StatusBadge
              v-if="claim.available_for_verification"
              text="可用于核对"
              tone="brand"
            />
            <StatusBadge v-if="claim.content_modified" text="内容已修改" tone="warning" />
          </div>
        </header>

        <template v-if="canDispose(claim)">
          <el-input
            v-model="draftContents[claim.id]"
            type="textarea"
            :rows="2"
            placeholder="条目内容（新建问题/入档以当前内容为准）"
          />
          <p class="claim-note">
            原始摘录保留；入档需在弹窗中选择目标信息项与明确值。
          </p>
        </template>
        <p v-else class="claim-content">{{ claimContent(claim) }}</p>

        <p v-if="claim.excerpt && claim.excerpt.trim() !== ''" class="claim-excerpt">
          原文摘录：{{ claim.excerpt }}
        </p>

        <p class="claim-disposition">{{ dispositionNote(claim) }}</p>

        <div v-if="canDispose(claim)" class="claim-actions">
          <el-button
            size="small"
            type="primary"
            class="rm-brand-btn"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'archive')"
          >
            保存到房源档案
          </el-button>
          <el-button
            size="small"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'create_issue')"
          >
            转为待解决问题
          </el-button>
          <el-button
            size="small"
            :disabled="isInteractionLocked() || issuesLoading || issues.length === 0"
            @click="requestDispose(claim, 'link_issue')"
          >
            关联到已有问题
          </el-button>
          <el-button
            size="small"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'keep')"
          >
            仅保留沟通记录
          </el-button>
          <el-button
            size="small"
            text
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'ignore')"
          >
            忽略此条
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
          暂无可关联问题；可以先用“转为待解决问题”创建。
        </p>
      </article>
    </div>

    <p class="claim-footnote">
      选择“仅保留沟通记录”的承诺类内容，会作为沟通中的单方陈述参与合同核对。
    </p>

    <ClaimArchiveDialog
      v-model="archiveOpen"
      :claim="archiveClaim"
      :pid="props.pid"
      :draft-content="archiveDraft"
      @archived="onArchived"
    />

    <AiAuthorizeDialog
      :open="authorizeOpen"
      context="communication"
      :ai-status="aiStatus"
      :job="currentVersionJob"
      :submitting="authorizing"
      :error="authorizeError"
      :status-loading="aiRuntimeState.loading"
      @cancel="closeAuthorize"
      @confirm="confirmAuthorize"
    />
  </section>
</template>

<style scoped>
.claims-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid var(--rm-border-soft);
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
  color: var(--rm-text-strong);
}

.section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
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
  color: var(--rm-text-secondary);
}

.section-loading {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.claim-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.claim-card {
  padding: 10px 12px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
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
  color: var(--rm-text-strong);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.claim-note {
  margin: 4px 0 0;
  font-size: 11px;
  color: var(--rm-text-muted);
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
  color: var(--rm-text-secondary);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.claim-disposition {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.claim-footnote {
  margin: 2px 0 0;
  font-size: 11.5px;
  color: var(--rm-text-muted);
  line-height: 1.6;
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
  color: var(--rm-text-secondary);
}

.link-issue-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
  padding: 8px;
  border: 1px solid var(--rm-primary-border);
  border-radius: var(--rm-radius);
  background: var(--rm-primary-soft);
}

.link-issue-select {
  flex: 1;
  min-width: 160px;
}

.field-error {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-danger);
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
