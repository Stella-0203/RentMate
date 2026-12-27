<script setup lang="ts">
/**
 * F21 观察整理与当前轮候选条目处置
 *
 * 整理：POST /viewings/{vid}/organize（携带 Idempotency-Key），随后轮询 GET /jobs/{id}。
 * 候选：GET /viewings/{vid}/claims（只返回本次看房观察产生的条目）。
 * 处置：POST /claims/{clid}/dispose，当前轮只开放三种动作：
 *   - archive    写入档案：直接创建已确认信息项，不经过 F13 待确认区；
 *   - create_issue 转为问题：新建问题并以该条目为依据；
 *   - keep       仅保留：保留候选、不进入档案，明确其未确认性质。
 * 不提供 link_issue / ignore。历史轮次只读：仍可查看候选，但不能整理观察或执行
 * 三种处置；历史处置结果不可修改（B-05-2）。
 * 三种处置都不删除原始看房观察，也不把处置结果伪装成观察原文。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isConflictError, isNotFoundError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import {
  CLAIM_SOURCE_KIND_TEXT,
  CLAIM_TYPE_TEXT,
  JOB_STATUS_TEXT,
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
  Job,
  JobAuthorizationResult,
  Viewing,
} from "../../types/api"

const props = withDefaults(
  defineProps<{
    viewing: Viewing | null
    pid: string
    /** 历史轮次只读：允许查看候选，不允许整理或处置 */
    readOnly?: boolean
  }>(),
  { readOnly: false },
)

const claims = ref<Claim[]>([])
const loading = ref(false)
const error = ref<string | null>(null)

const organizeBusy = ref(false)
const organizeMessage = ref<string | null>(null)
const organizeError = ref<string | null>(null)
const viewingJobs = ref<Job[]>([])
const viewingJobsLoading = ref(false)
const viewingJobError = ref<string | null>(null)
const authorizeOpen = ref(false)
const authorizing = ref(false)
const authorizeError = ref<string | null>(null)
const aiStatus = computed(() => aiRuntimeState.status)

const busyClaimId = ref<string | null>(null)
const busyAction = ref<ClaimDisposeAction | null>(null)
const actionError = ref<string | null>(null)

const archiveClaim = ref<Claim | null>(null)
const archiveOpen = ref(false)
const archiveDraft = ref("")

const F21_DISPOSE_ACTIONS: readonly ClaimDisposeAction[] = ["archive", "create_issue", "keep"]

const pendingCount = computed(
  () =>
    claims.value.filter(
      (claim) => claim.disposition === "pending" && claim.current_round && !props.readOnly,
    ).length,
)

const unorganizedCount = computed(() => {
  const claimSourceIds = new Set(
    claims.value
      .map((claim) => claim.source_id)
      .filter((sourceId): sourceId is string => sourceId !== undefined),
  )
  return (props.viewing?.observations ?? []).filter(
    (observation) => !claimSourceIds.has(observation.id),
  ).length
})

let claimsSeq = 0
let jobsSeq = 0
let pollToken = 0
let pollTimer: ReturnType<typeof setTimeout> | null = null

const POLL_INITIAL_MS = 1000
const POLL_MAX_MS = 15000
const POLL_DEADLINE_MS = 120000

let pollStart = 0
let pollDelay = POLL_INITIAL_MS
const pendingOrganizeKeys = new Map<string, string>()

const currentOrganizeJob = computed<Job | null>(() => {
  const viewingId = props.viewing?.id
  if (viewingId === undefined) {
    return null
  }
  const jobs = viewingJobs.value
    .filter(
      (job) =>
        job.task_type === "organize_observation" &&
        job.target_type === "viewing_record" &&
        job.target_id === viewingId,
    )
    .slice()
    .sort((left, right) => (right.queued_at ?? "").localeCompare(left.queued_at ?? ""))
  return jobs[0] ?? null
})

const organizePhase = computed(() =>
  jobAuthorizationPhase(currentOrganizeJob.value, aiStatus.value),
)

const organizePhaseHint = computed(() =>
  jobPhaseHint(organizePhase.value, "viewing", currentOrganizeJob.value, aiStatus.value),
)

const organizeActionable = computed(() => {
  if (props.readOnly || props.viewing === null) {
    return false
  }
  if ((props.viewing.observations ?? []).length === 0) {
    return false
  }
  return jobPhaseActionable(organizePhase.value, "viewing")
})

const organizeActionLabel = computed(
  () => jobPhaseActionLabel(organizePhase.value, "viewing") ?? "整理观察",
)

const organizeStatusHint = computed(() => {
  if (props.readOnly) {
    return null
  }
  let hint = organizePhaseHint.value
  if (organizePhase.value === "authorized_waiting" && aiStatus.value?.state === "worker_unavailable") {
    hint = "已授权，但识别服务暂不可用；请运行 Start.bat 启动识别 Worker。"
  }
  return hint
})

function stopPolling(): void {
  pollToken += 1
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

async function loadClaims(viewingId: string): Promise<void> {
  claimsSeq += 1
  const seq = claimsSeq
  loading.value = true
  error.value = null
  try {
    // 展示该看房的全部轮次；current_round=false 的条目只读。
    const response = await apiRequest<ClaimPage>({
      path: `/viewings/${viewingId}/claims`,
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

function refreshClaims(): void {
  const viewing = props.viewing
  if (viewing !== null) {
    void loadClaims(viewing.id)
  }
}

function scheduleOrganizePoll(jobId: string, viewingId: string, token: number): void {
  if (token !== pollToken || props.viewing?.id !== viewingId) {
    return
  }
  if (Date.now() >= pollStart + POLL_DEADLINE_MS) {
    organizeMessage.value = "整理仍在等待或处理中，可稍后刷新候选查看结果。"
    return
  }
  pollTimer = setTimeout(() => {
    pollTimer = null
    void pollOrganizeJob(jobId, viewingId, token)
  }, Math.min(POLL_MAX_MS, pollDelay))
  pollDelay = Math.min(POLL_MAX_MS, Math.round(pollDelay * 1.5))
}

async function pollOrganizeJob(jobId: string, viewingId: string, token: number): Promise<void> {
  if (token !== pollToken || props.viewing?.id !== viewingId) {
    return
  }
  try {
    const response = await apiRequest<Job>({ path: `/jobs/${jobId}` })
    if (token !== pollToken || props.viewing?.id !== viewingId) {
      return
    }
    const job = response.body
    if (job === null) {
      organizeError.value = "整理任务响应为空，请稍后刷新候选"
      return
    }
    viewingJobs.value = [
      job,
      ...viewingJobs.value.filter((candidate) => candidate.id !== job.id),
    ]
    if (job.status === "queued") {
      if (job.authorized !== true) {
        organizeMessage.value = "任务尚未授权，请点击授权整理观察并确认。"
        return
      }
      organizeMessage.value = "已授权，等待整理…"
      scheduleOrganizePoll(jobId, viewingId, token)
      return
    }
    if (job.status === "running") {
      organizeMessage.value = "正在整理…"
      scheduleOrganizePoll(jobId, viewingId, token)
      return
    }
    if (job.status === "succeeded") {
      organizeMessage.value = "整理完成，候选条目已更新"
      await loadClaims(viewingId)
      void loadViewingJobs(true)
      return
    }
    const phase = jobAuthorizationPhase(job, aiStatus.value)
    organizeError.value =
      jobPhaseHint(phase, "viewing", job, aiStatus.value) ??
      `整理任务${JOB_STATUS_TEXT[job.status]}，请稍后重试`
    void loadViewingJobs(true)
  } catch (err) {
    if (token === pollToken) {
      organizeError.value = describeApiError(err)
    }
  }
}

function startOrganizePolling(job: Job, viewingId: string): void {
  if (!jobPhasePollable(jobAuthorizationPhase(job, aiStatus.value))) {
    return
  }
  if (pollTimer !== null) {
    return
  }
  pollToken += 1
  const token = pollToken
  pollStart = Date.now()
  pollDelay = POLL_INITIAL_MS
  organizeMessage.value =
    job.status === "running"
      ? "正在整理…"
      : job.authorized === true
        ? "已授权，等待整理…"
        : "等待授权，请点击授权整理观察并确认。"
  pollTimer = setTimeout(() => {
    pollTimer = null
    void pollOrganizeJob(job.id, viewingId, token)
  }, POLL_INITIAL_MS)
}

async function loadViewingJobs(silent = false): Promise<void> {
  const viewingId = props.viewing?.id
  jobsSeq += 1
  const seq = jobsSeq
  if (!silent) {
    viewingJobsLoading.value = true
  }
  viewingJobError.value = null
  if (viewingId === undefined) {
    viewingJobs.value = []
    viewingJobsLoading.value = false
    return
  }
  try {
    const response = await apiRequest<{ items: Job[] }>({
      path: "/jobs",
      query: { target_type: "viewing_record", target_id: viewingId },
    })
    if (seq !== jobsSeq || props.viewing?.id !== viewingId) {
      return
    }
    if (response.body === null) {
      viewingJobError.value = "整理任务状态响应为空，请刷新重试。"
      return
    }
    viewingJobs.value = response.body.items
    const latest = currentOrganizeJob.value
    if (latest !== null && jobPhasePollable(jobAuthorizationPhase(latest, aiStatus.value))) {
      startOrganizePolling(latest, viewingId)
    }
  } catch (err) {
    if (seq === jobsSeq) {
      viewingJobError.value = silent
        ? "暂时无法刷新整理任务状态，请稍后重试。"
        : describeApiError(err)
    }
  } finally {
    if (seq === jobsSeq) {
      viewingJobsLoading.value = false
    }
  }
}

function openOrganizeDialog(): void {
  if (props.readOnly) {
    organizeError.value = "历史轮次只读，不能整理观察；请开始新的看房记录。"
    return
  }
  const viewing = props.viewing
  if (viewing === null) {
    return
  }
  if ((viewing.observations ?? []).length === 0) {
    organizeError.value = "暂无观察，先追加观察后再整理"
    return
  }
  if (!organizeActionable.value || organizeBusy.value) {
    return
  }
  organizeError.value = null
  authorizeError.value = null
  authorizeOpen.value = true
  void refreshAiStatus()
}

function closeOrganizeDialog(): void {
  if (authorizing.value) {
    return
  }
  authorizeOpen.value = false
  authorizeError.value = null
}

async function confirmOrganize(): Promise<void> {
  const viewing = props.viewing
  if (viewing === null || authorizing.value || organizeBusy.value) {
    return
  }
  authorizing.value = true
  organizeBusy.value = true
  authorizeError.value = null
  organizeError.value = null
  try {
    const latest = currentOrganizeJob.value
    const latestPhase = organizePhase.value
    let jobId = ""
    if (
      latest !== null &&
      latest.status === "queued" &&
      (latestPhase === "unauthorized" || latestPhase === "stale")
    ) {
      jobId = latest.id
    } else {
      let idempotencyKey = pendingOrganizeKeys.get(viewing.id)
      if (idempotencyKey === undefined) {
        idempotencyKey = crypto.randomUUID()
        pendingOrganizeKeys.set(viewing.id, idempotencyKey)
      }
      const response = await apiRequest<{ job_id: string; replayed: boolean }>({
        method: "POST",
        path: `/viewings/${viewing.id}/organize`,
        headers: { "Idempotency-Key": idempotencyKey },
      })
      if (response.body === null) {
        throw new Error("整理任务响应为空，请重试")
      }
      jobId = response.body.job_id
      pendingOrganizeKeys.delete(viewing.id)
    }
    await apiRequest<JobAuthorizationResult>({
      method: "POST",
      path: `/jobs/${jobId}/authorize`,
    })
    authorizeOpen.value = false
    authorizeError.value = null
    organizeMessage.value = "已授权，等待整理…"
    await loadViewingJobs(true)
  } catch (err) {
    authorizeError.value = describeApiError(err)
    await loadViewingJobs(true)
  } finally {
    authorizing.value = false
    organizeBusy.value = false
  }
}

/* ---------------------------------------------------------------------------
 * 当前轮三种处置（archive / create_issue / keep）
 * ------------------------------------------------------------------------- */

function isPending(claim: Claim): boolean {
  return claim.disposition === "pending"
}

function canDispose(claim: Claim): boolean {
  return isPending(claim) && claim.current_round && !props.readOnly
}

function isInteractionLocked(): boolean {
  return busyClaimId.value !== null
}

function claimContent(claim: Claim): string {
  const content = claim.content?.trim() ?? ""
  if (content !== "") {
    return content
  }
  return claim.excerpt?.trim() ?? "（无内容）"
}

function claimSourceText(claim: Claim): string {
  if (claim.source_kind === undefined) {
    return ""
  }
  return CLAIM_SOURCE_KIND_TEXT[claim.source_kind]
}

function applyClaim(updated: Claim): void {
  // Mock 返回内存库同一对象引用；必须克隆并替换数组，否则列表不会重算。
  const next = { ...updated }
  claims.value = claims.value.map((claim) => (claim.id === next.id ? next : claim))
}

function disposeTitle(action: ClaimDisposeAction): string {
  if (action === "archive") {
    return "保存到房源档案"
  }
  if (action === "create_issue") {
    return "转为待解决问题"
  }
  return "仅保留观察记录"
}

function disposeMessage(action: ClaimDisposeAction): string {
  if (action === "archive") {
    return "会直接写进房源档案并成为已确认信息，不经过待确认区；原始观察仍保留。"
  }
  if (action === "create_issue") {
    return "会新建一个“跟踪中”的问题，并把这条观察作为问题依据；原始观察仍保留。"
  }
  return "这条内容只留在看房记录里，不进入档案，也不建问题；原始观察仍保留。"
}

function disposeSuccessMessage(action: ClaimDisposeAction): string {
  if (action === "archive") {
    return "已保存到房源档案，原始观察仍保留"
  }
  if (action === "create_issue") {
    return "已转为待解决问题，并关联了这条观察"
  }
  return "已仅保留观察记录，没有写入档案"
}

function dispositionLabel(claim: Claim): string {
  switch (claim.disposition) {
    case "archived":
      return "已保存到档案"
    case "issue_created":
      return "已转为问题"
    case "issue_linked":
      return "已关联问题"
    case "kept":
      return "仅保留观察"
    case "ignored":
      return "已忽略"
    default:
      return "待你处理"
  }
}

function dispositionNote(claim: Claim): string {
  if (claim.disposition === "archived") {
    return "已保存到房源档案，原始观察仍保留。"
  }
  if (claim.disposition === "issue_created") {
    return "已转为待解决问题，并保留这条观察作为依据。"
  }
  if (claim.disposition === "kept") {
    return "仅保留观察记录：没有写入档案，也不是已确认事实。"
  }
  if (claim.disposition === "issue_linked") {
    return "已关联到已有问题（历史处置）。"
  }
  if (claim.disposition === "ignored") {
    return "已忽略（历史处置）。"
  }
  return "待你处理：处理前不是已确认事实。"
}

async function performDispose(
  claim: Claim,
  action: Exclude<ClaimDisposeAction, "archive">,
): Promise<void> {
  if (busyClaimId.value !== null) {
    return
  }
  busyClaimId.value = claim.id
  busyAction.value = action
  actionError.value = null
  try {
    const response = await apiRequest<Claim>({
      method: "POST",
      path: `/claims/${claim.id}/dispose`,
      body: { action },
    })
    if (response.body === null) {
      actionError.value = "处置响应为空，请重试"
      return
    }
    applyClaim(response.body)
    ElMessage.success(disposeSuccessMessage(action))
    // 处置成功后以服务端为准刷新候选状态（含 resulting_item_id / resulting_issue_id）
    const viewing = props.viewing
    if (viewing !== null) {
      await loadClaims(viewing.id)
    }
  } catch (err) {
    if (isConflictError(err)) {
      actionError.value = "条目已处置或状态冲突，已刷新候选条目。"
      const viewing = props.viewing
      if (viewing !== null) {
        await loadClaims(viewing.id)
      }
    } else if (isNotFoundError(err)) {
      actionError.value = "条目不存在或不可访问，已刷新候选条目。"
      const viewing = props.viewing
      if (viewing !== null) {
        await loadClaims(viewing.id)
      }
    } else {
      actionError.value = describeApiError(err)
    }
  } finally {
    busyClaimId.value = null
    busyAction.value = null
  }
}

async function requestDispose(claim: Claim, action: ClaimDisposeAction): Promise<void> {
  if (!canDispose(claim) || isInteractionLocked() || !F21_DISPOSE_ACTIONS.includes(action)) {
    return
  }
  if (action === "archive") {
    archiveClaim.value = claim
    archiveDraft.value = claimContent(claim)
    archiveOpen.value = true
    return
  }
  const confirmed = await confirmAction({
    title: disposeTitle(action),
    message: disposeMessage(action),
    confirmText: disposeTitle(action),
  })
  if (!confirmed) {
    return
  }
  await performDispose(claim, action)
}

async function onArchived(updated: Claim): Promise<void> {
  archiveOpen.value = false
  archiveClaim.value = null
  applyClaim(updated)
  const viewing = props.viewing
  if (viewing !== null) {
    await loadClaims(viewing.id)
  }
}

watch(
  () => props.viewing?.id,
  (viewingId) => {
    stopPolling()
    claims.value = []
    viewingJobs.value = []
    viewingJobError.value = null
    error.value = null
    organizeMessage.value = null
    organizeError.value = null
    authorizeOpen.value = false
    authorizeError.value = null
    actionError.value = null
    busyClaimId.value = null
    busyAction.value = null
    pendingOrganizeKeys.clear()
    if (viewingId !== undefined) {
      void loadClaims(viewingId)
      void loadViewingJobs()
    }
  },
  { immediate: true },
)

watch(
  () => (props.viewing?.observations ?? []).length,
  (count, previous) => {
    if (previous !== undefined && count !== previous) {
      // 新增/删除观察后，旧的“整理完成”提示不再代表当前观察集合
      organizeMessage.value = null
      organizeError.value = null
      pendingOrganizeKeys.clear()
      if (props.viewing !== undefined) {
        void loadViewingJobs(true)
      }
    }
  },
)

onBeforeUnmount(() => {
  claimsSeq += 1
  jobsSeq += 1
  stopPolling()
})
</script>

<template>
  <section class="claims-panel" aria-label="观察整理与候选条目">
    <header class="section-head">
      <div>
        <h4 class="section-title">AI 整理的观察候选</h4>
        <p v-if="!props.readOnly" class="section-desc">
          整理观察只会生成下方候选，不会自动修改房源档案；你确认后才生效。
        </p>
      </div>
      <div class="section-actions">
        <span class="section-count">待你处理 {{ pendingCount }} / 共 {{ claims.length }}</span>
        <StatusBadge
          v-if="!props.readOnly && props.viewing !== null"
          :text="jobPhaseLabel(organizePhase, 'viewing')"
          :tone="jobPhaseTone(organizePhase)"
          data-testid="viewing-organize-status"
        />
        <el-button size="small" :disabled="loading" @click="refreshClaims">刷新候选</el-button>
        <el-button
          v-if="!props.readOnly"
          size="small"
          type="primary"
          class="rm-brand-btn"
          :loading="organizeBusy || authorizing || viewingJobsLoading"
          :disabled="
            props.readOnly ||
            props.viewing === null ||
            (props.viewing.observations ?? []).length === 0 ||
            !organizeActionable
          "
          data-testid="viewing-organize-action"
          @click="openOrganizeDialog"
        >
          {{ organizeActionLabel }}
        </el-button>
      </div>
    </header>

    <ol v-if="!props.readOnly" class="flow-steps">
      <li><strong>记录现场情况</strong>：在上方追加文字观察。</li>
      <li><strong>AI 整理</strong>：点“整理观察”并确认授权，结果只生成下方候选。</li>
      <li><strong>你确认处理</strong>：保存到档案、转为问题，或仅保留观察。</li>
    </ol>

    <p v-if="organizeMessage !== null" class="organize-status">{{ organizeMessage }}</p>
    <p
      v-if="organizeStatusHint !== null"
      class="organize-status"
      data-testid="viewing-organize-hint"
    >
      {{ organizeStatusHint }}
    </p>
    <el-alert
      v-if="viewingJobError !== null"
      type="warning"
      :title="viewingJobError"
      show-icon
      :closable="false"
    />
    <p
      v-if="!props.readOnly && !loading && error === null && unorganizedCount > 0"
      class="organize-status"
    >
      还有 {{ unorganizedCount }} 条观察未整理。
    </p>
    <el-alert
      v-if="organizeError !== null"
      type="error"
      :title="organizeError"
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

    <p v-if="loading" class="section-loading">正在加载候选条目…</p>
    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="候选条目加载失败，请重试。"
      @retry="refreshClaims"
    />
    <EmptyState
      v-else-if="claims.length === 0"
      title="暂无候选条目"
      :description="
        (props.viewing?.observations ?? []).length === 0
          ? '先追加文字观察，再点“整理观察”生成候选。'
          : '观察尚未整理，或整理没有产生候选。'
      "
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
            <StatusBadge
              v-if="claim.source_kind !== undefined"
              :text="`来源：${claimSourceText(claim)}`"
            />
            <StatusBadge
              v-if="!claim.current_round"
              text="历史轮（只读）"
              tone="neutral"
            />
            <StatusBadge
              v-if="claim.available_for_verification"
              text="可参与合同核对"
              tone="brand"
            />
            <StatusBadge v-if="claim.content_modified" text="内容已修改" tone="warning" />
          </div>
        </header>
        <p class="claim-content">{{ claimContent(claim) }}</p>
        <p
          v-if="claim.excerpt && claim.excerpt.trim() !== '' && claim.excerpt.trim() !== claimContent(claim).trim()"
          class="claim-excerpt"
        >
          原文摘录：{{ claim.excerpt }}
        </p>

        <p v-if="!isPending(claim)" class="claim-disposition">{{ dispositionNote(claim) }}</p>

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
            :loading="busyClaimId === claim.id && busyAction === 'create_issue'"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'create_issue')"
          >
            转为待解决问题
          </el-button>
          <el-button
            size="small"
            :loading="busyClaimId === claim.id && busyAction === 'keep'"
            :disabled="isInteractionLocked()"
            @click="requestDispose(claim, 'keep')"
          >
            仅保留观察记录
          </el-button>
        </div>
        <p v-if="canDispose(claim)" class="claim-action-hint">
          不确定的内容建议先“转为待解决问题”或“仅保留观察记录”；保存到档案会直接成为已确认信息。
        </p>
        <p v-if="busyClaimId === claim.id" class="claim-busy">正在提交处置…</p>
      </article>
    </div>

    <ClaimArchiveDialog
      v-model="archiveOpen"
      :claim="archiveClaim"
      :pid="props.pid"
      :draft-content="archiveDraft"
      @archived="onArchived"
    />

    <AiAuthorizeDialog
      :open="authorizeOpen"
      context="viewing"
      :ai-status="aiStatus"
      :job="currentOrganizeJob"
      :submitting="authorizing"
      :error="authorizeError"
      :status-loading="aiRuntimeState.loading"
      @cancel="closeOrganizeDialog"
      @confirm="confirmOrganize"
    />
  </section>
</template>

<style scoped>
.claims-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--rm-border-soft);
}

.section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.section-desc {
  margin: 3px 0 0;
  font-size: 11.5px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
}

.section-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.section-count {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.organize-status {
  margin: 0;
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
  gap: 5px;
}

.claim-card {
  padding: 7px 9px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.claim-badges {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.claim-content {
  margin: 5px 0 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.claim-excerpt {
  margin: 3px 0 0;
  font-size: 11.5px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.claim-disposition {
  margin: 3px 0 0;
  font-size: 11.5px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
}

.claim-actions {
  display: flex;
  align-items: center;
  gap: 3px;
  flex-wrap: wrap;
  margin-top: 5px;
}

.claim-busy {
  margin: 4px 0 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
}

.flow-steps {
  margin: 0;
  padding: 8px 10px 8px 26px;
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
  color: var(--rm-text-secondary);
  font-size: 12px;
  line-height: 1.7;
}

.flow-steps li + li {
  margin-top: 2px;
}

.flow-steps strong {
  color: var(--rm-text);
}

.claim-action-hint {
  margin: 4px 0 0;
  font-size: 11.5px;
  color: var(--rm-text-muted);
  line-height: 1.55;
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
    flex: 1 1 30%;
  }
}
</style>
