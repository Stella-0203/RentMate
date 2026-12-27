<script setup lang="ts">
/**
 * F24 核对任务与发起 / F25 十项核对（房源工作台「核对」页签）+ F07 创建与逐项处置
 *
 * 正式定义：
 *   - F24：GET/POST /properties/{pid}/verifications；合同材料作为 Material 关联任务；
 *   - F25：GET /verifications/{vid}、GET /verification-items/{viid}，
 *     逐项查看合同摘录、档案值和有资格条目；处置不改档案，不给法律结论。
 *
 * F07：发起核对使用 JSON material_id 分支；逐项处置由 VerificationItemDrawer 提交
 * POST /verification-items/{viid}/disposition。固定十项，不扩展核对项。
 *
 * E5：重新核对入口以关联 Job 状态为准（仅 failed/cancelled），不把 task.status
 * 当作 Job 状态；Job 通过 GET /jobs?target_type=verification_task&target_id={vid} 读取。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isConflictError, isNotFoundError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { formatMaterialSize } from "../../utils/materials"
import {
  verificationDispositionLabel,
  verificationDispositionTone,
  verificationTaskStatusTone,
  verificationTextMatchTone,
  VERIFICATION_TASK_STATUS_TEXT,
} from "../../utils/verifications"
import {
  deriveRetrievalKind,
  retrievalIsAuthorizationActionable,
  retrievalStatusLabel,
  verificationItemPreview,
  verificationItemSourceText,
  verificationRetrievalBadge,
  verificationTaskNotice,
  type RetrievalKind,
} from "../../utils/verificationRetrieval"
import { aiStateGuidance } from "../../utils/aiStatus"
import { aiRuntimeState, refreshAiStatus } from "../../stores/ai"
import {
  JOB_STATUS_TEXT,
  VERIFICATION_ITEM_CODE_TEXT,
  VERIFICATION_TEXT_MATCH_TEXT,
} from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import MaterialDetailDrawer from "./MaterialDetailDrawer.vue"
import MaterialStatusBadge from "./MaterialStatusBadge.vue"
import VerificationCreateDialog from "./VerificationCreateDialog.vue"
import VerificationItemDrawer from "./VerificationItemDrawer.vue"
import AiAuthorizeDialog from "../AiAuthorizeDialog.vue"
import type {
  Job,
  JobAuthorizationResult,
  Material,
  UnlinkedClaim,
  VerificationCreateResult,
  VerificationItem,
  VerificationTask,
  VerificationTaskSummary,
} from "../../types/api"

const props = defineProps<{ pid: string }>()

const route = useRoute()
const router = useRouter()

const tasks = ref<VerificationTaskSummary[]>([])
const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)

const selectedId = ref<string | null>(null)
const task = ref<VerificationTask | null>(null)
const taskLoading = ref(false)
const taskError = ref<string | null>(null)

const material = ref<Material | null>(null)
const materialLoading = ref(false)
const materialError = ref<string | null>(null)
const materialDrawer = ref<Material | null>(null)

const itemId = ref<string | null>(null)
const createOpen = ref(false)
const createdJobId = ref<string | null>(null)
const rechecking = ref(false)
const authorizeOpen = ref(false)
const authorizing = ref(false)
const authorizeError = ref<string | null>(null)
const aiStatus = computed(() => aiRuntimeState.status)
let jobPollTimer: ReturnType<typeof setTimeout> | null = null
let jobPollToken = 0

/**
 * E5：重新核对是否开放由关联 Job 状态决定，而不是 task.status。
 * 契约：GET /jobs?target_type=verification_task&target_id={vid} 返回目标相关 Job；
 * 后端仅当该任务的合同检索 Job 为 failed/cancelled 时接受 recheck，其余状态返回 409。
 */
const taskJobs = ref<Job[]>([])
const taskJobsLoading = ref(false)
const taskJobsError = ref<string | null>(null)

let tasksSeq = 0
let taskSeq = 0
let materialSeq = 0
let taskJobsSeq = 0

const taskItemCount = computed(() => task.value?.items.length ?? 0)

/**
 * 合同 Job：后端契约要求每个核对任务至多且恰好一个。
 * 仅筛选 extract_contract_items，其他类型 Job 不参与数量判断。
 */
const contractJobs = computed(() =>
  taskJobs.value.filter((job) => job.task_type === "extract_contract_items"),
)

/**
 * 只有数量恰好为 1 的合同 Job 才进入状态判断。
 * 0 条（无 Job）与多条（内部异常）均 fail-closed，不能取最新一条。
 */
const contractJob = computed<Job | null>(() =>
  contractJobs.value.length === 1 ? (contractJobs.value[0] ?? null) : null,
)

/**
 * 自动检索状态只由关联的合同检索 Job 证明；加载中、无 Job、多条 Job 或
 * 读取失败均为“状态未知”，不能据此声称已经检索过合同。
 */
const retrievalKind = computed<RetrievalKind>(() =>
  deriveRetrievalKind(
    contractJobs.value,
    taskJobsLoading.value,
    taskJobsError.value,
    aiStatus.value,
  ),
)

const canAuthorizeRetrieval = computed(
  () =>
    task.value !== null &&
    task.value.status === "processing" &&
    !taskJobsLoading.value &&
    taskJobsError.value === null &&
    contractJobs.value.length === 1 &&
    contractJob.value !== null &&
    retrievalIsAuthorizationActionable(retrievalKind.value),
)

const authorizeLabel = computed(() =>
  retrievalKind.value === "stale" ? "重新授权自动检索" : "授权自动检索",
)

const retrievalGuidance = computed<string | null>(() => {
  if (task.value === null || task.value.status !== "processing") {
    return null
  }
  if (taskJobsLoading.value || taskJobsError.value !== null) {
    return null
  }
  switch (retrievalKind.value) {
    case "unauthorized":
      return "自动检索只会生成核对参考，不会自动修改档案；调用外部模型前需要你明确授权并同意费用与隐私说明。"
    case "stale":
      return "智能识别配置或密钥已变更，旧授权不会自动执行；请重新授权本次任务。"
    case "ai_unconfigured":
    case "ai_unbound":
    case "ai_disabled":
    case "ai_unavailable":
    case "ai_error":
    case "ai_ineligible":
      return aiStateGuidance(aiStatus.value)
    default:
      return null
  }
})

const taskNotice = computed<string | null>(() =>
  task.value === null ? null : verificationTaskNotice(task.value.status, retrievalKind.value),
)

const canRecheck = computed(
  () =>
    task.value !== null &&
    task.value.status === "processing" &&
    !taskJobsLoading.value &&
    contractJobs.value.length === 1 &&
    contractJob.value !== null &&
    (contractJob.value.status === "failed" || contractJob.value.status === "cancelled"),
)

const recheckHint = computed(() => {
  if (taskJobsLoading.value) {
    return "正在读取检索任务状态…"
  }
  if (taskJobsError.value !== null) {
    return "暂时无法读取检索任务状态，重新核对入口未开放。"
  }
  const jobs = contractJobs.value
  if (jobs.length === 0) {
    return "尚未读取到检索任务，重新核对入口未开放。"
  }
  if (jobs.length > 1) {
    return "检索任务状态异常（存在多个合同任务），重新核对入口未开放。"
  }
  const job = contractJob.value
  if (job === null) {
    return "尚未读取到检索任务，重新核对入口未开放。"
  }
  return `检索任务状态：${JOB_STATUS_TEXT[job.status]}；仅失败或取消时可重新核对。`
})

function shortId(id: string): string {
  return id.slice(0, 8)
}

function queryVerificationId(): string | null {
  const raw = route.query.verification
  return typeof raw === "string" && raw !== "" ? raw : null
}

function syncQuery(id: string | null): void {
  const current = queryVerificationId()
  if (current === id) {
    return
  }
  const query = { ...route.query }
  if (id === null || id === "") {
    delete query.verification
  } else {
    query.verification = id
  }
  void router.replace({ query })
}

async function loadMaterial(materialId: string): Promise<void> {
  materialSeq += 1
  const seq = materialSeq
  material.value = null
  materialError.value = null
  materialLoading.value = true
  try {
    const response = await apiRequest<Material>({ path: `/materials/${materialId}` })
    if (seq !== materialSeq) {
      return
    }
    if (response.body === null) {
      materialError.value = "合同材料响应为空"
      return
    }
    material.value = response.body
  } catch (err) {
    if (seq !== materialSeq) {
      return
    }
    materialError.value = isNotFoundError(err)
      ? "合同材料不存在或不可访问"
      : describeApiError(err)
  } finally {
    if (seq === materialSeq) {
      materialLoading.value = false
    }
  }
}

async function loadTaskJobs(verificationId: string): Promise<void> {
  taskJobsSeq += 1
  const seq = taskJobsSeq
  taskJobs.value = []
  taskJobsError.value = null
  taskJobsLoading.value = true
  try {
    const response = await apiRequest<{ items: Job[] }>({
      path: "/jobs",
      query: { target_type: "verification_task", target_id: verificationId },
    })
    if (seq !== taskJobsSeq) {
      return
    }
    if (response.body === null) {
      taskJobsError.value = "检索任务状态响应为空，请刷新后重试"
      return
    }
    taskJobs.value = response.body.items
  } catch (err) {
    if (seq !== taskJobsSeq) {
      return
    }
    taskJobsError.value = isNotFoundError(err)
      ? "检索任务状态不可访问"
      : describeApiError(err)
  } finally {
    if (seq === taskJobsSeq) {
      taskJobsLoading.value = false
      scheduleJobPolling()
    }
  }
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
  const id = selectedId.value
  if (id === null || task.value?.status !== "processing") {
    return
  }
  if (
    taskJobsLoading.value ||
    taskJobsError.value !== null ||
    contractJobs.value.length !== 1 ||
    (retrievalKind.value !== "queued" && retrievalKind.value !== "running")
  ) {
    return
  }
  const token = jobPollToken
  jobPollTimer = setTimeout(() => {
    jobPollTimer = null
    if (token !== jobPollToken || selectedId.value !== id) {
      return
    }
    void pollSelectedJob(id)
  }, 2500)
}

async function pollSelectedJob(verificationId: string): Promise<void> {
  if (selectedId.value !== verificationId) {
    return
  }
  await loadTaskJobs(verificationId)
  if (selectedId.value !== verificationId) {
    return
  }
  if (
    retrievalKind.value === "succeeded" ||
    retrievalKind.value === "failed" ||
    retrievalKind.value === "cancelled" ||
    retrievalKind.value === "needs_manual"
  ) {
    await selectTask(verificationId, { keepCreated: true })
  } else {
    scheduleJobPolling()
  }
}

async function selectTask(id: string, options?: { keepCreated?: boolean }): Promise<void> {
  stopJobPolling()
  selectedId.value = id
  syncQuery(id)
  taskSeq += 1
  const seq = taskSeq
  task.value = null
  taskError.value = null
  taskLoading.value = true
  itemId.value = null
  taskJobsSeq += 1
  taskJobs.value = []
  taskJobsError.value = null
  taskJobsLoading.value = false
  authorizeOpen.value = false
  authorizeError.value = null
  if (options?.keepCreated !== true) {
    createdJobId.value = null
  }
  try {
    const response = await apiRequest<VerificationTask>({ path: `/verifications/${id}` })
    if (seq !== taskSeq) {
      return
    }
    if (response.body === null) {
      taskError.value = "核对任务响应为空，请重试"
      return
    }
    task.value = response.body
    void loadMaterial(response.body.material_id)
    // 任何任务状态下都读取关联检索 Job，区分人工处置与自动检索是否完成；
    // 重核入口仍严格由 canRecheck（仅 processing + failed/cancelled）控制。
    void loadTaskJobs(response.body.id)
  } catch (err) {
    if (seq !== taskSeq) {
      return
    }
    taskError.value = isNotFoundError(err)
      ? "核对任务不存在或不可访问"
      : describeApiError(err)
  } finally {
    if (seq === taskSeq) {
      taskLoading.value = false
    }
  }
}

async function loadTasks(silent = false): Promise<void> {
  tasksSeq += 1
  const seq = tasksSeq
  if (silent) {
    refreshing.value = true
  } else {
    loading.value = true
  }
  error.value = null
  try {
    const response = await apiRequest<{ items: VerificationTaskSummary[] }>({
      path: `/properties/${props.pid}/verifications`,
    })
    if (seq !== tasksSeq) {
      return
    }
    if (response.body === null) {
      error.value = "核对任务列表响应为空，请重试"
      return
    }
    tasks.value = response.body.items
    if (tasks.value.length === 0) {
      selectedId.value = null
      task.value = null
      material.value = null
      syncQuery(null)
      return
    }
    const fromQuery = queryVerificationId()
    const target =
      (fromQuery !== null && tasks.value.some((candidate) => candidate.id === fromQuery)
        ? fromQuery
        : null) ??
      (selectedId.value !== null && tasks.value.some((candidate) => candidate.id === selectedId.value)
        ? selectedId.value
        : tasks.value[0].id)
    if (target !== selectedId.value || task.value === null) {
      await selectTask(target)
    } else {
      // 刷新列表时同步刷新关联 Job 状态，避免按钮/自动检索提示停留在旧判断。
      void loadTaskJobs(target)
    }
  } catch (err) {
    if (seq === tasksSeq) {
      error.value = describeApiError(err)
    }
  } finally {
    if (seq === tasksSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

function itemPreview(item: VerificationItem): string {
  return verificationItemPreview(item, retrievalKind.value)
}

function autoBadge(item: VerificationItem): { text: string; tone: "neutral" | "brand" | "info" | "success" | "warning" | "danger" } {
  return verificationRetrievalBadge(retrievalKind.value, item)
}

function itemSourceText(item: VerificationItem): string | null {
  if (retrievalKind.value !== "succeeded") {
    return null
  }
  return verificationItemSourceText(item)
}

function itemEvidenceCount(item: VerificationItem): number {
  return item.evidence.length
}

async function onVerificationCreated(verificationId: string, jobId: string): Promise<void> {
  createOpen.value = false
  createdJobId.value = jobId
  await loadTasks(true)
  await selectTask(verificationId)
}

function openAuthorizeRetrieval(): void {
  if (!canAuthorizeRetrieval.value || contractJob.value === null) {
    return
  }
  authorizeError.value = null
  authorizeOpen.value = true
  void refreshAiStatus()
}

function closeAuthorizeRetrieval(): void {
  if (authorizing.value) {
    return
  }
  authorizeOpen.value = false
  authorizeError.value = null
}

async function confirmAuthorizeRetrieval(): Promise<void> {
  const job = contractJob.value
  if (authorizing.value || job === null || task.value === null) {
    return
  }
  const verificationId = task.value.id
  authorizing.value = true
  authorizeError.value = null
  try {
    await apiRequest<JobAuthorizationResult>({
      method: "POST",
      path: `/jobs/${job.id}/authorize`,
    })
    authorizeOpen.value = false
    await loadTaskJobs(verificationId)
  } catch (err) {
    authorizeError.value = describeApiError(err)
    await loadTaskJobs(verificationId)
  } finally {
    authorizing.value = false
  }
}

async function recheckTask(): Promise<void> {
  const current = task.value
  if (current === null || rechecking.value || !canRecheck.value) {
    return
  }
  const confirmed = await confirmAction({
    title: "重新核对",
    message:
      "仅当本次合同检索任务失败或取消时可用。确认后会关闭当前任务，并以同一合同材料创建新的十项核对任务；旧任务保留可查。",
    confirmText: "重新核对",
  })
  if (!confirmed) {
    return
  }
  rechecking.value = true
  try {
    const response = await apiRequest<VerificationCreateResult>({
      method: "POST",
      path: `/verifications/${current.id}/recheck`,
      headers: { "Idempotency-Key": crypto.randomUUID() },
    })
    if (response.body === null) {
      ElMessage.error("重新核对响应为空，请重试")
      return
    }
    ElMessage.success("已创建新的核对任务")
    createdJobId.value = response.body.job_id
    await loadTasks(true)
    await selectTask(response.body.verification_id)
  } catch (err) {
    if (isConflictError(err)) {
      ElMessage.warning(describeApiError(err))
      // 409 说明本地 Job/task 状态已过期：立即重读任务与 Job，收回过期入口。
      await selectTask(current.id)
    } else if (isNotFoundError(err)) {
      ElMessage.error("核对任务不存在或不可访问")
    } else {
      ElMessage.error(describeApiError(err))
    }
  } finally {
    rechecking.value = false
  }
}

function unlinkedClaimLabel(claim: UnlinkedClaim): string {
  return claim.label.trim() === "" ? claim.content : claim.label
}

/** 处置成功后同步任务内单项，避免整页重载丢失展开状态 */
function onItemUpdated(updated: VerificationItem): void {
  if (task.value === null) {
    return
  }
  task.value = {
    ...task.value,
    items: task.value.items.map((candidate) =>
      candidate.id === updated.id ? { ...updated } : candidate,
    ),
  }
}

watch(
  () => props.pid,
  () => {
    tasksSeq += 1
    taskSeq += 1
    materialSeq += 1
    taskJobsSeq += 1
    tasks.value = []
    selectedId.value = null
    task.value = null
    material.value = null
    error.value = null
    taskError.value = null
    materialError.value = null
    itemId.value = null
    materialDrawer.value = null
    createOpen.value = false
    createdJobId.value = null
    taskJobs.value = []
    taskJobsError.value = null
    taskJobsLoading.value = false
    authorizeOpen.value = false
    authorizeError.value = null
    stopJobPolling()
    void loadTasks()
  },
  { immediate: true },
)

watch(
  () => route.query.verification,
  (raw) => {
    if (typeof raw !== "string" || raw === "" || raw === selectedId.value) {
      return
    }
    if (!tasks.value.some((candidate) => candidate.id === raw)) {
      return
    }
    void selectTask(raw)
  },
)

onBeforeUnmount(() => {
  tasksSeq += 1
  taskSeq += 1
  materialSeq += 1
  taskJobsSeq += 1
  stopJobPolling()
})
</script>

<template>
  <div class="verifications-tab">
    <header class="verifications-toolbar">
      <div class="head-actions">
        <el-button size="small" :loading="refreshing" :disabled="loading" @click="loadTasks(true)">
          刷新
        </el-button>
        <el-button
          size="small"
          type="primary"
          class="rm-brand-btn"
          :disabled="loading"
          @click="createOpen = true"
        >
          发起核对
        </el-button>
      </div>
    </header>

    <p v-if="loading" class="state-loading">正在加载核对任务…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="核对任务加载失败，请重试。"
      @retry="loadTasks()"
    />

    <template v-else>
      <EmptyState
        v-if="tasks.length === 0"
        title="暂无核对任务"
        description="可点击“发起核对”，从当前房源已有材料中选择合同材料，生成固定十项核对。"
        compact
      />

      <div v-else class="verifications-layout">
        <aside class="task-list" aria-label="核对任务列表">
          <h5 class="list-title">核对任务（{{ tasks.length }}）</h5>
          <button
            v-for="candidate in tasks"
            :key="candidate.id"
            type="button"
            class="task-item"
            :class="{ 'task-item-active': candidate.id === selectedId }"
            @click="selectTask(candidate.id)"
          >
            <span class="task-item-top">
              <span class="task-id">任务 {{ shortId(candidate.id) }}</span>
              <StatusBadge
                :text="VERIFICATION_TASK_STATUS_TEXT[candidate.status]"
                :tone="verificationTaskStatusTone(candidate.status)"
              />
            </span>
            <span class="task-item-meta">合同材料 {{ shortId(candidate.material_id) }}</span>
          </button>
        </aside>

        <section class="task-detail" aria-label="十项核对详情">
          <p v-if="taskLoading" class="state-loading">正在加载十项核对…</p>

          <ErrorState
            v-else-if="taskError !== null"
            :message="taskError"
            hint="核对任务加载失败，请重试。"
            @retry="selectedId !== null ? selectTask(selectedId) : loadTasks()"
          />

          <template v-else-if="task !== null">
            <header class="detail-head">
              <div>
                <div class="detail-title-row">
                  <h4 class="detail-title">十项核对</h4>
                  <StatusBadge
                    :text="VERIFICATION_TASK_STATUS_TEXT[task.status]"
                    :tone="verificationTaskStatusTone(task.status)"
                  />
                </div>
                <p class="detail-meta">
                  任务 {{ shortId(task.id) }} · 共 {{ taskItemCount }} 项
                </p>
                <p class="detail-meta" data-testid="verification-retrieval-state">
                  自动检索：{{ retrievalStatusLabel(retrievalKind) }}
                </p>
                <p
                  v-if="taskNotice !== null"
                  class="detail-note task-notice"
                  data-testid="verification-task-notice"
                >
                  {{ taskNotice }}
                </p>
                <p
                  v-if="retrievalGuidance !== null"
                  class="detail-note"
                  data-testid="verification-ai-guidance"
                >
                  {{ retrievalGuidance }}
                </p>
                <div v-if="task.status === 'processing'" class="detail-actions">
                  <el-button
                    v-if="canAuthorizeRetrieval"
                    size="small"
                    type="primary"
                    class="rm-brand-btn"
                    :loading="authorizing || taskJobsLoading"
                    data-testid="verification-retrieval-authorize"
                    @click="openAuthorizeRetrieval"
                  >
                    {{ authorizeLabel }}
                  </el-button>
                  <el-button v-if="canRecheck" size="small" :loading="rechecking" @click="recheckTask">
                    重新核对
                  </el-button>
                  <p
                    v-if="!canAuthorizeRetrieval && !canRecheck"
                    class="detail-note"
                  >
                    {{ recheckHint }}
                  </p>
                </div>
                <p v-if="task.closed_reason === 'user_recheck'" class="detail-note">
                  该任务已被用户重新核对替代；新任务已另行创建。
                </p>
                <el-alert
                  v-if="task.status !== 'processing'"
                  type="info"
                  :closable="false"
                  show-icon
                  title="该核对任务已经结束，只能查看；如需重新判断，请发起新的核对任务。"
                  class="readonly-alert"
                />
              </div>
            </header>

            <section class="material-card" aria-label="合同材料">
              <div class="material-head">
                <h5 class="section-title">作为核对依据的合同材料</h5>
                <MaterialStatusBadge v-if="material !== null" :material="material" />
              </div>
              <p v-if="materialLoading" class="state-loading">正在加载合同材料…</p>
              <el-alert
                v-else-if="materialError !== null"
                type="warning"
                :title="materialError"
                :closable="false"
                show-icon
              />
              <template v-else-if="material !== null">
                <p class="material-name">{{ material.original_filename }}</p>
                <p class="material-meta">
                  {{ formatMaterialSize(material.byte_size) }} ·
                  {{ material.origin === "contract" ? "合同" : "材料" }}
                </p>
                <div class="material-actions">
                  <el-button size="small" @click="materialDrawer = material">查看合同材料</el-button>
                </div>
              </template>
            </section>

            <EmptyState
              v-if="task.items.length === 0"
              title="暂无核对项"
              description="任务未返回十项，可能仍在处理中。"
              compact
            />

            <ul v-else class="item-list">
              <li v-for="item in task.items" :key="item.id" class="item-row">
                <button type="button" class="item-main" @click="itemId = item.id">
                  <span class="item-head">
                    <span class="item-name">{{ VERIFICATION_ITEM_CODE_TEXT[item.item_code] }}</span>
                    <StatusBadge
                      :text="verificationDispositionLabel(item.disposition)"
                      :tone="verificationDispositionTone(item.disposition)"
                    />
                    <StatusBadge
                      :text="autoBadge(item).text"
                      :tone="autoBadge(item).tone"
                      data-testid="verification-auto-badge"
                    />
                    <StatusBadge
                      v-if="item.text_match"
                      :text="VERIFICATION_TEXT_MATCH_TEXT[item.text_match]"
                      :tone="verificationTextMatchTone(item.text_match)"
                    />
                  </span>
                  <span class="item-preview" data-testid="verification-item-preview">
                    {{ itemPreview(item) }}
                  </span>
                  <span class="item-meta">
                    <template v-if="item.archive_link_status === 'linked'">已关联档案 · </template>
                    <template v-else>未关联档案 · </template>
                    <template v-if="item.archive_value">档案值：{{ item.archive_value }} · </template>
                    证据 {{ itemEvidenceCount(item) }} 条
                    <template v-if="itemSourceText(item) !== null"> · {{ itemSourceText(item) }}</template>
                  </span>
                </button>
                <button type="button" class="item-action" @click="itemId = item.id">查看详情</button>
              </li>
            </ul>

            <section v-if="task.unlinked_claims.length > 0" class="unlinked-claims" aria-label="未关联十项的沟通条目">
              <h5 class="section-title">没有对应到十项的沟通内容（{{ task.unlinked_claims.length }}）</h5>
              <p class="section-note">
                这些内容会作为沟通中的单方陈述参与核对，但没有对应到固定的十项；不参与逐项字面判断。
              </p>
              <ul class="unlinked-list">
                <li v-for="claim in task.unlinked_claims" :key="claim.claim_id" class="unlinked-item">
                  <StatusBadge text="沟通条目" />
                  <span>{{ unlinkedClaimLabel(claim) }}</span>
                  <p v-if="claim.excerpt" class="unlinked-excerpt">原文摘录：{{ claim.excerpt }}</p>
                </li>
              </ul>
            </section>

            <p class="section-note">
              处置只记录你的判断，不修改档案，也不构成合同效力或签约安全结论。{{
                createdJobId !== null
                  ? " 本次核对任务已创建；自动检索需在任务中确认授权后才会调用外部模型。"
                  : ""
              }}
            </p>
          </template>
        </section>
      </div>
    </template>

    <VerificationItemDrawer
      :item-id="itemId"
      :pid="pid"
      :task-status="task?.status"
      :retrieval-kind="retrievalKind"
      @close="itemId = null"
      @updated="onItemUpdated"
    />
    <MaterialDetailDrawer :material="materialDrawer" @close="materialDrawer = null" />
    <VerificationCreateDialog
      :open="createOpen"
      :pid="pid"
      @close="createOpen = false"
      @created="onVerificationCreated"
    />
    <AiAuthorizeDialog
      :open="authorizeOpen"
      context="verification"
      :ai-status="aiStatus"
      :job="contractJob"
      :submitting="authorizing"
      :error="authorizeError"
      :status-loading="aiRuntimeState.loading"
      @cancel="closeAuthorizeRetrieval"
      @confirm="confirmAuthorizeRetrieval"
    />
  </div>
</template>

<style scoped>
.verifications-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.verifications-toolbar {
  display: flex;
  justify-content: flex-end;
}

.head-actions {
  display: flex;
  gap: 8px;
}

.section-note {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.state-loading {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
}

.verifications-layout {
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}

.task-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface-subtle);
}

.list-title {
  margin: 0 0 2px;
  color: var(--rm-text-secondary);
  font-size: 11.5px;
  font-weight: 700;
}

.task-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  box-sizing: border-box;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface);
  text-align: left;
  font: inherit;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.task-item:hover {
  border-color: var(--rm-primary-border);
}

.task-item-active {
  border-color: var(--rm-primary);
  background: var(--rm-primary-soft);
  box-shadow: 0 0 0 1px rgba(37, 99, 235, 0.08);
}

.task-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.task-id {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.task-item-meta {
  font-size: 12px;
  color: var(--rm-text-muted);
}

.task-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface);
  box-shadow: var(--rm-shadow-card);
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.detail-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.detail-title {
  margin: 0;
  font-size: 15px;
  color: var(--rm-text-strong);
}

.detail-meta {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.detail-actions {
  margin-top: 6px;
}

.detail-note {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-muted);
}

.task-notice {
  line-height: 1.6;
}

.unlinked-claims {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border: 1px dashed var(--rm-border);
  border-radius: var(--rm-radius);
}

.unlinked-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.unlinked-item {
  font-size: 12.5px;
  color: var(--rm-text);
  line-height: 1.6;
}

.unlinked-excerpt {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.material-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.material-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.section-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 13px;
  font-weight: 700;
}

.material-name {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-strong);
}

.material-meta {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.material-actions {
  margin-top: 4px;
}

.item-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.item-row {
  display: flex;
  align-items: stretch;
  gap: 8px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.item-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px;
  border: 0;
  background: transparent;
  text-align: left;
  font: inherit;
  cursor: pointer;
  min-width: 0;
}

.item-main:hover {
  background: var(--rm-primary-soft);
}

.item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.item-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.item-preview {
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.5;
  word-break: break-word;
}

.item-meta {
  font-size: 12px;
  color: var(--rm-text-muted);
}

.item-action {
  display: flex;
  align-items: center;
  padding: 0 12px;
  border: 0;
  border-left: 1px solid var(--rm-surface-subtle);
  background: transparent;
  font-size: 12px;
  color: var(--rm-primary-strong);
  white-space: nowrap;
  cursor: pointer;
}

.item-action:hover {
  background: var(--rm-primary-soft);
}

.readonly-alert {
  margin-top: 8px;
}

@media (max-width: 900px) {
  .verifications-layout {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 768px) {
  .verifications-toolbar {
    justify-content: stretch;
  }

  .head-actions {
    width: 100%;
    justify-content: flex-end;
  }

  .head-actions :deep(.el-button) {
    flex: 1;
  }

  .item-row {
    flex-direction: column;
  }

  .item-action {
    justify-content: flex-end;
    padding: 8px 10px;
    border-left: 0;
    border-top: 1px solid var(--rm-surface-subtle);
  }
}
</style>
