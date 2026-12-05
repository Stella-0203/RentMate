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
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import { formatMaterialSize } from "../../utils/materials"
import {
  verificationDispositionTone,
  verificationTaskStatusTone,
  verificationTextMatchTone,
  VERIFICATION_TASK_STATUS_TEXT,
} from "../../utils/verifications"
import {
  VERIFICATION_DISPOSITION_TEXT,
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
import type {
  Material,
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

let tasksSeq = 0
let taskSeq = 0
let materialSeq = 0

const taskItemCount = computed(() => task.value?.items.length ?? 0)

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

async function selectTask(id: string): Promise<void> {
  selectedId.value = id
  syncQuery(id)
  taskSeq += 1
  const seq = taskSeq
  task.value = null
  taskError.value = null
  taskLoading.value = true
  itemId.value = null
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
  if (!item.found) {
    return item.display_hint?.trim() || "未检索到相关条款"
  }
  return item.excerpt?.trim() || item.display_hint?.trim() || "已检索到条款"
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
})
</script>

<template>
  <div class="verifications-tab">
    <header class="verifications-head">
      <div class="head-main">
        <h4 class="head-title">核对任务与十项</h4>
        <p class="head-desc">
          按固定十项查看合同摘录、档案值与有资格条目；处置不改档案，不给法律结论。
        </p>
      </div>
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
              </div>
              <span class="detail-readonly">逐项可处置</span>
            </header>

            <section class="material-card" aria-label="合同材料">
              <div class="material-head">
                <h5 class="section-title">合同材料</h5>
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
                  {{ material.mime_type }} · {{ formatMaterialSize(material.byte_size) }} ·
                  {{ material.origin === "contract" ? "合同" : "材料" }}
                </p>
                <div class="material-actions">
                  <el-button size="small" @click="materialDrawer = material">查看合同材料</el-button>
                </div>
              </template>
            </section>

            <p class="section-desc">
              逐项展示合同摘录、档案有效值与证据；未检索到条款只写“未检索到相关条款”，
              档案待确认只写“档案信息待确认，无法对照”。本页不修改档案。
            </p>

            <EmptyState
              v-if="task.items.length === 0"
              title="暂无核对项"
              description="任务未返回十项，可能仍在处理中；不在此补造核对项。"
              compact
            />

            <ul v-else class="item-list">
              <li v-for="item in task.items" :key="item.id" class="item-row">
                <button type="button" class="item-main" @click="itemId = item.id">
                  <span class="item-head">
                    <span class="item-name">{{ VERIFICATION_ITEM_CODE_TEXT[item.item_code] }}</span>
                    <StatusBadge
                      :text="VERIFICATION_DISPOSITION_TEXT[item.disposition]"
                      :tone="verificationDispositionTone(item.disposition)"
                    />
                    <StatusBadge
                      v-if="item.text_match"
                      :text="VERIFICATION_TEXT_MATCH_TEXT[item.text_match]"
                      :tone="verificationTextMatchTone(item.text_match)"
                    />
                  </span>
                  <span class="item-preview">{{ itemPreview(item) }}</span>
                  <span class="item-meta">
                    <template v-if="item.archive_value">档案值：{{ item.archive_value }} · </template>
                    证据 {{ itemEvidenceCount(item) }} 条
                  </span>
                </button>
                <span class="item-action">查看详情</span>
              </li>
            </ul>

            <p class="section-note">
              处置状态与备注来自核对任务；接受、修改、忽略、手填摘录只记录你的判断，
              不修改档案，也不构成合同效力或签约安全结论。{{ createdJobId !== null ? " 本次核对任务已受理，任务详情可在“任务”入口查询。" : "" }}
            </p>
          </template>
        </section>
      </div>
    </template>

    <VerificationItemDrawer
      :item-id="itemId"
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
  </div>
</template>

<style scoped>
.verifications-tab {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.verifications-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.head-title {
  margin: 0 0 4px;
  font-size: 15px;
  color: #111827;
}

.head-desc {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
  line-height: 1.6;
}

.head-actions {
  display: flex;
  gap: 8px;
}

.deferred-note {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.section-note {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.state-loading {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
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
  padding: 12px;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #fbfcfe;
}

.list-title {
  margin: 0;
  font-size: 13px;
  color: #374151;
}

.task-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #ffffff;
  text-align: left;
  font: inherit;
  cursor: pointer;
}

.task-item:hover {
  border-color: #9cc3fb;
}

.task-item-active {
  border-color: #3987f6;
  box-shadow: 0 0 0 1px rgba(57, 135, 246, 0.2);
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
  color: #111827;
}

.task-item-meta {
  font-size: 12px;
  color: #9ca3af;
}

.task-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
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
  color: #111827;
}

.detail-meta {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.detail-readonly {
  font-size: 12px;
  color: #9ca3af;
}

.material-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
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
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}

.material-name {
  margin: 0;
  font-size: 13px;
  color: #111827;
}

.material-meta {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
}

.material-actions {
  margin-top: 4px;
}

.section-desc {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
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
  border: 1px solid #e4e7ed;
  border-radius: 6px;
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
  background: #f8fbff;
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
  color: #111827;
}

.item-preview {
  font-size: 13px;
  color: #374151;
  line-height: 1.5;
  word-break: break-word;
}

.item-meta {
  font-size: 12px;
  color: #9ca3af;
}

.item-action {
  display: flex;
  align-items: center;
  padding: 0 12px;
  border-left: 1px solid #f1f5f9;
  font-size: 12px;
  color: #2e6cc5;
  white-space: nowrap;
}

@media (max-width: 900px) {
  .verifications-layout {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 768px) {
  .item-row {
    flex-direction: column;
  }

  .item-action {
    justify-content: flex-end;
    padding: 8px 10px;
    border-left: 0;
    border-top: 1px solid #f1f5f9;
  }
}
</style>
