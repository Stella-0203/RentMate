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
import { describeApiError, isConflictError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { formatMaterialSize, isImageMaterial } from "../../utils/materials"
import {
  JOB_STATUS_TEXT,
  MATERIAL_LINK_TARGET_TYPE_TEXT,
  MATERIAL_ORIGIN_TEXT,
} from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import MaterialDeleteDialog from "./MaterialDeleteDialog.vue"
import MaterialDetailDrawer from "./MaterialDetailDrawer.vue"
import MaterialLinkDialog from "./MaterialLinkDialog.vue"
import MaterialStatusBadge from "./MaterialStatusBadge.vue"
import MaterialUploadPanel from "./MaterialUploadPanel.vue"
import type { Job, JobStatus, Material, MaterialImpact, MaterialLink } from "../../types/api"

const props = defineProps<{ pid: string }>()

interface ImpactState {
  impact: MaterialImpact | null
  loading: boolean
  error: string | null
}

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
const impactStates = reactive<Record<string, ImpactState>>({})
const extractStates = reactive<Record<string, ExtractState>>({})

const detailId = ref<string | null>(null)
const linkId = ref<string | null>(null)
const deleteId = ref<string | null>(null)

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

function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

function ensureImpactState(materialId: string): ImpactState {
  let state = impactStates[materialId]
  if (state === undefined) {
    state = { impact: null, loading: false, error: null }
    impactStates[materialId] = state
  }
  return state
}

async function loadImpacts(list: Material[], seq: number): Promise<void> {
  await Promise.all(
    list.map(async (material) => {
      const state = ensureImpactState(material.id)
      state.loading = true
      state.error = null
      try {
        const response = await apiRequest<MaterialImpact>({
          path: `/materials/${material.id}/impact`,
        })
        if (seq !== requestSeq) {
          return
        }
        if (response.body === null) {
          state.error = "引用信息为空，请重试"
          state.impact = null
          return
        }
        state.impact = response.body
      } catch (err) {
        if (seq !== requestSeq) {
          return
        }
        state.impact = null
        state.error = describeApiError(err)
      } finally {
        if (seq === requestSeq) {
          state.loading = false
        }
      }
    }),
  )
}

async function loadMaterials(silent = false): Promise<void> {
  if (props.pid === "") {
    error.value = "缺少房源标识，无法加载材料"
    materials.value = []
    loading.value = false
    refreshing.value = false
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
    const ids = new Set(materials.value.map((material) => material.id))
    for (const key of Object.keys(impactStates)) {
      if (!ids.has(key)) {
        delete impactStates[key]
      }
    }
    await loadImpacts(activeMaterials.value, seq)
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    if (silent) {
      ElMessage.error(describeApiError(err))
    } else {
      materials.value = []
      error.value = describeApiError(err)
    }
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

function reloadImpact(material: Material): void {
  void loadImpacts([material], requestSeq)
}

function linkLabel(link: MaterialLink): string {
  const label = link.label?.trim() ?? ""
  if (label !== "") {
    return label
  }
  return `${MATERIAL_LINK_TARGET_TYPE_TEXT[link.target_type]} #${link.target_id.slice(0, 8)}`
}

function impactSummary(material: Material): string {
  if (material.is_deleted) {
    return "已删除（引用已失效）"
  }
  const state = impactStates[material.id]
  if (state === undefined || (state.loading && state.impact === null)) {
    return "正在读取引用…"
  }
  if (state.error !== null) {
    return "引用信息不可用"
  }
  const links = state.impact?.links ?? []
  if (links.length === 0) {
    return "暂无引用"
  }
  const labels = links.map(linkLabel)
  const shown = labels.slice(0, 3).join("、")
  return `引用 ${links.length} 项：${shown}${labels.length > 3 ? "…" : ""}`
}

function impactHasError(material: Material): boolean {
  return impactStates[material.id]?.error !== null && impactStates[material.id]?.error !== undefined
}

function jobText(material: Material): string {
  const job = material.latest_job
  if (job === undefined || job === null) {
    return ""
  }
  return `任务：${JOB_STATUS_TEXT[job.status]} · 第 ${job.attempt} / ${job.max_attempts} 次`
}

/* ---------------------------------------------------------------------------
 * F05 手动重新提取
 *
 * 契约：POST /materials/{mid}/extract（Idempotency-Key）→ 202/200 {job_id, replayed}；
 * 任务状态复用 GET /jobs/{job_id} 轮询。重新提取与重新上传严格区分：
 * 不创建新材料记录、不恢复墓碑材料、不绕过来源有效性。
 * ------------------------------------------------------------------------- */

const EXTRACT_POLL_INITIAL_MS = 800
const EXTRACT_POLL_MAX_MS = 8000
const EXTRACT_POLL_DEADLINE_MS = 30000

const extractTokens = new Map<string, number>()

function ensureExtractState(materialId: string): ExtractState {
  let state = extractStates[materialId]
  if (state === undefined) {
    state = { active: false, jobId: null, status: null, message: null, error: null }
    extractStates[materialId] = state
  }
  return state
}

function canReextract(material: Material): boolean {
  if (material.is_deleted || isImageMaterial(material)) {
    return false
  }
  const state = extractStates[material.id]
  if (state !== undefined && state.active) {
    return false
  }
  const job = material.latest_job
  return !(job !== undefined && job !== null && (job.status === "queued" || job.status === "running"))
}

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
    const response = await apiRequest<Job>({ path: `/jobs/${jobId}` })
    if ((extractTokens.get(materialId) ?? 0) !== token) {
      return
    }
    if (response.body === null) {
      state.error = "提取任务响应为空，请稍后刷新材料。"
      state.active = false
      return
    }
    const job = response.body
    state.status = job.status
    if (job.status === "queued" || job.status === "running") {
      state.message = "正在处理…"
      if (Date.now() - startedAt >= EXTRACT_POLL_DEADLINE_MS) {
        state.message = "任务仍在处理中，可稍后刷新材料查看结果。"
        state.active = false
        return
      }
      setTimeout(
        () => void pollExtractJob(materialId, jobId, token, startedAt, Math.min(EXTRACT_POLL_MAX_MS, Math.round(delay * 1.5))),
        delay,
      )
      return
    }
    if (job.status === "succeeded") {
      state.message = "提取任务已完成，材料状态已刷新。"
      state.active = false
      await loadMaterials(true)
      return
    }
    state.active = false
    state.error =
      job.error_message?.trim() ||
      `提取任务${JOB_STATUS_TEXT[job.status]}，可稍后重试。`
    await loadMaterials(true)
  } catch (err) {
    if ((extractTokens.get(materialId) ?? 0) === token) {
      state.error = describeApiError(err)
      state.active = false
    }
  }
}

async function reextract(material: Material): Promise<void> {
  if (!canReextract(material)) {
    return
  }
  const confirmed = await confirmAction({
    title: "重新提取材料",
    message:
      "重新提取只针对当前材料，不会创建新的材料记录，也不会恢复已删除材料；" +
      "提取结果仍需你逐条确认，不会自动写入档案。是否继续？",
    confirmText: "重新提取",
    cancelText: "取消",
  })
  if (!confirmed) {
    return
  }
  const state = ensureExtractState(material.id)
  const token = (extractTokens.get(material.id) ?? 0) + 1
  extractTokens.set(material.id, token)
  state.active = true
  state.jobId = null
  state.status = null
  state.message = "正在提交重新提取…"
  state.error = null
  try {
    const response = await apiRequest<{ job_id: string; replayed: boolean }>({
      method: "POST",
      path: `/materials/${material.id}/extract`,
      headers: { "Idempotency-Key": crypto.randomUUID() },
    })
    if ((extractTokens.get(material.id) ?? 0) !== token) {
      return
    }
    if (response.body === null) {
      state.error = "提取任务响应为空，请重试。"
      state.active = false
      return
    }
    state.jobId = response.body.job_id
    state.status = "queued"
    state.message = response.body.replayed
      ? "已有提取任务在处理中，继续跟踪状态…"
      : "提取任务已受理，正在跟踪状态…"
    setTimeout(
      () => void pollExtractJob(material.id, response.body?.job_id ?? "", token, Date.now(), EXTRACT_POLL_INITIAL_MS),
      EXTRACT_POLL_INITIAL_MS,
    )
  } catch (err) {
    if (isConflictError(err)) {
      state.error = "材料已删除或状态不允许重新提取。"
    } else {
      state.error = describeApiError(err)
    }
    state.active = false
  }
}

function onUploaded(material: Material): void {
  if (isImageMaterial(material)) {
    ElMessage.success("图片已保存（不解析）；材料列表已更新")
  } else {
    ElMessage.success("材料已上传，处理任务已受理；解析状态以列表为准")
  }
  void loadMaterials(true)
}

function onDeleted(materialId: string): void {
  if (detailId.value === materialId) {
    detailId.value = null
  }
  if (linkId.value === materialId) {
    linkId.value = null
  }
  void loadMaterials(true)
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
    materials.value = []
    loading.value = false
    refreshing.value = false
    error.value = null
    for (const key of Object.keys(impactStates)) {
      delete impactStates[key]
    }
    for (const key of Object.keys(extractStates)) {
      delete extractStates[key]
    }
    extractTokens.clear()
    detailId.value = null
    linkId.value = null
    deleteId.value = null
    void loadMaterials()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  requestSeq += 1
  for (const materialId of Array.from(extractTokens.keys())) {
    extractTokens.set(materialId, (extractTokens.get(materialId) ?? 0) + 1)
  }
})
</script>

<template>
  <div class="materials-tab">
    <header class="materials-head">
      <div class="materials-heading">
        <h4 class="materials-title">有效材料（{{ activeMaterials.length }}）</h4>
        <p class="materials-desc">
          材料属于当前计划；上传/粘贴后自动关联当前房源。上传成功只代表已受理，
          解析/提取状态以任务状态为准，不代表 Agent 已完成解析。同一文件可再次上传，
          会创建新的材料记录；“重新提取”只针对现有材料，不创建新材料记录，也不能恢复已删除材料。
          已删除材料只保留墓碑记录，不能恢复或重新建立引用。
        </p>
      </div>
      <el-button size="small" :loading="refreshing" @click="loadMaterials(true)">刷新</el-button>
    </header>

    <MaterialUploadPanel :pid="pid" @uploaded="onUploaded" />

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
        description="当前只保留已删除材料；如仍需使用，请重新上传文件创建新的材料记录。"
        compact
      />

      <div v-else class="material-list">
        <article v-for="material in activeMaterials" :key="material.id" class="material-card">
          <header class="material-head">
            <div class="material-heading">
              <h5 class="material-name">{{ material.original_filename }}</h5>
              <p class="material-meta">
                {{ material.mime_type }} · {{ formatMaterialSize(material.byte_size) }} ·
                {{ MATERIAL_ORIGIN_TEXT[material.origin] }} · {{ formatDateTime(material.created_at) }}
              </p>
            </div>
            <MaterialStatusBadge :material="material" />
          </header>

          <p v-if="jobText(material) !== ''" class="material-job">{{ jobText(material) }}</p>
          <p v-if="extractStateText(material) !== ''" class="material-job">
            重新提取：{{ extractStateText(material) }}
          </p>
          <p v-if="extractStates[material.id]?.error" class="material-parse-error">
            {{ extractStates[material.id]?.error }}
          </p>
          <p v-if="material.parse_error" class="material-parse-error">{{ material.parse_error }}</p>

          <p class="material-links" :class="{ 'material-links-error': impactHasError(material) }">
            {{ impactSummary(material) }}
            <el-button
              v-if="impactHasError(material)"
              size="small"
              text
              @click="reloadImpact(material)"
            >
              重试
            </el-button>
          </p>

          <div class="material-actions">
            <el-button size="small" @click="openDetail(material)">查看详情</el-button>
            <el-button size="small" @click="openLink(material)">关联</el-button>
            <el-button
              v-if="!isImageMaterial(material)"
              size="small"
              :loading="extractStates[material.id]?.active === true"
              :disabled="!canReextract(material)"
              @click="reextract(material)"
            >
              重新提取
            </el-button>
            <el-button size="small" type="danger" plain @click="openDelete(material)">
              删除
            </el-button>
          </div>
        </article>
      </div>

      <!-- B-05-1：墓碑材料独立展示，不与有效材料混排；不提供恢复/关联/重新提取入口。 -->
      <section v-if="deletedMaterials.length > 0" class="deleted-section" aria-label="已删除材料">
        <header class="deleted-head">
          <h4 class="deleted-title">
            已删除材料（当前接口可见 {{ deletedMaterials.length }} 条）
          </h4>
          <p class="deleted-desc">
            当前仅展示接口返回的部分已删除材料，不代表完整删除历史。已删除材料只保留墓碑记录，
            不能恢复、重新关联或从该材料重新提取；如需继续使用，请重新上传文件创建新的材料记录。
            完整删除材料列表与删除时间待接口支持。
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
                  {{ material.mime_type }} · {{ formatMaterialSize(material.byte_size) }} ·
                  {{ MATERIAL_ORIGIN_TEXT[material.origin] }} · 创建于
                  {{ formatDateTime(material.created_at) }}
                </p>
              </div>
              <MaterialStatusBadge :material="material" />
            </header>
            <p class="deleted-note">
              已删除材料不再提供原文；删除时间当前接口未提供。
            </p>
            <div class="material-actions">
              <el-button size="small" @click="openDetail(material)">查看详情</el-button>
            </div>
          </article>
        </div>
      </section>
    </template>

    <MaterialDetailDrawer :material="detailMaterial" @close="closeDetail" />

    <MaterialLinkDialog
      :material="linkMaterial"
      :pid="pid"
      @close="closeLink"
      @changed="loadMaterials(true)"
    />

    <MaterialDeleteDialog
      :material="deleteMaterial"
      @close="closeDelete"
      @deleted="onDeleted"
      @refresh="loadMaterials(true)"
    />
  </div>
</template>

<style scoped>
.materials-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.materials-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-bottom: 10px;
  border-bottom: 1px solid #e5e7eb;
}

.materials-heading {
  min-width: 0;
}

.materials-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: #111827;
}

.materials-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.materials-loading {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
}

.material-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.material-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid #e5e7eb;
  border-radius: 4px;
  background: #ffffff;
}

.material-card-deleted {
  background: #fafafa;
}

.deleted-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid #e5e7eb;
}

.deleted-head {
  min-width: 0;
}

.deleted-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #b91c1c;
}

.deleted-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.deleted-note {
  margin: 0;
  font-size: 12px;
  color: #b91c1c;
  line-height: 1.6;
}

.material-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.material-heading {
  min-width: 0;
}

.material-name {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  overflow-wrap: anywhere;
}

.material-meta {
  margin: 4px 0 0;
  font-size: 11px;
  color: #6b7280;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.material-job {
  margin: 0;
  font-size: 12px;
  color: #4b5563;
}

.material-parse-error {
  margin: 0;
  font-size: 12px;
  color: #b91c1c;
  line-height: 1.6;
}

.material-links {
  margin: 0;
  font-size: 12px;
  color: #4b5563;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.material-links-error {
  color: #b91c1c;
}

.material-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 2px;
}

@media (max-width: 768px) {
  .materials-head {
    align-items: stretch;
    flex-direction: column;
  }

  .material-head {
    flex-direction: column;
  }

  .material-actions {
    width: 100%;
  }

  .material-actions :deep(.el-button) {
    flex: 1;
  }
}
</style>
