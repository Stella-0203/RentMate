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
import { describeApiError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { COMMUNICATION_CHANNEL_TEXT } from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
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
      message: "当前有新版本内容未保存，切换沟通后将丢失。",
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
    const response = await apiRequest<{ items: Communication[] }>({
      path: `/properties/${props.pid}/communications`,
    })
    if (seq !== requestSeq) {
      return
    }
    if (response.body === null) {
      error.value = "沟通列表响应为空，请重试"
      return
    }
    communications.value = sortCommunications(
      response.body.items.map((communication) => ({ ...communication })),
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
      message: "当前有新版本内容未保存，新建沟通后将丢失。",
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
    versionError.value = "请输入新版本内容"
    return
  }
  if (content.length > 20000) {
    versionError.value = "新版本内容不能超过 20000 个字符"
    return
  }
  versionSubmitting.value = true
  versionError.value = null
  try {
    const response = await apiRequest<Communication>({
      method: "POST",
      path: `/communications/${communication.id}/versions`,
      body: { content: newVersionContent.value },
    })
    if (response.body === null) {
      versionError.value = "新版本响应为空，请重试"
      return
    }
    applyCommunication(response.body)
    selectedVersionId.value = response.body.current_version.id
    newVersionContent.value = ""
    ElMessage.success("已追加新版本；旧版本原文保留")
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
    message: "当前有新版本内容未保存，离开后将丢失。",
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
    message: "当前有新版本内容未保存，离开后将丢失。",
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
    <header class="communications-head">
      <div class="head-main">
        <h4 class="head-title">沟通记录</h4>
        <p class="head-desc">
          保存与房东/中介的沟通原文、版本和材料附件；候选承诺由 Agent 提取，审核后才进入档案或问题。
        </p>
      </div>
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
        description="点击“新建沟通”记录一次与房东/中介的沟通原文和附件。"
        compact
      >
        <el-button type="primary" class="rm-brand-btn" @click="openCreateDialog">
          新建沟通
        </el-button>
      </EmptyState>

      <div v-else class="communications-layout">
        <aside class="communication-list" aria-label="沟通历史">
          <h5 class="list-title">沟通历史（{{ communications.length }}）</h5>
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
              <StatusBadge
                v-if="communication.id === selectedId"
                text="当前"
                tone="brand"
              />
            </span>
            <span class="item-counterparty">
              {{ communication.counterparty?.trim() || "未填写对象" }} ·
              {{ channelLabel(communication) }}
            </span>
            <span class="item-preview">{{ listPreview(communication) }}</span>
            <span class="item-counts">
              版本 {{ normalizeVersions(communication).length }} · 附件
              {{ (communication.attachments ?? []).length }}
            </span>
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
                {{ channelLabel(selectedCommunication) }} ·
                版本 {{ versions.length }} · 附件
                {{ (selectedCommunication.attachments ?? []).length }}
              </p>
            </div>
          </header>

          <section class="detail-section" aria-label="沟通版本">
            <header class="section-head">
              <div>
                <h5 class="section-title">沟通版本</h5>
                <p class="section-desc">
                  历史版本只读保留，不覆盖；修改通过追加新版本完成，新版本成为当前版本。
                </p>
              </div>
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
                <span class="version-no">v{{ version.version_no }}</span>
                <span v-if="version.id === selectedCommunication.current_version.id" class="version-current">
                  当前
                </span>
                <span class="version-time">{{ formatDateTime(version.created_at) }}</span>
              </button>
            </div>

            <template v-if="selectedVersion !== null">
              <p class="version-meta">
                {{ isCurrentVersion ? "当前版本" : "历史版本（只读）" }} ·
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
                placeholder="追加/修改沟通内容，保存后生成新版本；旧版本保留"
              />
              <p v-if="versionError !== null" class="field-error">{{ versionError }}</p>
              <div class="version-actions">
                <el-button
                  type="primary"
                  class="rm-brand-btn"
                  :loading="versionSubmitting"
                  :disabled="newVersionContent.trim() === ''"
                  @click="submitVersion"
                >
                  追加新版本
                </el-button>
              </div>
            </div>
          </section>

          <section class="detail-section" aria-label="沟通附件">
            <header class="section-head">
              <div>
                <h5 class="section-title">附件</h5>
                <p class="section-desc">
                  附件是材料引用；可先在材料页上传，再在新建沟通时选择。已删除材料不提供原文。
                </p>
              </div>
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
                  <p class="attachment-meta">{{ material.mime_type }}</p>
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

.communications-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-bottom: 10px;
  border-bottom: 1px solid #e5e7eb;
}

.head-main {
  min-width: 0;
}

.head-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: #111827;
}

.head-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.communications-loading {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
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
  gap: 6px;
  padding: 10px;
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  background: #fafafa;
}

.list-title {
  margin: 0 0 4px;
  font-size: 12px;
  font-weight: 600;
  color: #4b5563;
}

.communication-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 8px 9px;
  border: 1px solid #e5e7eb;
  border-radius: 4px;
  background: #ffffff;
  text-align: left;
  cursor: pointer;
}

.communication-item:hover {
  border-color: #9cc3fb;
}

.communication-item-active {
  border-color: #2e6cc5;
  background: #f2f7ff;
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
  color: #111827;
}

.item-counterparty {
  font-size: 12px;
  color: #4b5563;
  overflow-wrap: anywhere;
}

.item-preview {
  font-size: 11px;
  color: #6b7280;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.item-counts {
  font-size: 11px;
  color: #9ca3af;
}

.communication-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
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
  color: #111827;
  overflow-wrap: anywhere;
}

.detail-meta {
  margin: 3px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.detail-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid #eef1f5;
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
  color: #111827;
}

.section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.section-count {
  font-size: 12px;
  color: #6b7280;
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
  border-radius: 4px;
  background: #ffffff;
  font-size: 12px;
  color: #374151;
  cursor: pointer;
}

.version-tab-active {
  border-color: #2e6cc5;
  background: #eaf2ff;
  color: #1d4ed8;
}

.version-no {
  font-weight: 600;
}

.version-current {
  font-size: 10px;
  color: #15803d;
}

.version-time {
  font-size: 10px;
  color: #9ca3af;
}

.version-meta {
  margin: 2px 0 0;
  font-size: 11px;
  color: #6b7280;
}

.version-content {
  margin: 0;
  padding: 10px;
  border: 1px solid #e5e7eb;
  border-radius: 4px;
  background: #f8fafc;
  font-size: 13px;
  line-height: 1.7;
  color: #1f2937;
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
  color: #b91c1c;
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
  border: 1px solid #e5e7eb;
  border-radius: 4px;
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
  color: #111827;
  overflow-wrap: anywhere;
}

.attachment-meta {
  margin: 3px 0 0;
  font-size: 11px;
  color: #6b7280;
  overflow-wrap: anywhere;
}

@media (max-width: 900px) {
  .communications-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .communications-head,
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
