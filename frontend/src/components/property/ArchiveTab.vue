<script setup lang="ts">
/**
 * F12 房源档案总览 + F13 候选确认
 *
 * 业务边界：
 *   - 四分区严格按 confirm_status：pending / confirmed / recheck / excluded；
 *     pending、recheck、excluded 都不属于有效档案；只有 confirmed 显示“有效档案”。
 *   - 候选确认/修改后确认/排除、已排除恢复、待复核处置均通过契约接口提交；
 *   - 详情通过 GET /items/{iid} 按需加载，只在卡片内展示来源摘录，不进入 F15 来源历史页。
 *   - F14 差异抽屉读取 GET /items/{iid}/differences，只实现 keep/adopt/uncertain；
 *     split 的 conditions 语义未确认，不提供表单或提交。
 *   - 本批不实现 F15 三段抽屉、F16 手动录入、F17 材料页。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError, isHttpStatus } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { formatItemValue } from "../../utils/item-value"
import EmptyState from "../EmptyState.vue"
import EntryCard from "../EntryCard.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import CandidateCard from "./CandidateCard.vue"
import DifferenceDrawer from "./DifferenceDrawer.vue"
import RecheckPanel from "./RecheckPanel.vue"
import {
  ITEM_SOURCE_STATUS_TEXT,
  ITEM_VALUE_TYPE_TEXT,
} from "../../types/enums"
import type {
  Difference,
  Item,
  ItemConfirmStatus,
  ItemDetail,
  ItemValueInput,
  PropertyOverview,
} from "../../types/api"

type SectionKey = ItemConfirmStatus

interface SectionDef {
  key: SectionKey
  title: string
  description: string
  emptyTitle: string
}

interface CategoryGroup {
  category: string
  items: Item[]
}

const SECTION_DEFS: readonly SectionDef[] = [
  {
    key: "pending",
    title: "待确认",
    description: "Agent 提取或手工录入的候选信息，确认前不进入有效档案。",
    emptyTitle: "暂无待确认候选",
  },
  {
    key: "confirmed",
    title: "已确认",
    description: "用户确认后的有效档案信息。",
    emptyTitle: "暂无已确认信息",
  },
  {
    key: "recheck",
    title: "待复核",
    description: "来源发生实质修改，需要用户重新核对；处置前保持待复核。",
    emptyTitle: "暂无待复核信息",
  },
  {
    key: "excluded",
    title: "已排除",
    description: "已排除的信息不参与有效档案；可恢复。",
    emptyTitle: "暂无已排除信息",
  },
]

const props = defineProps<{ pid: string }>()

const overview = ref<PropertyOverview | null>(null)
const items = ref<Item[]>([])
const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)

const detailCache = reactive<Record<string, ItemDetail>>({})
const detailLoadingId = ref<string | null>(null)
const recheckOpenId = ref<string | null>(null)
const busyId = ref<string | null>(null)
const excludedOpen = ref(false)

const differenceItemId = ref<string | null>(null)
const differenceCache = reactive<Record<string, Difference[]>>({})
const differenceLoadingId = ref<string | null>(null)
const differenceBusy = ref(false)

let requestSeq = 0

function isActive(seq: number): boolean {
  return seq === requestSeq
}

function clearDetails(): void {
  for (const key of Object.keys(detailCache)) {
    delete detailCache[key]
  }
  detailLoadingId.value = null
  recheckOpenId.value = null
}

function clearDifferenceState(): void {
  for (const key of Object.keys(differenceCache)) {
    delete differenceCache[key]
  }
  differenceItemId.value = null
  differenceLoadingId.value = null
  differenceBusy.value = false
}

const differenceItem = computed<Item | null>(() => {
  const id = differenceItemId.value
  if (id === null) {
    return null
  }
  return items.value.find((item) => item.id === id) ?? null
})

const activeDifferences = computed<Difference[]>(() => {
  const id = differenceItemId.value
  return id === null ? [] : differenceCache[id] ?? []
})

const differenceLoading = computed<boolean>(() => {
  const id = differenceItemId.value
  return id !== null && differenceLoadingId.value === id && differenceCache[id] === undefined
})

async function loadArchive(silent = false): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  if (!silent) {
    loading.value = true
  } else {
    refreshing.value = true
  }
  error.value = null

  if (props.pid === "") {
    error.value = "缺少房源标识，无法加载档案"
    loading.value = false
    refreshing.value = false
    return
  }

  try {
    const [overviewResponse, itemList] = await Promise.all([
      apiRequest<PropertyOverview>({ path: `/properties/${props.pid}/overview` }),
      fetchAllPages<Item>(`/properties/${props.pid}/items`, () => isActive(seq)),
    ])
    if (!isActive(seq)) {
      return
    }
    if (overviewResponse.body === null || itemList === null) {
      error.value = "档案响应数据为空，请重试"
      return
    }
    overview.value = overviewResponse.body
    items.value = itemList
  } catch (err) {
    if (!isActive(seq)) {
      return
    }
    error.value = describeApiError(err)
  } finally {
    if (isActive(seq)) {
      loading.value = false
      refreshing.value = false
    }
  }
}

async function reloadArchive(): Promise<void> {
  clearDetails()
  await loadArchive(true)
}

async function loadDetail(itemId: string): Promise<ItemDetail | null> {
  const cached = detailCache[itemId]
  if (cached !== undefined) {
    return cached
  }
  if (detailLoadingId.value === itemId) {
    return null
  }
  detailLoadingId.value = itemId
  try {
    const response = await apiRequest<ItemDetail>({ path: `/items/${itemId}` })
    if (response.body === null) {
      ElMessage.error("信息项详情为空，请重试")
      return null
    }
    detailCache[itemId] = response.body
    return response.body
  } catch (err) {
    ElMessage.error(describeApiError(err))
    return null
  } finally {
    if (detailLoadingId.value === itemId) {
      detailLoadingId.value = null
    }
  }
}

function onLoadDetail(itemId: string): void {
  void loadDetail(itemId)
}

async function openRecheck(item: Item): Promise<void> {
  if (recheckOpenId.value === item.id) {
    recheckOpenId.value = null
    return
  }
  const detail = await loadDetail(item.id)
  if (detail !== null) {
    recheckOpenId.value = item.id
  }
}

async function loadDifferences(itemId: string): Promise<void> {
  if (differenceLoadingId.value === itemId) {
    return
  }
  differenceLoadingId.value = itemId
  try {
    const response = await apiRequest<{ items: Difference[] }>({
      path: `/items/${itemId}/differences`,
    })
    if (response.body === null) {
      ElMessage.error("差异数据为空，请重试")
      return
    }
    differenceCache[itemId] = response.body.items
  } catch (err) {
    ElMessage.error(describeApiError(err))
  } finally {
    if (differenceLoadingId.value === itemId) {
      differenceLoadingId.value = null
    }
  }
}

function openDifference(item: Item): void {
  differenceItemId.value = item.id
  if (differenceCache[item.id] === undefined) {
    void loadDifferences(item.id)
  }
}

function closeDifference(): void {
  differenceItemId.value = null
}

async function resolveDifference(payload: {
  differenceId: string
  outcome: "keep" | "adopt" | "uncertain"
}): Promise<void> {
  const item = differenceItem.value
  if (item === null || differenceBusy.value) {
    return
  }
  differenceBusy.value = true
  try {
    const response = await apiRequest<{ difference: Difference; item: Item }>({
      method: "POST",
      path: `/differences/${payload.differenceId}/resolve`,
      body: {
        outcome: payload.outcome,
        version: item.version,
      },
    })
    if (response.body === null) {
      ElMessage.error("差异处理响应为空，请重试")
      return
    }
    const updated = response.body
    const cached = differenceCache[item.id] ?? []
    const existingIndex = cached.findIndex((difference) => difference.id === updated.difference.id)
    differenceCache[item.id] =
      existingIndex >= 0
        ? cached.map((difference, index) => (index === existingIndex ? updated.difference : difference))
        : [...cached, updated.difference]
    const itemIndex = items.value.findIndex((candidate) => candidate.id === updated.item.id)
    if (itemIndex >= 0) {
      items.value[itemIndex] = updated.item
    }
    if (payload.outcome === "uncertain") {
      ElMessage.success("已暂存疑，差异仍待处理")
    } else {
      ElMessage.success(payload.outcome === "keep" ? "已维持原值" : "已采用新值")
    }
    // 计数/徽标/四分区需要刷新；保留差异缓存，让抽屉展示已处理结果。
    await loadArchive(true)
  } catch (err) {
    await handleActionError(err)
  } finally {
    differenceBusy.value = false
  }
}

function actionErrorMessage(err: unknown): string {
  return describeApiError(err)
}

async function handleActionError(err: unknown): Promise<void> {
  ElMessage.error(actionErrorMessage(err))
  if (isHttpStatus(err, 409)) {
    // 版本冲突/状态非法：刷新最新数据，绝不覆盖本地旧状态。
    await reloadArchive()
  }
}

async function confirmItem(item: Item, value?: ItemValueInput): Promise<void> {
  if (busyId.value !== null) {
    return
  }
  busyId.value = item.id
  try {
    const body: { version: number; value?: ItemValueInput } = { version: item.version }
    if (value !== undefined) {
      body.value = value
    }
    await apiRequest<Item>({
      method: "POST",
      path: `/items/${item.id}/confirm`,
      body,
    })
    ElMessage.success(value === undefined ? "已确认候选信息" : "已修改并确认候选信息")
    await reloadArchive()
  } catch (err) {
    await handleActionError(err)
  } finally {
    busyId.value = null
  }
}

function onCandidateConfirm(item: Item, payload: { value?: ItemValueInput }): void {
  void confirmItem(item, payload.value)
}

async function onExclude(item: Item): Promise<void> {
  if (busyId.value !== null) {
    return
  }
  const confirmed = await confirmAction({
    title: "排除信息",
    message: `排除「${item.name}」？排除后不进入有效档案，可在“已排除”中恢复。`,
    confirmText: "排除",
  })
  if (!confirmed) {
    return
  }
  busyId.value = item.id
  try {
    await apiRequest<Item>({
      method: "POST",
      path: `/items/${item.id}/exclude`,
      body: { version: item.version },
    })
    ElMessage.success("已排除信息")
    await reloadArchive()
  } catch (err) {
    await handleActionError(err)
  } finally {
    busyId.value = null
  }
}

async function onRestore(item: Item): Promise<void> {
  if (busyId.value !== null) {
    return
  }
  const confirmed = await confirmAction({
    title: "恢复信息",
    message: `恢复「${item.name}」？恢复后按契约回到排除前状态。`,
    confirmText: "恢复",
  })
  if (!confirmed) {
    return
  }
  busyId.value = item.id
  try {
    await apiRequest<Item>({
      method: "POST",
      path: `/items/${item.id}/restore`,
      body: { version: item.version },
    })
    ElMessage.success("已恢复信息")
    await reloadArchive()
  } catch (err) {
    await handleActionError(err)
  } finally {
    busyId.value = null
  }
}

async function onResolveRecheck(payload: {
  outcome: "keep" | "adopt" | "uncertain"
  value?: ItemValueInput
}): Promise<void> {
  const itemId = recheckOpenId.value
  if (itemId === null || busyId.value !== null) {
    return
  }
  const item = items.value.find((candidate) => candidate.id === itemId)
  if (item === undefined) {
    return
  }
  busyId.value = itemId
  try {
    const body: { outcome: string; version: number; payload?: ItemValueInput } = {
      outcome: payload.outcome,
      version: item.version,
    }
    if (payload.value !== undefined) {
      body.payload = payload.value
    }
    await apiRequest<{ items: Item[] }>({
      method: "POST",
      path: `/items/${itemId}/recheck`,
      body,
    })
    if (payload.outcome === "uncertain") {
      ElMessage.success("已标记不确定，信息仍保持待复核")
    } else {
      ElMessage.success(payload.outcome === "keep" ? "已保留原值" : "已采纳新值")
    }
    await reloadArchive()
  } catch (err) {
    await handleActionError(err)
  } finally {
    busyId.value = null
  }
}

const itemsByStatus = computed<Record<SectionKey, Item[]>>(() => {
  const buckets: Record<SectionKey, Item[]> = {
    pending: [],
    confirmed: [],
    recheck: [],
    excluded: [],
  }
  for (const item of items.value) {
    buckets[item.confirm_status].push(item)
  }
  return buckets
})

function groupByCategory(list: Item[]): CategoryGroup[] {
  const groups = new Map<string, Item[]>()
  for (const item of list) {
    const current = groups.get(item.category)
    if (current === undefined) {
      groups.set(item.category, [item])
    } else {
      current.push(item)
    }
  }
  return Array.from(groups.entries()).map(([category, groupItems]) => ({
    category,
    items: groupItems,
  }))
}

const groupedItems = computed<Record<SectionKey, CategoryGroup[]>>(() => ({
  pending: groupByCategory(itemsByStatus.value.pending),
  confirmed: groupByCategory(itemsByStatus.value.confirmed),
  recheck: groupByCategory(itemsByStatus.value.recheck),
  excluded: groupByCategory(itemsByStatus.value.excluded),
}))

function sectionCount(key: SectionKey): number {
  const sections = overview.value?.sections
  if (sections === undefined) {
    return itemsByStatus.value[key].length
  }
  return sections[key]
}

function valueLabel(key: SectionKey): string {
  if (key === "pending") {
    return "候选值"
  }
  if (key === "confirmed") {
    return "有效值"
  }
  if (key === "recheck") {
    return "当前值（待复核）"
  }
  return "已排除值"
}

function sectionNote(key: SectionKey): string {
  if (key === "pending") {
    return "候选，不计入有效档案"
  }
  if (key === "confirmed") {
    return "有效档案"
  }
  if (key === "recheck") {
    return "处置前保持待复核"
  }
  return "默认折叠，可展开恢复"
}

function sourceStatusTone(item: Item): "warning" | "danger" {
  return item.source_status === "unavailable" ? "danger" : "warning"
}

const recheckItem = computed<ItemDetail | null>(() => {
  const id = recheckOpenId.value
  if (id === null) {
    return null
  }
  return detailCache[id] ?? null
})

const badges = computed(() => overview.value?.badges ?? null)

watch(
  () => props.pid,
  () => {
    clearDetails()
    clearDifferenceState()
    excludedOpen.value = false
    void loadArchive()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  requestSeq += 1
})
</script>

<template>
  <div class="archive-tab">
    <p v-if="loading" class="archive-loading">正在加载档案…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="档案数据加载失败，请重试。"
      @retry="loadArchive()"
    />

    <template v-else>
      <div class="archive-summary">
        <StatusBadge :text="`待确认 ${sectionCount('pending')}`" tone="warning" />
        <StatusBadge :text="`已确认 ${sectionCount('confirmed')}`" tone="success" />
        <StatusBadge :text="`待复核 ${sectionCount('recheck')}`" tone="warning" />
        <StatusBadge :text="`已排除 ${sectionCount('excluded')}`" />
        <StatusBadge v-if="badges !== null && badges.difference > 0" :text="`存在差异 ${badges.difference}`" tone="danger" />
        <StatusBadge v-if="badges !== null && badges.source_unavailable > 0" :text="`来源不可查证 ${badges.source_unavailable}`" tone="danger" />
        <span v-if="refreshing" class="refresh-hint">正在更新…</span>
      </div>

      <section
        v-for="section in SECTION_DEFS"
        :key="section.key"
        class="archive-section"
        :aria-label="section.title"
      >
        <header class="section-head">
          <h4 class="section-title">{{ section.title }}</h4>
          <span class="section-count">{{ sectionCount(section.key) }} 条</span>
          <span class="section-note">{{ sectionNote(section.key) }}</span>
          <el-button
            v-if="section.key === 'excluded'"
            size="small"
            text
            @click="excludedOpen = !excludedOpen"
          >
            {{ excludedOpen ? "收起" : "展开" }}
          </el-button>
        </header>
        <p class="section-desc">{{ section.description }}</p>

        <template v-if="section.key !== 'excluded' || excludedOpen">
          <EmptyState
            v-if="groupedItems[section.key].length === 0"
            :title="section.emptyTitle"
            compact
          />
          <template v-else>
            <div
              v-for="group in groupedItems[section.key]"
              :key="`${section.key}-${group.category}`"
              class="category-group"
            >
              <h5 class="category-title">{{ group.category }}</h5>
              <div class="item-grid">
                <template v-for="item in group.items" :key="item.id">
                  <CandidateCard
                    v-if="section.key === 'pending'"
                    :item="item"
                    :detail="detailCache[item.id]"
                    :detail-loading="detailLoadingId === item.id"
                    :busy="busyId === item.id"
                    @load-detail="onLoadDetail"
                    @confirm="onCandidateConfirm(item, $event)"
                    @exclude="onExclude(item)"
                  />

                  <EntryCard v-else class="archive-item">
                    <template #title>
                      <div class="item-title-row">
                        <h4 class="item-name">{{ item.name }}</h4>
                        <StatusBadge
                          v-if="item.has_open_difference && section.key !== 'excluded'"
                          text="存在待处理差异"
                          tone="warning"
                        />
                        <StatusBadge
                          v-if="item.source_status !== 'available'"
                          :text="ITEM_SOURCE_STATUS_TEXT[item.source_status]"
                          :tone="sourceStatusTone(item)"
                        />
                        <StatusBadge
                          v-if="item.condition_label !== null && item.condition_label !== undefined"
                          :text="`条件：${item.condition_label}`"
                        />
                      </div>
                    </template>

                    <template #actions>
                      <el-button
                        v-if="item.has_open_difference && section.key !== 'excluded'"
                        size="small"
                        type="warning"
                        plain
                        :disabled="differenceBusy || busyId === item.id"
                        @click="openDifference(item)"
                      >
                        处理差异
                      </el-button>
                      <el-button
                        v-if="section.key === 'excluded'"
                        size="small"
                        :loading="busyId === item.id"
                        :disabled="busyId !== null && busyId !== item.id"
                        @click="onRestore(item)"
                      >
                        恢复
                      </el-button>
                      <el-button
                        v-if="section.key === 'recheck'"
                        size="small"
                        type="warning"
                        plain
                        :loading="busyId === item.id"
                        :disabled="busyId !== null && busyId !== item.id"
                        @click="openRecheck(item)"
                      >
                        {{ recheckOpenId === item.id ? "收起核对" : "重新核对" }}
                      </el-button>
                    </template>

                    <template #meta>
                      <span>{{ item.nature }}</span>
                      <span>·</span>
                      <span>值类型：{{ ITEM_VALUE_TYPE_TEXT[item.value_type] }}</span>
                      <span>·</span>
                      <span>来源 {{ item.assertion_count }} 条</span>
                      <span>·</span>
                      <span>版本 {{ item.version }}</span>
                    </template>

                    <div class="archive-value">
                      <span class="value-label">{{ valueLabel(section.key) }}</span>
                      <span class="value-text">{{ formatItemValue(item) }}</span>
                    </div>

                    <p v-if="section.key === 'recheck'" class="recheck-hint">
                      点击“重新核对”查看原确认值与来源修改前后内容；打开面板本身不改变状态。
                    </p>
                  </EntryCard>
                </template>
              </div>
            </div>

            <div v-if="section.key === 'recheck' && recheckItem !== null" class="recheck-wrap">
              <RecheckPanel
                :item="recheckItem"
                :busy="busyId === recheckItem.id"
                @resolve="onResolveRecheck"
              />
            </div>
          </template>
        </template>

        <template v-else>
          <EmptyState
            v-if="sectionCount('excluded') === 0"
            :title="section.emptyTitle"
            compact
          />
          <p v-else class="collapsed-hint">
            已排除 {{ sectionCount("excluded") }} 条，点击“展开”查看与恢复。
          </p>
        </template>
      </section>
    </template>

    <DifferenceDrawer
      :item="differenceItem"
      :differences="activeDifferences"
      :loading="differenceLoading"
      :busy="differenceBusy"
      @close="closeDifference"
      @resolve="resolveDifference"
    />
  </div>
</template>

<style scoped>
.archive-tab {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.archive-loading {
  margin: 0;
  padding: 12px 0;
  font-size: 13px;
  color: #6b7280;
}

.archive-summary {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  padding-bottom: 10px;
  border-bottom: 1px solid #e5e7eb;
}

.refresh-hint {
  font-size: 11px;
  color: #9ca3af;
}

.archive-section {
  border-top: 1px solid #eef1f5;
  padding-top: 12px;
}

.archive-section:first-of-type {
  border-top: none;
  padding-top: 0;
}

.section-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.section-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: #111827;
}

.section-count {
  font-size: 12px;
  color: #6b7280;
}

.section-note {
  font-size: 11px;
  color: #9ca3af;
}

.section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.category-group {
  margin-top: 12px;
}

.category-title {
  margin: 0 0 8px;
  font-size: 12px;
  font-weight: 600;
  color: #4b5563;
}

.item-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 10px;
}

.archive-item {
  height: 100%;
  box-sizing: border-box;
}

.item-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.item-name {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  overflow-wrap: anywhere;
}

.archive-value {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
}

.value-label {
  flex-shrink: 0;
  font-size: 12px;
  color: #6b7280;
}

.value-text {
  font-size: 16px;
  font-weight: 600;
  color: #111827;
  overflow-wrap: anywhere;
}

.recheck-hint {
  margin: 8px 0 0;
  font-size: 11px;
  color: #9ca3af;
  line-height: 1.6;
}

.recheck-wrap {
  margin-top: 12px;
}

.collapsed-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: #6b7280;
}

@media (max-width: 768px) {
  .item-grid {
    grid-template-columns: 1fr;
  }
}
</style>
