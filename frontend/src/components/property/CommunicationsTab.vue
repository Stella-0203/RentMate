<script setup lang="ts">
/**
 * F22 沟通列表 + F23 沟通详情
 *
 * F22：GET/POST /properties/{pid}/communications；新建时保存原文与附件材料引用。
 * F23：GET /communications/{cid}；POST /communications/{cid}/versions；
 *      版本切换、原文与附件查看、候选条目五档处置（子组件）。
 *
 * 版本只追加不覆盖；历史版本内容不参与新的提取，旧版本原文保留。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { COMMUNICATION_CHANNEL_TEXT } from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import CommunicationClaimsPanel from "./CommunicationClaimsPanel.vue"
import CommunicationCreateDialog from "./CommunicationCreateDialog.vue"
import MaterialDetailDrawer from "./MaterialDetailDrawer.vue"
import MaterialStatusBadge from "./MaterialStatusBadge.vue"
import type { Communication, CommunicationVersion, Material } from "../../types/api"

const props = defineProps<{ pid: string }>()

const route = useRoute()
const router = useRouter()

const communications = ref<Communication[]>([])
const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)

const selectedId = ref<string | null>(null)
const selectedCommunication = ref<Communication | null>(null)
const selectedVersionId = ref<string | null>(null)

const createOpen = ref(false)

const newVersionContent = ref("")
const versionSubmitting = ref(false)
const versionError = ref<string | null>(null)

const attachmentId = ref<string | null>(null)

let requestSeq = 0

function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

function channelLabel(communication: Communication): string {
  return communication.channel === null || communication.channel === undefined
    ? "未填写方式"
    : COMMUNICATION_CHANNEL_TEXT[communication.channel]
}

function normalizeVersions(communication: Communication): CommunicationVersion[] {
  const map = new Map<string, CommunicationVersion>()
  for (const version of communication.versions ?? []) {
    map.set(version.id, version)
  }
  if (!map.has(communication.current_version.id)) {
    map.set(communication.current_version.id, communication.current_version)
  }
  return Array.from(map.values()).sort((left, right) => left.version_no - right.version_no)
}

const versions = computed<CommunicationVersion[]>(() =>
  selectedCommunication.value === null ? [] : normalizeVersions(selectedCommunication.value),
)

const selectedVersion = computed<CommunicationVersion | null>(() => {
  const id = selectedVersionId.value
  if (id === null) {
    return null
  }
  return versions.value.find((version) => version.id === id) ?? null
})

const isCurrentVersion = computed(
  () => selectedVersion.value !== null && selectedVersion.value.id === selectedCommunication.value?.current_version.id,
)

const attachmentMaterial = computed<Material | null>(() => {
  if (attachmentId.value === null) {
    return null
  }
  return (
    selectedCommunication.value?.attachments?.find(
      (material) => material.id === attachmentId.value,
    ) ?? null
  )
})

function listPreview(communication: Communication): string {
  const content = communication.current_version.content.replace(/\s+/g, " ").trim()
  return content.length > 48 ? `${content.slice(0, 48)}…` : content
}

function sortCommunications(list: Communication[]): Communication[] {
  return [...list].sort((left, right) => {
    const leftTime = Date.parse(left.occurred_at)
    const rightTime = Date.parse(right.occurred_at)
    if (!Number.isFinite(leftTime) || !Number.isFinite(rightTime)) {
      return 0
    }
    return rightTime - leftTime
  })
}

function hasDraft(): boolean {
  return newVersionContent.value.trim() !== ""
}

function queryCommunicationId(): string | null {
  const raw = route.query.communication
  return typeof raw === "string" && raw !== "" ? raw : null
}

function syncQuery(id: string | null): void {
  const current =
    typeof route.query.communication === "string" ? route.query.communication : null
  if (current === id) {
    return
  }
  const query = { ...route.query }
  if (id === null || id === "") {
    delete query.communication
  } else {
    query.communication = id
  }
  void router.replace({ query })
}

function findCommunication(id: string): Communication | null {
  return communications.value.find((communication) => communication.id === id) ?? null
}

function applyCommunication(communication: Communication, preserveVersionSelection = false): void {
  selectedCommunication.value = communication
  const index = communications.value.findIndex((candidate) => candidate.id === communication.id)
  if (index >= 0) {
    communications.value[index] = communication
  }
  const versionIds = new Set(normalizeVersions(communication).map((version) => version.id))
  if (!preserveVersionSelection || selectedVersionId.value === null || !versionIds.has(selectedVersionId.value)) {
    selectedVersionId.value = communication.current_version.id
  }
}

function activateCommunication(id: string, communication?: Communication): void {
  const target = communication ?? findCommunication(id)
  if (target === null) {
    return
  }
  selectedId.value = target.id
  selectedVersionId.value = target.current_version.id
  applyCommunication(target)
  syncQuery(target.id)
  newVersionContent.value = ""
  versionError.value = null
  attachmentId.value = null
}

async function requestSelect(id: string): Promise<void> {
  if (id === selectedId.value) {
    return
  }
  if (hasDraft()) {
    const discard = await confirmAction({
      title: "放弃未保存版本",
      message: "当前有未保存的补充内容，切换沟通后会丢失。",
      confirmText: "放弃内容",
      cancelText: "继续编辑",
    })
    if (!discard) {
      syncQuery(selectedId.value)
      return
    }
  }
  activateCommunication(id)
}

async function loadCommunications(silent = false): Promise<void> {
  if (props.pid === "") {
    error.value = "缺少房源标识，无法加载沟通记录"
    communications.value = []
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
    // 最新契约：沟通列表分页（page/size，默认 20）。逐页拉全，避免只显示第一页。
    const items = await fetchAllPages<Communication>(
      `/properties/${props.pid}/communications`,
      () => seq === requestSeq,
    )
    if (items === null || seq !== requestSeq) {
      return
    }
    communications.value = sortCommunications(
      items.map((communication) => ({ ...communication })),
    )

    const currentId = selectedId.value
    if (currentId !== null) {
      const current = communications.value.find(
        (communication) => communication.id === currentId,
      )
      if (current !== undefined) {
        applyCommunication(current, true)
        return
      }
    }

    const requested = queryCommunicationId()
    const targetId =
      requested !== null &&
      communications.value.some((communication) => communication.id === requested)
        ? requested
        : communications.value[0]?.id ?? null
    if (targetId === null) {
      selectedId.value = null
      selectedCommunication.value = null
      selectedVersionId.value = null
      syncQuery(null)
      return
    }
    activateCommunication(targetId)
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    if (silent) {
      ElMessage.error(describeApiError(err))
    } else {
      communications.value = []
      selectedId.value = null
      selectedCommunication.value = null
      error.value = describeApiError(err)
    }
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

function onCreated(communication: Communication): void {
  communications.value = sortCommunications([communication, ...communications.value])
  activateCommunication(communication.id, communication)
  createOpen.value = false
  ElMessage.success("沟通记录已创建；候选条目由 Agent 提取")
}

async function openCreateDialog(): Promise<void> {
  if (hasDraft()) {
    const discard = await confirmAction({
      title: "放弃未保存版本",
      message: "当前有未保存的补充内容，新建沟通后会丢失。",
      confirmText: "放弃并新建",
      cancelText: "继续编辑",
    })
    if (!discard) {
      return
    }
    newVersionContent.value = ""
    versionError.value = null
  }
  createOpen.value = true
}

async function submitVersion(): Promise<void> {
  const communication = selectedCommunication.value
  if (communication === null || versionSubmitting.value) {
    return
  }
  const content = newVersionContent.value.trim()
  if (content === "") {
    versionError.value = "请填写补充内容"
    return
  }
  if (content.length > 20000) {
    versionError.value = "补充内容不能超过 20000 个字符"
    return
  }
  versionSubmitting.value = true
  versionError.value = null
  try {
    // 契约响应为 Communication；当前后端实际返回新版本 VersionDTO（契约冲突，已记录）。
    // 两种形状都接受：完整沟通记录直接应用，新版本则合并到当前沟通的版本列表。
    const response = await apiRequest<Communication | CommunicationVersion>({
      method: "POST",
      path: `/communications/${communication.id}/versions`,
      body: { content: newVersionContent.value },
    })
    const body = response.body
    if (body === null) {
      versionError.value = "新版本响应为空，请重试"
      return
    }
    // 统一合并：无论返回完整沟通还是单个版本，都把新版本并入现有版本列表，
    // 并用新对象替换选中项，避免 Mock 活引用导致版本页签不刷新。
    const base: Communication = "current_version" in body ? body : communication
    const current: CommunicationVersion = "current_version" in body ? body.current_version : body
    const merged = new Map<string, CommunicationVersion>()
    for (const version of normalizeVersions(base)) {
      merged.set(version.id, { ...version })
    }
    for (const version of normalizeVersions(communication)) {
      if (!merged.has(version.id)) {
        merged.set(version.id, { ...version })
      }
    }
    merged.set(current.id, { ...current })
    const updated: Communication = {
      ...base,
      current_version: { ...current },
      versions: Array.from(merged.values()).sort(
        (left, right) => left.version_no - right.version_no,
      ),
    }
    applyCommunication(updated)
    selectedVersionId.value = current.id
    newVersionContent.value = ""
    ElMessage.success("已保存补充内容；旧版本原文保留")
  } catch (err) {
    versionError.value = describeApiError(err)
  } finally {
    versionSubmitting.value = false
  }
}

function openAttachment(material: Material): void {
  attachmentId.value = material.id
}

function closeAttachment(): void {
  attachmentId.value = null
}

watch(
  () => props.pid,
  () => {
    requestSeq += 1
    communications.value = []
    selectedId.value = null
    selectedCommunication.value = null
    selectedVersionId.value = null
    loading.value = false
    refreshing.value = false
    error.value = null
    versionError.value = null
    newVersionContent.value = ""
    attachmentId.value = null
    void loadCommunications()
  },
  { immediate: true },
)

watch(
  () => route.query.communication,
  (raw) => {
    if (typeof raw !== "string" || raw === "" || raw === selectedId.value) {
      return
    }
    if (!communications.value.some((communication) => communication.id === raw)) {
      return
    }
    void requestSelect(raw)
  },
)

onBeforeRouteUpdate(async (to, from) => {
  if (from.query.tab !== "communications" || to.query.tab === "communications") {
    return true
  }
  if (!hasDraft()) {
    return true
  }
  return await confirmAction({
    title: "离开沟通页",
    message: "当前有未保存的补充内容，离开后会丢失。",
    confirmText: "放弃并离开",
    cancelText: "继续编辑",
  })
})

onBeforeRouteLeave(async () => {
  if (!hasDraft()) {
    return true
  }
  return await confirmAction({
    title: "离开沟通页",
    message: "当前有未保存的补充内容，离开后会丢失。",
    confirmText: "放弃并离开",
    cancelText: "继续编辑",
  })
})

onBeforeUnmount(() => {
  requestSeq += 1
})
</script>

<template>
  <div class="communications-tab">
    <header class="communications-toolbar">
      <h4 class="list-title">沟通记录</h4>
      <div class="head-actions">
        <el-button
          size="small"
          :loading="refreshing"
          :disabled="loading"
          @click="loadCommunications(true)"
        >
          刷新
        </el-button>
        <el-button
          v-if="communications.length > 0 || loading || error !== null"
          size="small"
          type="primary"
          class="rm-brand-btn"
          @click="openCreateDialog"
        >
          新建沟通
        </el-button>
      </div>
    </header>

    <p v-if="loading" class="communications-loading">正在加载沟通记录…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="沟通记录加载失败，请重试。"
      @retry="loadCommunications()"
    />

    <template v-else>
      <EmptyState
        v-if="communications.length === 0"
        title="还没有沟通记录"
        description="记录一次与房东或中介的沟通内容，并附上聊天截图、文件等材料。"
        compact
      >
        <el-button type="primary" class="rm-brand-btn" @click="openCreateDialog">
          新建沟通
        </el-button>
      </EmptyState>

      <div v-else class="communications-layout">
        <aside class="communication-list" aria-label="沟通记录列表">
          <button
            v-for="communication in communications"
            :key="communication.id"
            type="button"
            class="communication-item"
            :class="{ 'communication-item-active': communication.id === selectedId }"
            @click="requestSelect(communication.id)"
          >
            <span class="item-top">
              <span class="item-date">{{ formatDateTime(communication.occurred_at) }}</span>
            </span>
            <span class="item-counterparty">
              {{ communication.counterparty?.trim() || "未填写对象" }} ·
              {{ channelLabel(communication) }}
            </span>
            <span class="item-preview">{{ listPreview(communication) }}</span>
          </button>
        </aside>

        <section
          v-if="selectedCommunication !== null"
          class="communication-detail"
          aria-label="沟通详情"
        >
          <header class="detail-head">
            <div class="detail-heading">
              <h4 class="detail-title">
                {{ selectedCommunication.counterparty?.trim() || "未填写沟通对象" }}
              </h4>
              <p class="detail-meta">
                {{ formatDateTime(selectedCommunication.occurred_at) }} ·
                {{ channelLabel(selectedCommunication) }}
              </p>
            </div>
          </header>

          <section class="detail-section" aria-label="沟通版本">
            <header class="section-head">
              <h5 class="section-title">沟通内容版本</h5>
            </header>

            <div class="version-tabs" role="tablist" aria-label="沟通版本列表">
              <button
                v-for="version in versions"
                :key="version.id"
                type="button"
                class="version-tab"
                :class="{ 'version-tab-active': version.id === selectedVersionId }"
                role="tab"
                :aria-selected="version.id === selectedVersionId"
                @click="selectedVersionId = version.id"
              >
                <span class="version-no">第 {{ version.version_no }} 版</span>
                <span v-if="version.id === selectedCommunication.current_version.id" class="version-current">
                  当前
                </span>
                <span class="version-time">{{ formatDateTime(version.created_at) }}</span>
              </button>
            </div>

            <template v-if="selectedVersion !== null">
              <p class="version-meta">
                {{ isCurrentVersion ? "当前内容" : "历史内容（只读）" }} ·
                {{ formatDateTime(selectedVersion.created_at) }}
              </p>
              <pre class="version-content">{{ selectedVersion.content }}</pre>
            </template>

            <div class="version-form">
              <el-input
                v-model="newVersionContent"
                type="textarea"
                :rows="3"
                :maxlength="20000"
                show-word-limit
                placeholder="补充或修正沟通内容；保存后会保留旧版本"
              />
              <p class="section-note">
                原始沟通内容不会丢失；保存后会生成一个新版本，历史内容仍可切换查看。
              </p>
              <p v-if="versionError !== null" class="field-error">{{ versionError }}</p>
              <div class="version-actions">
                <el-button
                  type="primary"
                  class="rm-brand-btn"
                  :loading="versionSubmitting"
                  :disabled="newVersionContent.trim() === ''"
                  @click="submitVersion"
                >
                  保存补充内容
                </el-button>
              </div>
            </div>
          </section>

          <section class="detail-section" aria-label="沟通附件">
            <header class="section-head">
              <h5 class="section-title">相关材料</h5>
              <span class="section-count">{{ (selectedCommunication.attachments ?? []).length }} 个</span>
            </header>

            <EmptyState
              v-if="(selectedCommunication.attachments ?? []).length === 0"
              title="暂无附件"
              description="本次沟通没有关联材料。"
              compact
            />

            <div v-else class="attachment-list">
              <article
                v-for="material in selectedCommunication.attachments ?? []"
                :key="material.id"
                class="attachment-card"
              >
                <div class="attachment-main">
                  <h6 class="attachment-name">{{ material.original_filename }}</h6>
                </div>
                <MaterialStatusBadge :material="material" />
                <el-button size="small" @click="openAttachment(material)">查看详情</el-button>
              </article>
            </div>
          </section>

          <CommunicationClaimsPanel
            :communication="selectedCommunication"
            :pid="pid"
          />
        </section>

        <EmptyState
          v-else
          title="请选择一次沟通"
          description="从左侧选择沟通记录，或点击“新建沟通”。"
          compact
        />
      </div>
    </template>

    <CommunicationCreateDialog
      v-model="createOpen"
      :pid="pid"
      @created="onCreated"
    />

    <MaterialDetailDrawer :material="attachmentMaterial" @close="closeAttachment" />
  </div>
</template>

<style scoped>
.communications-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.communications-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--rm-border);
}

.list-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 14px;
  font-weight: 700;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.communications-loading {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
}

.communications-layout {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

.communication-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface-subtle);
}

.communication-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.communication-item:hover {
  border-color: var(--rm-primary-border);
}

.communication-item-active {
  border-color: var(--rm-primary);
  background: var(--rm-primary-soft);
}

.item-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.item-date {
  font-size: 12px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.item-counterparty {
  font-size: 12px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.item-preview {
  font-size: 11px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.communication-detail {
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
  gap: 10px;
  flex-wrap: wrap;
}

.detail-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.detail-meta {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.detail-section {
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
  color: var(--rm-text-strong);
  font-size: 14px;
  font-weight: 700;
}

.section-count {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.version-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.version-tab {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border: 1px solid #d1d5db;
  border-radius: var(--rm-radius);
  background: #ffffff;
  font-size: 12px;
  color: var(--rm-text);
  cursor: pointer;
}

.version-tab-active {
  border-color: var(--rm-primary-strong);
  background: var(--rm-primary-soft);
  color: #1d4ed8;
}

.version-no {
  font-weight: 600;
}

.version-current {
  font-size: 10px;
  color: var(--rm-success);
}

.version-time {
  font-size: 10px;
  color: var(--rm-text-muted);
}

.version-meta {
  margin: 2px 0 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
}

.version-content {
  margin: 0;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
  font-size: 13px;
  line-height: 1.7;
  color: var(--rm-text-strong);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 300px;
  overflow-y: auto;
}

.version-form {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 4px;
}

.version-actions {
  display: flex;
  justify-content: flex-end;
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.attachment-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.attachment-card {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.attachment-main {
  min-width: 0;
  flex: 1;
}

.attachment-name {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

@media (max-width: 900px) {
  .communications-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .communications-toolbar,
  .detail-head {
    align-items: stretch;
    flex-direction: column;
  }

  .head-actions {
    width: 100%;
  }

  .head-actions :deep(.el-button) {
    flex: 1;
  }

  .version-actions {
    justify-content: stretch;
  }

  .version-actions :deep(.el-button) {
    width: 100%;
  }

  .attachment-card {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
