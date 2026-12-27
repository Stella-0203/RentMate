<script setup lang="ts">
/**
 * F17 材料列表与上传 + F18 详情入口 + F19 删除入口
 *
 * 业务边界：
 *   - 列表：GET /properties/{pid}/materials（fetchAllPages，按 page/size 逐页拉取）；
 *   - B-05-1：有效材料与墓碑材料分区展示；墓碑不可关联、删除、恢复或重新提取；
 *   - 引用：GET /materials/{mid}/impact（契约唯一暴露 links 的接口；失败不显示 0）；
 *   - 上传：MaterialUploadPanel（202 {material, job}；不把上传成功表述为解析完成）；
 *   - 详情/原文：MaterialDetailDrawer（F18）；
 *   - 删除：MaterialDeleteDialog（F19，删除前实时 impact）。
 * 图片状态固定“已保存（图片不解析）”，由 MaterialStatusBadge 统一提供。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError, isConflictError, isNotFoundError } from "../../utils/errors"
import { canOfferReextract, formatMaterialSize, isImageMaterial, materialFormatLabel } from "../../utils/materials"
import {
  cardRecognition,
  materialUploadFeedback,
  safeParseFailureText,
  shouldPollMaterialList,
  type MaterialRecognitionView,
} from "../../utils/materialRecognition"
import { createBackoffPoller } from "../../utils/backoffPoller"
import { JOB_STATUS_TEXT } from "../../types/enums"
import {
  jobAuthorizationPhase,
  jobPhaseActionLabel,
  jobPhaseActionable,
  jobPhaseHint,
  jobPhaseLabel,
  type AiJobPhase,
} from "../../utils/aiStatus"
import { aiRuntimeState, refreshAiStatus } from "../../stores/ai"
import AiAuthorizeDialog from "../AiAuthorizeDialog.vue"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import MaterialDeleteDialog from "./MaterialDeleteDialog.vue"
import MaterialDetailDrawer from "./MaterialDetailDrawer.vue"
import MaterialLinkDialog from "./MaterialLinkDialog.vue"
import MaterialStatusBadge from "./MaterialStatusBadge.vue"
import MaterialUploadPanel from "./MaterialUploadPanel.vue"
import type { Job, JobAuthorizationResult, JobStatus, Material } from "../../types/api"

const props = defineProps<{ pid: string; propertyName?: string }>()

interface ExtractState {
  /** 提交/轮询进行中 */
  active: boolean
  jobId: string | null
  status: JobStatus | null
  message: string | null
  error: string | null
}

const materials = ref<Material[]>([])
const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)
const extractStates = reactive<Record<string, ExtractState>>({})
const pollPaused = ref(false)

const detailId = ref<string | null>(null)
const linkId = ref<string | null>(null)
const deleteId = ref<string | null>(null)

const aiStatus = computed(() => aiRuntimeState.status)

interface AuthorizeDialogState {
  open: boolean
  materialId: string | null
  submitting: boolean
  error: string | null
}

const authorizeDialog = reactive<AuthorizeDialogState>({
  open: false,
  materialId: null,
  submitting: false,
  error: null,
})

const authorizeDialogMaterial = computed(() => findMaterial(authorizeDialog.materialId))
const authorizeDialogJob = computed<Job | null>(() => {
  const job = authorizeDialogMaterial.value?.latest_job ?? null
  return job !== null && job.task_type === "extract_material" ? job : null
})

let requestSeq = 0

function findMaterial(id: string | null): Material | null {
  if (id === null) {
    return null
  }
  return materials.value.find((material) => material.id === id) ?? null
}

const detailMaterial = computed(() => findMaterial(detailId.value))
const linkMaterial = computed(() => findMaterial(linkId.value))
const deleteMaterial = computed(() => findMaterial(deleteId.value))
/** B-05-1：墓碑材料不得混入有效材料列表 */
const activeMaterials = computed(() => materials.value.filter((material) => !material.is_deleted))
const deletedMaterials = computed(() => materials.value.filter((material) => material.is_deleted))

/** 列表级批量刷新信号：只复用材料列表接口（含 latest_job），不按材料逐条请求任务 */
const hasActiveRecognitionJobs = computed(() => shouldPollMaterialList(materials.value, aiStatus.value))

function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

function viewFor(material: Material): MaterialRecognitionView | null {
  return cardRecognition(material, aiStatus.value)
}

function materialPhase(material: Material): AiJobPhase {
  const job = material.latest_job ?? null
  if (job === null || job.task_type !== "extract_material") {
    return "none"
  }
  return jobAuthorizationPhase(job, aiStatus.value)
}

function materialActionable(material: Material): boolean {
  if (!canOfferReextract(material)) {
    return false
  }
  const key = material.id
  const state = extractStates[key]
  if (state !== undefined && state.active) {
    return false
  }
  return jobPhaseActionable(materialPhase(material), "material")
}

function materialActionLabel(material: Material): string {
  const phase = materialPhase(material)
  return jobPhaseActionLabel(phase, "material") ?? jobPhaseLabel(phase, "material")
}

function materialStatusHint(material: Material): string | null {
  const phase = materialPhase(material)
  const job = material.latest_job ?? null
  if (phase === "authorized_waiting" && aiStatus.value?.state === "worker_unavailable") {
    return "已授权，但识别服务暂不可用；请运行 Start.bat 启动识别 Worker。"
  }
  return jobPhaseHint(phase, "material", job, aiStatus.value)
}

function openAuthorizeDialog(material: Material): void {
  if (!canOfferReextract(material)) {
    return
  }
  const phase = materialPhase(material)
  if (!jobPhaseActionable(phase, "material")) {
    return
  }
  authorizeDialog.materialId = material.id
  authorizeDialog.error = null
  authorizeDialog.submitting = false
  authorizeDialog.open = true
  const state = extractStates[material.id]
  if (state !== undefined) {
    state.error = null
  }
  void refreshAiStatus()
}

function closeAuthorizeDialog(): void {
  if (authorizeDialog.submitting) {
    return
  }
  authorizeDialog.open = false
  authorizeDialog.materialId = null
  authorizeDialog.error = null
}

async function loadMaterials(silent = false, fromPoll = false): Promise<void> {
  if (props.pid === "") {
    error.value = "缺少房源标识，无法加载材料"
    materials.value = []
    loading.value = false
    refreshing.value = false
    syncMaterialPolling()
    return
  }
  requestSeq += 1
  const seq = requestSeq
  if (silent) {
    refreshing.value = true
  } else {
    loading.value = true
  }
  error.value = null
  try {
    const items = await fetchAllPages<Material>(
      `/properties/${props.pid}/materials`,
      () => seq === requestSeq,
    )
    if (items === null || seq !== requestSeq) {
      return
    }
    materials.value = items.map((material) => ({ ...material }))
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    if (silent) {
      if (!fromPoll) {
        ElMessage.error(describeApiError(err))
      }
    } else {
      materials.value = []
      error.value = describeApiError(err)
    }
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      refreshing.value = false
      syncMaterialPolling()
    }
  }
}

/* ---------------------------------------------------------------------------
 * 材料列表级轮询
 *
 * 仅当列表中存在真实 queued/running 的 extract_material 任务时，按退避节奏
 * 重新读取当前材料列表（一次批量请求，复用每条记录的 latest_job）。
 * 任务结束即停止；长时间排队达到上限后暂停，由用户手动刷新恢复；
 * 组件卸载/切换房源后不再产生请求。
 * ------------------------------------------------------------------------- */

const MATERIAL_POLL_INITIAL_MS = 2000
const MATERIAL_POLL_MAX_MS = 15000
const MATERIAL_POLL_MAX_ATTEMPTS = 10
const MATERIAL_POLL_MAX_DURATION_MS = 120000

const materialPoller = createBackoffPoller({
  initialDelayMs: MATERIAL_POLL_INITIAL_MS,
  maxDelayMs: MATERIAL_POLL_MAX_MS,
  maxAttempts: MATERIAL_POLL_MAX_ATTEMPTS,
  maxDurationMs: MATERIAL_POLL_MAX_DURATION_MS,
  isActive: () => hasActiveRecognitionJobs.value,
  tick: () => loadMaterials(true, true),
  onPause: () => {
    pollPaused.value = true
  },
})

function syncMaterialPolling(): void {
  if (hasActiveRecognitionJobs.value) {
    materialPoller.setActive(true)
  } else {
    materialPoller.setActive(false)
    pollPaused.value = false
  }
}

function resetMaterialPolling(): void {
  pollPaused.value = false
  materialPoller.setActive(false)
}

function refreshMaterials(): void {
  resetMaterialPolling()
  void loadMaterials(true)
}

/* ---------------------------------------------------------------------------
 * F05 手动重新提取
 *
 * 契约：POST /materials/{mid}/extract（Idempotency-Key）→ 202/200 {job_id, replayed}；
 * 任务状态优先读取 GET /jobs/{job_id}。当前最新后端尚未暴露任务读取接口，
 * 此时降级读取 GET /materials/{mid} 的 latest_job（同一任务，不伪造状态）。
 * 重新提取与重新上传严格区分：不创建新材料记录、不恢复墓碑材料、不绕过来源有效性。
 * ------------------------------------------------------------------------- */

const EXTRACT_POLL_INITIAL_MS = 800
const EXTRACT_POLL_MAX_MS = 8000
const EXTRACT_POLL_DEADLINE_MS = 30000

const extractTokens = new Map<string, number>()
const extractTimers = new Map<string, ReturnType<typeof setTimeout>>()

function scheduleExtractPoll(materialId: string, run: () => void, delay: number): void {
  clearExtractTimer(materialId)
  const timer = setTimeout(() => {
    extractTimers.delete(materialId)
    run()
  }, delay)
  extractTimers.set(materialId, timer)
}

function clearExtractTimer(materialId: string): void {
  const timer = extractTimers.get(materialId)
  if (timer !== undefined) {
    clearTimeout(timer)
    extractTimers.delete(materialId)
  }
}

function clearAllExtractTimers(): void {
  for (const timer of extractTimers.values()) {
    clearTimeout(timer)
  }
  extractTimers.clear()
}

function ensureExtractState(materialId: string): ExtractState {
  let state = extractStates[materialId]
  if (state === undefined) {
    state = { active: false, jobId: null, status: null, message: null, error: null }
    extractStates[materialId] = state
  }
  return state
}

/**
 * 读取提取任务状态。
 * - 优先 GET /jobs/{jobId}（契约接口，Mock 与未来后端均可用）；
 * - 该接口 404（当前后端未挂载任务路由）时，读取材料详情的 latest_job；
 *   尚未挂上同一任务 id 时返回 null，由调用方按 queued 继续等待，不伪造成功。
 */
async function readExtractJob(materialId: string, jobId: string): Promise<Job | null> {
  try {
    const response = await apiRequest<Job>({ path: `/jobs/${jobId}` })
    if (response.body === null) {
      throw new Error("识别任务响应为空，请稍后刷新材料。")
    }
    return response.body
  } catch (err) {
    if (!isNotFoundError(err)) {
      throw err
    }
    const response = await apiRequest<Material>({ path: `/materials/${materialId}` })
    if (response.body === null) {
      throw new Error("材料详情响应为空，请稍后刷新材料。")
    }
    const latest = response.body.latest_job ?? null
    return latest !== null && latest.id === jobId ? latest : null
  }
}


const pendingExtractKeys = new Map<string, string>()

function extractStateText(material: Material): string {
  const state = extractStates[material.id]
  if (state === undefined) {
    return ""
  }
  const parts: string[] = []
  if (state.status !== null) {
    parts.push(JOB_STATUS_TEXT[state.status])
  }
  if (state.message !== null) {
    parts.push(state.message)
  }
  return parts.join("：")
}

async function pollExtractJob(
  materialId: string,
  jobId: string,
  token: number,
  startedAt: number,
  delay: number,
): Promise<void> {
  const state = ensureExtractState(materialId)
  if ((extractTokens.get(materialId) ?? 0) !== token) {
    return
  }
  try {
    const job = await readExtractJob(materialId, jobId)
    if ((extractTokens.get(materialId) ?? 0) !== token) {
      return
    }
    if (job === null) {
      state.status = "queued"
      state.message = "任务已受理，正在等待状态更新…"
      if (Date.now() - startedAt >= EXTRACT_POLL_DEADLINE_MS) {
        state.message = "任务仍在等待或处理中，可稍后刷新材料查看结果。"
        state.active = false
        return
      }
      scheduleExtractPoll(
        materialId,
        () => void pollExtractJob(materialId, jobId, token, startedAt, Math.min(EXTRACT_POLL_MAX_MS, Math.round(delay * 1.5))),
        delay,
      )
      return
    }
    state.status = job.status
    if (job.status === "queued") {
      if (job.authorized !== true) {
        state.active = false
        state.error = "任务尚未获得授权，请刷新后重新确认授权。"
        await loadMaterials(true)
        return
      }
      state.message = "已授权，等待识别…"
      if (Date.now() - startedAt >= EXTRACT_POLL_DEADLINE_MS) {
        state.message = "任务仍在等待或处理中，可稍后刷新材料查看结果。"
        state.active = false
        return
      }
      scheduleExtractPoll(
        materialId,
        () => void pollExtractJob(materialId, jobId, token, startedAt, Math.min(EXTRACT_POLL_MAX_MS, Math.round(delay * 1.5))),
        delay,
      )
      return
    }
    if (job.status === "running") {
      state.message = "正在识别…"
      if (Date.now() - startedAt >= EXTRACT_POLL_DEADLINE_MS) {
        state.message = "任务仍在等待或处理中，可稍后刷新材料查看结果。"
        state.active = false
        return
      }
      scheduleExtractPoll(
        materialId,
        () => void pollExtractJob(materialId, jobId, token, startedAt, Math.min(EXTRACT_POLL_MAX_MS, Math.round(delay * 1.5))),
        delay,
      )
      return
    }
    if (job.status === "succeeded") {
      state.message = "智能识别已完成，材料状态已刷新。"
      state.active = false
      await loadMaterials(true)
      return
    }
    state.active = false
    const phase = jobAuthorizationPhase(job, aiStatus.value)
    state.error =
      jobPhaseHint(phase, "material", job, aiStatus.value) ??
      `智能识别${JOB_STATUS_TEXT[job.status]}，可稍后重试。`
    await loadMaterials(true)
  } catch (err) {
    if ((extractTokens.get(materialId) ?? 0) === token) {
      state.error = describeApiError(err)
      state.active = false
    }
  }
}

async function authorizeOrCreateRecognition(material: Material): Promise<void> {
  const state = ensureExtractState(material.id)
  const currentJob = material.latest_job ?? null
  const phase = jobAuthorizationPhase(currentJob, aiStatus.value)
  const hasActiveQueuedJob =
    currentJob !== null &&
    currentJob.task_type === "extract_material" &&
    currentJob.status === "queued"
  let jobId = hasActiveQueuedJob && (phase === "unauthorized" || phase === "stale") ? currentJob.id : ""

  if (jobId === "") {
    let idempotencyKey = pendingExtractKeys.get(material.id)
    if (idempotencyKey === undefined) {
      idempotencyKey = crypto.randomUUID()
      pendingExtractKeys.set(material.id, idempotencyKey)
    }
    const created = await apiRequest<{ job_id: string; replayed: boolean }>({
      method: "POST",
      path: `/materials/${material.id}/extract`,
      headers: { "Idempotency-Key": idempotencyKey },
      body: props.pid === "" ? undefined : { property_id: props.pid },
    })
    if (created.body === null) {
      throw new Error("识别任务响应为空，请重试。")
    }
    jobId = created.body.job_id
    pendingExtractKeys.delete(material.id)
    if (created.body.replayed) {
      state.message = "已有识别任务，正在确认授权状态…"
    }
  }

  await apiRequest<JobAuthorizationResult>({
    method: "POST",
    path: `/jobs/${jobId}/authorize`,
  })
  state.jobId = jobId
  state.status = "queued"
  state.active = true
  state.error = null
  state.message = "已授权，等待识别…"
  const token = (extractTokens.get(material.id) ?? 0) + 1
  extractTokens.set(material.id, token)
  clearExtractTimer(material.id)
  scheduleExtractPoll(
    material.id,
    () => void pollExtractJob(material.id, jobId, token, Date.now(), EXTRACT_POLL_INITIAL_MS),
    EXTRACT_POLL_INITIAL_MS,
  )
}

async function confirmAuthorize(): Promise<void> {
  const material = authorizeDialogMaterial.value
  if (authorizeDialog.submitting || material === null) {
    return
  }
  authorizeDialog.submitting = true
  authorizeDialog.error = null
  try {
    await authorizeOrCreateRecognition(material)
    authorizeDialog.open = false
    authorizeDialog.materialId = null
    authorizeDialog.error = null
  } catch (err) {
    authorizeDialog.error = isConflictError(err)
      ? "任务状态已变化，请刷新材料后重试。"
      : describeApiError(err)
    await loadMaterials(true)
  } finally {
    authorizeDialog.submitting = false
  }
}

function onUploaded(material: Material): void {
  const feedback = materialUploadFeedback(material)
  if (isImageMaterial(material)) {
    ElMessage.success(feedback)
  } else if (material.parse_status === "parse_failed") {
    ElMessage.warning(feedback)
  } else {
    ElMessage.success(feedback)
  }
  refreshMaterials()
}

function onDeleted(materialId: string): void {
  if (detailId.value === materialId) {
    detailId.value = null
  }
  if (linkId.value === materialId) {
    linkId.value = null
  }
  refreshMaterials()
}

function openDetail(material: Material): void {
  detailId.value = material.id
}

function openLink(material: Material): void {
  linkId.value = material.id
}

function openDelete(material: Material): void {
  deleteId.value = material.id
}

function closeDetail(): void {
  detailId.value = null
}

function closeLink(): void {
  linkId.value = null
}

function closeDelete(): void {
  deleteId.value = null
}

watch(
  () => props.pid,
  () => {
    requestSeq += 1
    resetMaterialPolling()
    materials.value = []
    loading.value = false
    refreshing.value = false
    error.value = null
    for (const key of Object.keys(extractStates)) {
      delete extractStates[key]
    }
    extractTokens.clear()
    pendingExtractKeys.clear()
    clearAllExtractTimers()
    authorizeDialog.open = false
    authorizeDialog.materialId = null
    authorizeDialog.submitting = false
    authorizeDialog.error = null
    detailId.value = null
    linkId.value = null
    deleteId.value = null
    void loadMaterials()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  requestSeq += 1
  materialPoller.stop()
  clearAllExtractTimers()
  for (const materialId of Array.from(extractTokens.keys())) {
    extractTokens.set(materialId, (extractTokens.get(materialId) ?? 0) + 1)
  }
})
</script>

<template>
  <div class="materials-tab">
    <MaterialUploadPanel :pid="pid" @uploaded="onUploaded" />

    <header class="list-head">
      <h4 class="list-title">文件列表</h4>
      <div class="list-head-right">
        <span
          v-if="pollPaused && hasActiveRecognitionJobs"
          class="poll-paused-hint"
          data-testid="material-poll-paused"
        >
          自动刷新已暂停
        </span>
        <el-button size="small" :loading="refreshing" @click="refreshMaterials">刷新</el-button>
      </div>
    </header>

    <p v-if="loading" class="materials-loading">正在加载材料…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="材料列表加载失败，请重试。"
      @retry="loadMaterials()"
    />

    <template v-else>
      <EmptyState
        v-if="activeMaterials.length === 0 && deletedMaterials.length === 0"
        title="暂无材料"
        description="这套房还没有引用材料；可在上方上传文件或粘贴文本。"
        compact
      />

      <EmptyState
        v-else-if="activeMaterials.length === 0"
        title="暂无有效材料"
        description="当前只有已删除材料；如需使用请重新上传。"
        compact
      />

      <div v-else class="material-list">
        <article v-for="material in activeMaterials" :key="material.id" class="material-card">
          <header class="material-head">
            <div class="material-heading">
              <h5 class="material-name">{{ material.original_filename }}</h5>
              <p class="material-meta">
                {{ materialFormatLabel(material) }} · {{ formatMaterialSize(material.byte_size) }} ·
                {{ formatDateTime(material.created_at) }}
              </p>
            </div>
            <MaterialStatusBadge :material="material" />
          </header>

          <p
            v-if="material.parse_status === 'parse_failed'"
            class="material-parse-error"
            data-testid="material-parse-failure"
          >
            {{ safeParseFailureText(material.parse_error) }}
          </p>

          <template v-if="viewFor(material) !== null">
            <div class="material-recognition">
              <StatusBadge
                :text="viewFor(material)?.label ?? ''"
                :tone="viewFor(material)?.tone ?? 'neutral'"
                data-testid="material-recognition-status"
              />
            </div>
            <p
              v-if="materialStatusHint(material) ?? viewFor(material)?.hint"
              class="material-recognition-hint"
              :class="{ 'material-recognition-hint-queued': viewFor(material)?.kind === 'authorized_waiting' }"
              data-testid="material-recognition-hint"
            >
              {{ materialStatusHint(material) ?? viewFor(material)?.hint }}
            </p>
          </template>

          <p v-if="extractStateText(material) !== ''" class="material-job">
            重新识别：{{ extractStateText(material) }}
          </p>
          <p v-if="extractStates[material.id]?.error" class="material-parse-error">
            {{ extractStates[material.id]?.error }}
          </p>

          <div class="material-actions">
            <el-button size="small" text type="primary" @click="openDetail(material)">查看详情</el-button>
            <el-button size="small" @click="openLink(material)">关联</el-button>
            <el-button
              v-if="canOfferReextract(material)"
              size="small"
              :loading="extractStates[material.id]?.active === true"
              :disabled="!materialActionable(material)"
              data-testid="material-recognition-action"
              @click="openAuthorizeDialog(material)"
            >
              {{ materialActionLabel(material) }}
            </el-button>
            <el-button size="small" text type="danger" @click="openDelete(material)">
              删除
            </el-button>
          </div>
        </article>
      </div>

      <!-- B-05-1：墓碑材料独立展示，不与有效材料混排；不提供恢复/关联/重新提取入口。 -->
      <section v-if="deletedMaterials.length > 0" class="deleted-section" aria-label="已删除材料">
        <header class="deleted-head">
          <h4 class="deleted-title">已删除材料（{{ deletedMaterials.length }}）</h4>
          <p class="deleted-desc">
            仅保留记录，不能恢复、重新关联或重新提取；如需继续使用请重新上传。
          </p>
        </header>
        <div class="material-list">
          <article
            v-for="material in deletedMaterials"
            :key="material.id"
            class="material-card material-card-deleted"
          >
            <header class="material-head">
              <div class="material-heading">
                <h5 class="material-name">{{ material.original_filename }}</h5>
                <p class="material-meta">
                  {{ materialFormatLabel(material) }} · {{ formatMaterialSize(material.byte_size) }} ·
                  创建于 {{ formatDateTime(material.created_at) }}
                </p>
              </div>
              <MaterialStatusBadge :material="material" />
            </header>
            <p class="deleted-note">已删除材料不再提供原文。</p>
            <div class="material-actions">
              <el-button size="small" @click="openDetail(material)">查看详情</el-button>
            </div>
          </article>
        </div>
      </section>
    </template>

    <MaterialDetailDrawer
      :material="detailMaterial"
      :property-name="props.propertyName"
      :ai-status="aiStatus"
      @close="closeDetail"
    />

    <MaterialLinkDialog
      :material="linkMaterial"
      :pid="pid"
      @close="closeLink"
      @changed="refreshMaterials"
    />

    <MaterialDeleteDialog
      :material="deleteMaterial"
      @close="closeDelete"
      @deleted="onDeleted"
      @refresh="loadMaterials(true)"
    />

    <AiAuthorizeDialog
      :open="authorizeDialog.open"
      context="material"
      :ai-status="aiStatus"
      :job="authorizeDialogJob"
      :submitting="authorizeDialog.submitting"
      :error="authorizeDialog.error"
      :status-loading="aiRuntimeState.loading"
      @cancel="closeAuthorizeDialog"
      @confirm="confirmAuthorize"
    />
  </div>
</template>

<style scoped>
.materials-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--rm-border);
}

.list-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 14px;
  font-weight: 700;
}

.list-head-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.poll-paused-hint {
  color: var(--rm-text-muted);
  font-size: 11.5px;
}

.materials-loading {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
}

.material-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.material-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface);
  box-shadow: var(--rm-shadow-card);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.material-card:hover {
  border-color: var(--rm-primary-border);
  box-shadow: var(--rm-shadow-hover);
}

.material-card-deleted {
  background: var(--rm-surface-subtle);
  box-shadow: none;
}

.deleted-section {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding-top: 8px;
  border-top: 1px solid var(--rm-border);
}

.deleted-head {
  min-width: 0;
}

.deleted-title {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
  font-weight: 650;
}

.deleted-desc {
  margin: 3px 0 0;
  color: var(--rm-text-muted);
  font-size: 11.5px;
  line-height: 1.5;
}

.deleted-note {
  margin: 0;
  color: var(--rm-text-muted);
  font-size: 11.5px;
  line-height: 1.5;
}

.material-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.material-heading {
  min-width: 0;
}

.material-name {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 13.5px;
  font-weight: 650;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.material-meta {
  margin: 2px 0 0;
  color: var(--rm-text-secondary);
  font-size: 11px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.material-recognition {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 2px;
}

.material-recognition-hint {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 11.5px;
  line-height: 1.55;
}

.material-recognition-hint-queued {
  max-width: 760px;
}

.material-job {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 11.5px;
}

.material-parse-error {
  margin: 0;
  color: var(--rm-danger);
  font-size: 11.5px;
  line-height: 1.5;
}

.material-actions {
  display: flex;
  align-items: center;
  gap: 3px;
  flex-wrap: wrap;
  margin-top: 0;
  padding-top: 6px;
  border-top: 1px solid var(--rm-border-soft);
}

@media (max-width: 768px) {
  .material-head {
    flex-direction: column;
  }

  .material-actions {
    width: 100%;
  }

  .material-actions :deep(.el-button) {
    flex: 1;
    min-height: 34px;
  }
}

@media (max-width: 480px) {
  .material-actions :deep(.el-button) {
    flex: 1 1 calc(50% - 6px);
  }

  .material-name {
    font-size: 13.5px;
  }

  .material-meta {
    font-size: 11.5px;
  }

  .material-head {
    gap: 8px;
  }
}
</style>
