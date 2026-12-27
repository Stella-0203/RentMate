<script setup lang="ts">
/**
 * F04 普通用户任务查询（M11）
 *
 * 契约：
 *   - GET /jobs?target_type=&target_id= （两参数必填；没有“全部任务”泛列表）
 *   - GET /jobs/{id}
 *   - GET /admin/jobs 仅管理员全量监控，不在本入口使用
 *
 * 业务边界：
 *   - 只查询当前房源下用户所选目标的真实任务，不伪造任务或执行主体；
 *   - 任务状态只渲染接口字段；succeeded 不代表用户已确认；
 *   - 失败展示 error_code/error_message；
 *   - 轮询仅在抽屉打开且存在 queued/running 任务时进行，关闭即停止。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import { formatMaterialSize } from "../../utils/materials"
import { createBackoffPoller } from "../../utils/backoffPoller"
import { JOB_STATUS_TEXT, JOB_TASK_TYPE_TEXT } from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import type {
  Job,
  JobStatus,
  Material,
  VerificationTaskSummary,
  Viewing,
} from "../../types/api"

const props = defineProps<{ open: boolean; pid: string }>()
const emit = defineEmits<{ (event: "close"): void }>()

const route = useRoute()
const router = useRouter()

type JobTargetType = "material" | "viewing_record" | "verification_task"

interface TargetOption {
  id: string
  label: string
  description: string
}

const TARGET_TYPES: readonly { value: JobTargetType; label: string }[] = [
  { value: "material", label: "材料" },
  { value: "viewing_record", label: "看房记录" },
  { value: "verification_task", label: "核对任务" },
]

const targetType = ref<JobTargetType>("material")
const targets = ref<TargetOption[]>([])
const targetsLoading = ref(false)
const targetsError = ref<string | null>(null)
const selectedTargetId = ref("")

const jobs = ref<Job[]>([])
const jobsLoading = ref(false)
const jobsError = ref<string | null>(null)
const pollPaused = ref(false)

const detailJob = ref<Job | null>(null)
const detailLoading = ref(false)
const detailError = ref<string | null>(null)

let targetsSeq = 0
let jobsSeq = 0

const selectedTarget = computed(
  () => targets.value.find((target) => target.id === selectedTargetId.value) ?? null,
)

const hasActiveJobs = computed(() =>
  jobs.value.some((job) => job.status === "queued" || job.status === "running"),
)

const JOB_POLL_INITIAL_MS = 3000
const JOB_POLL_MAX_MS = 15000
const JOB_POLL_MAX_ATTEMPTS = 10
const JOB_POLL_MAX_DURATION_MS = 120000

const jobPoller = createBackoffPoller({
  initialDelayMs: JOB_POLL_INITIAL_MS,
  maxDelayMs: JOB_POLL_MAX_MS,
  maxAttempts: JOB_POLL_MAX_ATTEMPTS,
  maxDurationMs: JOB_POLL_MAX_DURATION_MS,
  isActive: () => props.open && hasActiveJobs.value,
  tick: () => loadJobs(true),
  onPause: () => {
    pollPaused.value = true
  },
})

function formatDateTime(iso: string | null | undefined): string {
  if (iso === undefined || iso === null || iso === "") {
    return "—"
  }
  return iso.replace("T", " ").slice(0, 16)
}

function jobStatusTone(status: JobStatus): "neutral" | "brand" | "success" | "warning" | "danger" {
  switch (status) {
    case "queued":
      return "neutral"
    case "running":
      return "brand"
    case "succeeded":
      return "success"
    case "failed":
      return "danger"
    case "needs_manual":
      return "warning"
    case "cancelled":
      return "neutral"
  }
}

function resultSummaryText(job: Job): string {
  const summary = job.result_summary
  if (summary === null || summary === undefined) {
    return "—"
  }
  if (typeof summary !== "object") {
    return String(summary)
  }
  const parts = Object.entries(summary as Record<string, unknown>).map(
    ([key, value]) => `${key}: ${String(value)}`,
  )
  return parts.length === 0 ? "—" : parts.join(" · ")
}

function targetTypeLabel(value: string): string {
  return TARGET_TYPES.find((item) => item.value === value)?.label ?? value
}

function stopPolling(): void {
  pollPaused.value = false
  jobPoller.setActive(false)
}

function syncPolling(): void {
  if (props.open && hasActiveJobs.value) {
    jobPoller.setActive(true)
  } else {
    jobPoller.setActive(false)
    pollPaused.value = false
  }
}

function refreshJobs(): void {
  stopPolling()
  void loadJobs()
}

async function loadTargets(): Promise<void> {
  if (props.pid === "") {
    targets.value = []
    return
  }
  targetsSeq += 1
  const seq = targetsSeq
  targetsLoading.value = true
  targetsError.value = null
  targets.value = []
  selectedTargetId.value = ""
  try {
    let options: TargetOption[] = []
    if (targetType.value === "material") {
      const materials = await fetchAllPages<Material>(
        `/properties/${props.pid}/materials`,
        () => seq === targetsSeq,
      )
      if (materials === null || seq !== targetsSeq) {
        return
      }
      options = materials.map((material) => ({
        id: material.id,
        label: material.original_filename,
        description: `${formatMaterialSize(material.byte_size)}${material.is_deleted ? " · 已删除" : ""}`,
      }))
    } else if (targetType.value === "viewing_record") {
      const response = await apiRequest<{ items: Viewing[] }>({
        path: `/properties/${props.pid}/viewings`,
      })
      if (seq !== targetsSeq) {
        return
      }
      if (response.body === null) {
        throw new Error("看房记录响应为空，请重试")
      }
      options = response.body.items.map((viewing) => ({
        id: viewing.id,
        label: `看房 ${formatDateTime(viewing.viewed_at)}`,
        description: viewing.remark?.trim() ?? "",
      }))
    } else {
      const response = await apiRequest<{ items: VerificationTaskSummary[] }>({
        path: `/properties/${props.pid}/verifications`,
      })
      if (seq !== targetsSeq) {
        return
      }
      if (response.body === null) {
        throw new Error("核对任务列表响应为空，请重试")
      }
      options = response.body.items.map((task) => ({
        id: task.id,
        label: `核对任务 #${task.id.slice(0, 8)}`,
        description: task.status,
      }))
    }
    if (seq !== targetsSeq) {
      return
    }
    targets.value = options
    selectedTargetId.value = options[0]?.id ?? ""
  } catch (err) {
    if (seq === targetsSeq) {
      targetsError.value = describeApiError(err)
    }
  } finally {
    if (seq === targetsSeq) {
      targetsLoading.value = false
    }
  }
}

async function loadJobs(silent = false): Promise<void> {
  jobsSeq += 1
  const seq = jobsSeq
  jobsError.value = null
  if (selectedTargetId.value === "") {
    jobs.value = []
    jobsLoading.value = false
    syncPolling()
    return
  }
  if (!silent) {
    jobs.value = []
    jobsLoading.value = true
  }
  try {
    const response = await apiRequest<{ items: Job[] }>({
      path: "/jobs",
      query: {
        target_type: targetType.value,
        target_id: selectedTargetId.value,
      },
    })
    if (seq !== jobsSeq) {
      return
    }
    if (response.body === null) {
      jobsError.value = "任务列表响应为空，请重试"
      return
    }
    jobs.value = response.body.items
  } catch (err) {
    if (seq === jobsSeq) {
      jobsError.value = describeApiError(err)
    }
  } finally {
    if (seq === jobsSeq) {
      jobsLoading.value = false
      syncPolling()
    }
  }
}

async function openDetail(job: Job): Promise<void> {
  detailLoading.value = true
  detailError.value = null
  detailJob.value = null
  try {
    const response = await apiRequest<Job>({ path: `/jobs/${job.id}` })
    if (response.body === null) {
      detailError.value = "任务详情响应为空，请重试"
      return
    }
    detailJob.value = response.body
  } catch (err) {
    detailError.value = isNotFoundError(err)
      ? "任务不存在或不可访问"
      : describeApiError(err)
  } finally {
    detailLoading.value = false
  }
}

function closeDetail(): void {
  detailJob.value = null
  detailError.value = null
  detailLoading.value = false
}

function jumpToTarget(): void {
  if (selectedTarget.value === null) {
    return
  }
  const planId = typeof route.params.planId === "string" ? route.params.planId : ""
  if (planId === "" || props.pid === "") {
    return
  }
  let tab = "materials"
  let extraQuery = ""
  if (targetType.value === "viewing_record") {
    tab = "viewings"
    extraQuery = `&viewing=${selectedTargetId.value}`
  } else if (targetType.value === "verification_task") {
    tab = "verifications"
    extraQuery = `&verification=${selectedTargetId.value}`
  }
  void router.push(
    `/plans/${planId}/properties/${props.pid}?tab=${tab}${extraQuery}`,
  )
  emit("close")
}

function onTargetTypeChange(): void {
  stopPolling()
  jobs.value = []
  jobsError.value = null
  void loadTargets()
}

function onVisibleChange(visible: boolean): void {
  if (!visible) {
    emit("close")
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      stopPolling()
      jobs.value = []
      jobsError.value = null
      detailJob.value = null
      void loadTargets()
    } else {
      stopPolling()
    }
  },
  { immediate: true },
)

watch(selectedTargetId, (id, previous) => {
  if (id === previous) {
    return
  }
  stopPolling()
  if (id === "") {
    jobs.value = []
    jobsLoading.value = false
    jobsError.value = null
    return
  }
  void loadJobs()
})

onBeforeUnmount(() => {
  jobPoller.stop()
  pollPaused.value = false
  targetsSeq += 1
  jobsSeq += 1
})
</script>

<template>
  <el-drawer
    :model-value="props.open"
    :with-header="false"
    size="min(100vw, 680px)"
    class="job-center-drawer"
    @close="emit('close')"
  >
    <div class="job-center">
      <header class="drawer-head">
        <div>
          <h3 class="drawer-title">任务查询</h3>
          <p class="drawer-sub">
            只查询当前房源下所选目标的真实任务；管理员全量监控不在本入口。
          </p>
        </div>
        <el-button size="small" @click="emit('close')">关闭</el-button>
      </header>

      <section class="target-section" aria-label="选择任务目标">
        <div class="form-row">
          <label class="form-label" for="job-target-type">目标类型</label>
          <el-select
            id="job-target-type"
            v-model="targetType"
            class="full-select"
            @change="onTargetTypeChange"
          >
            <el-option
              v-for="option in TARGET_TYPES"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </div>
        <div class="form-row">
          <label class="form-label" for="job-target-id">目标对象</label>
          <el-select
            id="job-target-id"
            v-model="selectedTargetId"
            class="full-select"
            filterable
            :loading="targetsLoading"
            :disabled="targetsLoading || targetsError !== null"
            placeholder="选择要查询任务的目标"
          >
            <el-option
              v-for="target in targets"
              :key="target.id"
              :label="target.label"
              :value="target.id"
            >
              <span>{{ target.label }}</span>
              <span v-if="target.description !== ''" class="option-desc">
                {{ target.description }}
              </span>
            </el-option>
          </el-select>
        </div>
        <p v-if="targetsError !== null" class="field-error">{{ targetsError }}</p>
        <p v-else-if="!targetsLoading && targets.length === 0" class="section-empty">
          当前房源暂无可查询的{{ targetTypeLabel(targetType) }}。
        </p>
      </section>

      <section class="jobs-section" aria-label="任务列表">
        <header class="jobs-head">
          <div>
            <h4 class="section-title">任务（{{ jobs.length }}）</h4>
            <p class="section-desc">
              状态与错误均来自接口；succeeded 仅表示任务完成，不代表档案已确认。
            </p>
          </div>
          <div class="jobs-actions">
            <span
              v-if="pollPaused && hasActiveJobs"
              class="polling-hint"
              data-testid="job-poll-paused"
            >
              自动刷新已暂停
            </span>
            <span
              v-else-if="props.open && hasActiveJobs"
              class="polling-hint"
            >
              自动刷新中
            </span>
            <el-button
              size="small"
              :loading="jobsLoading"
              :disabled="selectedTargetId === ''"
              @click="refreshJobs"
            >
              刷新
            </el-button>
          </div>
        </header>

        <p v-if="jobsLoading && jobs.length === 0" class="state-loading">正在加载任务…</p>
        <ErrorState
          v-else-if="jobsError !== null"
          :message="jobsError"
          hint="任务列表加载失败，请重试。"
          @retry="refreshJobs"
        />
        <EmptyState
          v-else-if="jobs.length === 0"
          title="该目标暂无任务"
          description="任务列表只返回该目标真实存在的任务，不生成占位任务。"
          compact
        />
        <ul v-else class="job-list">
          <li v-for="job in jobs" :key="job.id" class="job-item">
            <div class="job-head">
              <span class="job-type">{{ JOB_TASK_TYPE_TEXT[job.task_type] }}</span>
              <StatusBadge
                :text="JOB_STATUS_TEXT[job.status]"
                :tone="jobStatusTone(job.status)"
              />
            </div>
            <p class="job-meta">
              任务 #{{ job.id.slice(0, 8) }} · 尝试 {{ job.attempt }}/{{ job.max_attempts }}
            </p>
            <p class="job-meta">
              排队 {{ formatDateTime(job.queued_at) }} · 开始
              {{ formatDateTime(job.started_at) }} · 结束 {{ formatDateTime(job.finished_at) }}
            </p>
            <p v-if="job.error_code || job.error_message" class="job-error">
              {{ job.error_code ?? "" }} {{ job.error_message ?? "" }}
            </p>
            <p class="job-meta">结果摘要：{{ resultSummaryText(job) }}</p>
            <div class="job-actions">
              <el-button size="small" text type="primary" @click="openDetail(job)">
                查看详情
              </el-button>
            </div>
          </li>
        </ul>
      </section>

      <div class="drawer-footer">
        <el-button size="small" :disabled="selectedTarget === null" @click="jumpToTarget">
          前往目标对象
        </el-button>
      </div>
    </div>

    <el-dialog
      :model-value="detailJob !== null || detailLoading || detailError !== null"
      title="任务详情"
      :width="'min(92vw, 560px)'"
      :top="'8vh'"
      @update:model-value="closeDetail"
    >
      <p v-if="detailLoading" class="state-loading">正在加载任务详情…</p>
      <el-alert
        v-else-if="detailError !== null"
        type="error"
        :title="detailError"
        show-icon
        :closable="false"
      />
      <dl v-else-if="detailJob !== null" class="detail-list">
        <div class="detail-row"><dt>任务 ID</dt><dd>{{ detailJob.id }}</dd></div>
        <div class="detail-row"><dt>类型</dt><dd>{{ JOB_TASK_TYPE_TEXT[detailJob.task_type] }}</dd></div>
        <div class="detail-row">
          <dt>状态</dt>
          <dd>
            <StatusBadge
              :text="JOB_STATUS_TEXT[detailJob.status]"
              :tone="jobStatusTone(detailJob.status)"
            />
          </dd>
        </div>
        <div class="detail-row">
          <dt>目标</dt>
          <dd>{{ detailJob.target_type ?? "—" }} · {{ detailJob.target_id ?? "—" }}</dd>
        </div>
        <div class="detail-row">
          <dt>尝试</dt>
          <dd>{{ detailJob.attempt }} / {{ detailJob.max_attempts }}</dd>
        </div>
        <div class="detail-row">
          <dt>排队时间</dt>
          <dd>{{ formatDateTime(detailJob.queued_at) }}</dd>
        </div>
        <div class="detail-row">
          <dt>开始时间</dt>
          <dd>{{ formatDateTime(detailJob.started_at) }}</dd>
        </div>
        <div class="detail-row">
          <dt>结束时间</dt>
          <dd>{{ formatDateTime(detailJob.finished_at) }}</dd>
        </div>
        <div v-if="detailJob.error_code || detailJob.error_message" class="detail-row">
          <dt>错误</dt>
          <dd class="detail-error">
            {{ detailJob.error_code ?? "" }} {{ detailJob.error_message ?? "" }}
          </dd>
        </div>
        <div class="detail-row">
          <dt>结果摘要</dt>
          <dd>{{ resultSummaryText(detailJob) }}</dd>
        </div>
        <div class="detail-row">
          <dt>幂等重放</dt>
          <dd>{{ detailJob.replayed === true ? "是" : "否" }}</dd>
        </div>
      </dl>
      <template #footer>
        <el-button @click="closeDetail">关闭</el-button>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<style scoped>
.job-center {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.drawer-title {
  margin: 0;
  font-size: 17px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.drawer-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.target-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--rm-border-soft);
}

.form-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.form-label {
  flex-shrink: 0;
  width: 68px;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.full-select {
  flex: 1;
  min-width: 0;
}

.option-desc {
  margin-left: 8px;
  font-size: 11px;
  color: var(--rm-text-muted);
}

.section-empty,
.state-loading {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.jobs-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.jobs-head {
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

.jobs-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.polling-hint {
  font-size: 11px;
  color: var(--rm-primary-strong);
}

.job-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.job-item {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.job-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.job-type {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.job-meta {
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.job-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
  overflow-wrap: anywhere;
}

.job-actions {
  display: flex;
  justify-content: flex-end;
}

.drawer-footer {
  display: flex;
  justify-content: flex-end;
  padding-top: 10px;
  border-top: 1px solid var(--rm-border-soft);
}

.detail-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.detail-row {
  display: flex;
  gap: 8px;
  font-size: 12px;
}

.detail-row dt {
  flex: 0 0 76px;
  color: var(--rm-text-secondary);
}

.detail-row dd {
  margin: 0;
  color: var(--rm-text);
  overflow-wrap: anywhere;
}

.detail-error {
  color: var(--rm-danger);
}

@media (max-width: 768px) {
  .form-row {
    align-items: flex-start;
    flex-direction: column;
  }

  .form-label {
    width: auto;
  }
}
</style>
