<script setup lang="ts">
/**
 * F15 来源与历史（三段抽屉：陈述 / 原文 / 历史）
 *
 * 业务边界：
 *   - 陈述：GET /items/{iid} 返回的来源断言与当前档案值；
 *   - 原文：GET /materials/{mid}/content（材料）、GET /properties/{pid}/communications
 *     （沟通版本）、GET /properties/{pid}/viewings（看房观察）；只展示真实来源，
 *     来源已删除或标识缺失时明确提示，不伪造原文；
 *   - 历史：GET /items/{iid}/history 的追加式记录；
 *   - 手动录入没有原文材料，原文段只给出说明。
 *
 * 说明：ENUM_DICTIONARY 未提供 HistoryEventType 文案，HISTORY_EVENT_TEXT 为
 * 前端临时展示映射；待字典补充后迁移到 types/enums.ts。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue"
import { apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import { formatItemValue, formatValueLike } from "../../utils/item-value"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import SourceAssertions from "./SourceAssertions.vue"
import MaterialContentPanel from "./MaterialContentPanel.vue"
import {
  ASSERTION_SOURCE_TYPE_TEXT,
  HISTORY_ACTOR_TEXT,
  ITEM_CONFIRM_STATUS_TEXT,
  ITEM_SOURCE_STATUS_TEXT,
  ITEM_VALUE_TYPE_TEXT,
} from "../../types/enums"
import type {
  Assertion,
  AssertionSourceType,
  Communication,
  History,
  HistoryEventType,
  HistoryValueSnapshot,
  Item,
  ItemDetail,
  ItemConfirmStatus,
  Viewing,
} from "../../types/api"

const props = withDefaults(
  defineProps<{
    item: Item | null
    pid: string
    /** 父组件已加载的详情；F15 不重复请求同一信息项 */
    detail?: ItemDetail
  }>(),
  { detail: undefined },
)

const emit = defineEmits<{ (event: "close"): void }>()

/* ---------------------------------------------------------------------------
 * 展示文案
 * ------------------------------------------------------------------------- */

const HISTORY_EVENT_TEXT: Record<HistoryEventType, string> = {
  created: "创建",
  confirmed: "确认",
  modified: "修改后确认",
  recheck_entered: "进入待复核",
  recheck_resolved: "待复核已处置",
  excluded: "排除",
  restored: "恢复",
  difference_opened: "开启差异",
  difference_resolved: "处理差异",
  condition_split: "拆分条件",
  source_deleted: "来源删除",
  source_revised: "来源修改",
}

const CONFIRM_STATUS_TONE: Record<ItemConfirmStatus, "neutral" | "success" | "warning" | "danger"> = {
  pending: "warning",
  confirmed: "success",
  recheck: "warning",
  excluded: "neutral",
}

/* ---------------------------------------------------------------------------
 * 来源分组（同一来源载体只展示一次原文入口）
 * ------------------------------------------------------------------------- */

interface SourceGroup {
  key: string
  sourceType: AssertionSourceType
  carrierId: string | null
  excerpt: string | null
  available: boolean
  label: string
}

function excerptSnippet(excerpt: string | null | undefined): string {
  const text = excerpt?.trim() ?? ""
  if (text === "") {
    return ""
  }
  return text.length > 16 ? `${text.slice(0, 16)}…` : text
}

function buildSources(assertions: Assertion[]): SourceGroup[] {
  const groups = new Map<string, SourceGroup>()
  for (const assertion of assertions) {
    const carrierId = assertion.carrier_id ?? null
    const key = `${assertion.source_type}:${carrierId ?? "none"}`
    if (groups.has(key)) {
      continue
    }
    const typeText = ASSERTION_SOURCE_TYPE_TEXT[assertion.source_type]
    const snippet = excerptSnippet(assertion.excerpt)
    const label =
      assertion.source_type === "manual"
        ? "手动录入（无原文）"
        : snippet !== ""
          ? `${typeText}「${snippet}」`
          : carrierId !== null
            ? `${typeText} #${carrierId.slice(0, 8)}`
            : typeText
    groups.set(key, {
      key,
      sourceType: assertion.source_type,
      carrierId,
      excerpt: assertion.excerpt ?? null,
      available: assertion.source_status === "available" && carrierId !== null,
      label,
    })
  }
  return Array.from(groups.values())
}

const detailAssertions = computed<Assertion[]>(() => props.detail?.assertions ?? [])
const sources = computed<SourceGroup[]>(() => buildSources(detailAssertions.value))
const activeSourceKey = ref<string | null>(null)
const activeSource = computed<SourceGroup | null>(
  () => sources.value.find((source) => source.key === activeSourceKey.value) ?? null,
)

/* ---------------------------------------------------------------------------
 * 原文
 * ------------------------------------------------------------------------- */

type OriginalKind = "none" | "text" | "image" | "binary"

interface OriginalState {
  loading: boolean
  error: string | null
  hint: string | null
  kind: OriginalKind
  text: string
  objectUrl: string | null
  filename: string | null
  contentType: string | null
  meta: string | null
}

const original = reactive<OriginalState>({
  loading: false,
  error: null,
  hint: null,
  kind: "none",
  text: "",
  objectUrl: null,
  filename: null,
  contentType: null,
  meta: null,
})

let originalSeq = 0

function releaseObjectUrl(): void {
  if (original.objectUrl !== null) {
    URL.revokeObjectURL(original.objectUrl)
  }
}

function resetOriginal(): void {
  releaseObjectUrl()
  original.loading = false
  original.error = null
  original.hint = null
  original.kind = "none"
  original.text = ""
  original.objectUrl = null
  original.filename = null
  original.contentType = null
  original.meta = null
}

function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

async function loadCommunicationOriginal(carrierId: string, seq: number): Promise<void> {
  const response = await apiRequest<{ items: Communication[] }>({
    path: `/properties/${props.pid}/communications`,
  })
  if (seq !== originalSeq) {
    return
  }
  if (response.body === null) {
    throw new Error("沟通列表响应为空，请重试")
  }
  for (const communication of response.body.items) {
    const versions = [communication.current_version, ...(communication.versions ?? [])]
    const version = versions.find((candidate) => candidate.id === carrierId)
    if (version !== undefined) {
      original.kind = "text"
      original.text = version.content
      original.filename = `沟通版本 v${version.version_no}`
      original.meta = `沟通记录 ${formatDateTime(version.created_at)}`
      return
    }
  }
  original.hint = "未找到该沟通版本的原文，来源可能已删除。"
}

async function loadObservationOriginal(carrierId: string, seq: number): Promise<void> {
  const response = await apiRequest<{ items: Viewing[] }>({
    path: `/properties/${props.pid}/viewings`,
  })
  if (seq !== originalSeq) {
    return
  }
  if (response.body === null) {
    throw new Error("看房列表响应为空，请重试")
  }
  for (const viewing of response.body.items) {
    const observation = (viewing.observations ?? []).find((candidate) => candidate.id === carrierId)
    if (observation !== undefined) {
      original.kind = "text"
      original.text = observation.content
      original.filename = "看房观察"
      original.meta = `看房记录 ${formatDateTime(viewing.viewed_at)}`
      return
    }
  }
  original.hint = "未找到该看房观察的原文，来源可能已删除。"
}

async function loadOriginal(source: SourceGroup | null): Promise<void> {
  originalSeq += 1
  const seq = originalSeq
  resetOriginal()
  if (source === null) {
    original.hint = "该信息项没有可定位的来源断言。"
    return
  }
  if (source.sourceType === "manual") {
    original.hint = "手动录入的信息没有原始材料，仅保留录入值。"
    return
  }
  if (source.carrierId === null) {
    original.hint = "来源标识缺失，无法定位原文。"
    return
  }
  if (!source.available) {
    original.hint = "来源已删除或不可查证，原文不可查看。"
    return
  }
  if (source.sourceType === "material") {
    // 材料原文由 MaterialContentPanel 统一读取（含详情类型、Mock 标记与对象 URL 生命周期）
    return
  }
  original.loading = true
  try {
    if (source.sourceType === "communication") {
      await loadCommunicationOriginal(source.carrierId, seq)
    } else {
      await loadObservationOriginal(source.carrierId, seq)
    }
  } catch (error) {
    if (seq !== originalSeq) {
      return
    }
    original.error = isNotFoundError(error) ? "来源已删除或原文不可用。" : describeApiError(error)
  } finally {
    if (seq === originalSeq) {
      original.loading = false
    }
  }
}

function retryOriginal(): void {
  void loadOriginal(activeSource.value)
}

/* ---------------------------------------------------------------------------
 * 历史
 * ------------------------------------------------------------------------- */

const history = ref<History[]>([])
const historyLoading = ref(false)
const historyError = ref<string | null>(null)
let historySeq = 0

async function loadHistory(itemId: string): Promise<void> {
  historySeq += 1
  const seq = historySeq
  historyLoading.value = true
  historyError.value = null
  try {
    const response = await apiRequest<{ items: History[] }>({
      path: `/items/${itemId}/history`,
    })
    if (seq !== historySeq) {
      return
    }
    if (response.body === null) {
      historyError.value = "历史响应为空，请重试"
      return
    }
    history.value = response.body.items
  } catch (error) {
    if (seq === historySeq) {
      historyError.value = describeApiError(error)
    }
  } finally {
    if (seq === historySeq) {
      historyLoading.value = false
    }
  }
}

function retryHistory(): void {
  const itemId = props.item?.id
  if (itemId !== undefined) {
    void loadHistory(itemId)
  }
}

function snapshotHasValue(snapshot: HistoryValueSnapshot | null | undefined): boolean {
  if (snapshot === null || snapshot === undefined) {
    return false
  }
  return (
    (snapshot.value_text !== null && snapshot.value_text !== undefined && snapshot.value_text !== "") ||
    (snapshot.value_number !== null && snapshot.value_number !== undefined) ||
    (snapshot.value_bool !== null && snapshot.value_bool !== undefined) ||
    (snapshot.value_unit !== null && snapshot.value_unit !== undefined && snapshot.value_unit !== "")
  )
}

function historyValueText(snapshot: HistoryValueSnapshot | null | undefined): string {
  if (snapshot === null || snapshot === undefined) {
    return "—"
  }
  const parts: string[] = []
  if (snapshotHasValue(snapshot)) {
    parts.push(formatValueLike(snapshot))
  }
  const excerpt = snapshot.excerpt
  if (excerpt !== null && excerpt !== undefined && excerpt.trim() !== "") {
    parts.push(`摘录：${excerpt}`)
  }
  return parts.length === 0 ? "—" : parts.join("；")
}

function historyEventText(event: HistoryEventType): string {
  return HISTORY_EVENT_TEXT[event]
}

/* ---------------------------------------------------------------------------
 * 打开/关闭
 * ------------------------------------------------------------------------- */

watch(
  () => props.item?.id,
  (itemId) => {
    historySeq += 1
    originalSeq += 1
    history.value = []
    historyLoading.value = false
    historyError.value = null
    activeSourceKey.value = null
    resetOriginal()
    if (itemId !== undefined) {
      void loadHistory(itemId)
    }
  },
  { immediate: true },
)

watch(
  sources,
  (list) => {
    if (activeSourceKey.value !== null && list.some((source) => source.key === activeSourceKey.value)) {
      return
    }
    activeSourceKey.value = list.length > 0 ? list[0].key : null
  },
  { immediate: true },
)

watch(
  activeSourceKey,
  () => {
    void loadOriginal(activeSource.value)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  historySeq += 1
  originalSeq += 1
  releaseObjectUrl()
})
</script>

<template>
  <el-drawer
    :model-value="props.item !== null"
    :with-header="false"
    size="min(100vw, 600px)"
    class="item-source-drawer-panel"
    @close="emit('close')"
  >
    <div v-if="props.item !== null" class="source-drawer">
      <header class="drawer-head">
        <div class="drawer-heading">
          <h3 class="drawer-title">来源与历史</h3>
          <p class="drawer-subtitle">{{ props.item.name }}</p>
        </div>
        <el-button size="small" text @click="emit('close')">关闭</el-button>
      </header>

      <!-- 一、陈述 -->
      <section class="drawer-section" aria-label="陈述">
        <h4 class="section-title">一、陈述</h4>
        <p class="section-desc">当前档案中呈现的信息内容与来源断言；断言只展示真实摘录。</p>

        <div class="item-summary">
          <div class="summary-line">
            <StatusBadge
              :text="ITEM_CONFIRM_STATUS_TEXT[props.item.confirm_status]"
              :tone="CONFIRM_STATUS_TONE[props.item.confirm_status]"
            />
            <StatusBadge
              v-if="props.item.source_status !== 'available'"
              :text="ITEM_SOURCE_STATUS_TEXT[props.item.source_status]"
              :tone="props.item.source_status === 'unavailable' ? 'purple' : 'warning'"
            />
            <StatusBadge v-if="props.item.has_open_difference" text="存在待处理差异" tone="warning" />
          </div>
          <p class="summary-value">
            <span class="summary-label">当前值</span>
            <span class="summary-text">{{ formatItemValue(props.item) }}</span>
          </p>
          <p class="summary-meta">
            {{ props.item.category }} · {{ props.item.nature }} ·
            值类型：{{ ITEM_VALUE_TYPE_TEXT[props.item.value_type] }} ·
            版本 {{ props.item.version }}
          </p>
          <p
            v-if="props.item.condition_label !== null && props.item.condition_label !== undefined"
            class="summary-meta"
          >
            适用条件：{{ props.item.condition_label }}
          </p>
        </div>

        <p v-if="props.detail === undefined" class="section-loading">正在加载来源断言…</p>
        <SourceAssertions
          v-else
          :assertions="detailAssertions"
          :show-role="true"
          empty-text="暂无可展示的来源断言（手动录入或来源未提取）"
        />
      </section>

      <!-- 二、原文 -->
      <section class="drawer-section" aria-label="原文">
        <h4 class="section-title">二、原文</h4>
        <p class="section-desc">
          对应来源材料或来源记录中的原始内容；已删除来源不提供预览，缺失时不伪造原文。
        </p>

        <div v-if="sources.length > 0" class="source-chips">
          <button
            v-for="source in sources"
            :key="source.key"
            type="button"
            class="source-chip"
            :class="{ 'source-chip-active': activeSourceKey === source.key }"
            @click="activeSourceKey = source.key"
          >
            {{ source.label }}
            <span v-if="!source.available && source.sourceType !== 'manual'" class="chip-note">不可查证</span>
          </button>
        </div>
        <p v-else class="section-empty">暂无来源断言，无法定位原文。</p>

        <p v-if="activeSource !== null" class="carrier-line">
          来源标识：<code>{{ activeSource.carrierId ?? "无（手动录入）" }}</code>
        </p>

        <MaterialContentPanel
          v-if="
            activeSource !== null &&
            activeSource.sourceType === 'material' &&
            activeSource.available &&
            activeSource.carrierId !== null
          "
          :mid="activeSource.carrierId"
          compact
        />
        <template v-else>
          <p v-if="original.loading" class="section-loading">正在加载原文…</p>
          <ErrorState
            v-else-if="original.error !== null"
            :message="original.error"
            hint="原文读取失败，请重试。"
            @retry="retryOriginal"
          />
          <p v-else-if="original.hint !== null" class="section-empty">{{ original.hint }}</p>

          <template v-else-if="original.kind === 'text'">
            <p class="original-meta">
              {{ original.filename }}<span v-if="original.meta !== null"> · {{ original.meta }}</span>
            </p>
            <pre class="original-text">{{ original.text }}</pre>
          </template>

          <template v-else-if="original.kind === 'image'">
            <p class="original-meta">{{ original.filename }} · {{ original.meta }}</p>
            <img :src="original.objectUrl ?? ''" alt="来源原文图片" class="original-image" />
          </template>

          <template v-else-if="original.kind === 'binary'">
            <p class="original-meta">
              {{ original.filename ?? "原文文件" }}
              <span v-if="original.contentType !== null"> · {{ original.contentType }}</span>
            </p>
            <p class="section-empty">该格式不支持内嵌预览，请下载后查看。</p>
            <a
              v-if="original.objectUrl !== null"
              :href="original.objectUrl"
              :download="original.filename ?? '原文'"
              class="download-link"
            >
              下载原文
            </a>
          </template>
        </template>
      </section>

      <!-- 三、历史 -->
      <section class="drawer-section" aria-label="历史">
        <h4 class="section-title">三、历史</h4>
        <p class="section-desc">该信息项的追加式变更记录；轮次只追加，不覆盖既有历史。</p>

        <p v-if="historyLoading" class="section-loading">正在加载历史…</p>
        <ErrorState
          v-else-if="historyError !== null"
          :message="historyError"
          hint="历史记录加载失败，请重试。"
          @retry="retryHistory"
        />
        <EmptyState v-else-if="history.length === 0" title="暂无变更记录" compact />
        <ol v-else class="history-list">
          <li v-for="record in history" :key="record.id" class="history-row">
            <div class="history-head">
              <span class="history-event">{{ historyEventText(record.event_type) }}</span>
              <StatusBadge :text="HISTORY_ACTOR_TEXT[record.actor]" />
              <span class="history-time">{{ formatDateTime(record.created_at) }}</span>
            </div>
            <p class="history-change">
              <span class="history-before">{{ historyValueText(record.before_value) }}</span>
              <span class="history-arrow">→</span>
              <span class="history-after">{{ historyValueText(record.after_value) }}</span>
            </p>
          </li>
        </ol>
      </section>
    </div>
  </el-drawer>
</template>

<style scoped>
.source-drawer {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.drawer-heading {
  min-width: 0;
}

.drawer-title {
  margin: 0;
  font-size: 17px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.drawer-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.drawer-section {
  padding-top: 12px;
  border-top: 1px solid var(--rm-border-soft);
}

.section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.section-desc {
  margin: 4px 0 10px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.item-summary {
  padding: 10px 12px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
}

.summary-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.summary-value {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0 0;
}

.summary-label {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.summary-text {
  font-size: 16px;
  font-weight: 600;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.summary-meta {
  margin: 6px 0 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.section-loading {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.section-empty {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.source-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.source-chip {
  border: 1px solid #d1d5db;
  border-radius: var(--rm-radius-sm);
  background: #ffffff;
  color: var(--rm-text);
  font-size: 12px;
  line-height: 24px;
  padding: 0 8px;
  cursor: pointer;
  max-width: 100%;
  overflow-wrap: anywhere;
  text-align: left;
}

.source-chip-active {
  border-color: var(--rm-primary-strong);
  background: var(--rm-primary-soft);
  color: #1d4ed8;
}

.chip-note {
  margin-left: 4px;
  color: var(--rm-danger);
  font-size: 11px;
}

.carrier-line {
  margin: 8px 0 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.carrier-line code {
  font-size: 11px;
}

.original-meta {
  margin: 8px 0 6px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.original-text {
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
  max-height: 320px;
  overflow-y: auto;
}

.original-image {
  display: block;
  max-width: 100%;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
}

.download-link {
  display: inline-block;
  margin-top: 4px;
  font-size: 13px;
  color: var(--rm-primary-strong);
}

.history-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.history-row {
  border-left: 2px solid var(--rm-primary-border);
  padding: 4px 0 4px 10px;
}

.history-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.history-event {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.history-time {
  font-size: 11px;
  color: var(--rm-text-muted);
}

.history-change {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.history-before {
  color: var(--rm-text-secondary);
}

.history-arrow {
  margin: 0 6px;
  color: var(--rm-text-muted);
}

.history-after {
  color: var(--rm-text-strong);
  font-weight: 500;
}

@media (max-width: 768px) {
  :global(.item-source-drawer-panel) {
    width: 100% !important;
  }
}
</style>
