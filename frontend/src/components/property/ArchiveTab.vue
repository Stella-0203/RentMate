<script setup lang="ts">
/**
 * F12 房源档案总览 + F13 候选确认 + F15 来源抽屉 + F16 手动录入入口
 *
 * 业务边界：
 *   - 四分区严格按 confirm_status：pending / confirmed / recheck / excluded；
 *     只有 confirmed 属于有效档案，pending/recheck/excluded 都不是有效档案；
 *   - 列表按正式契约 GET /properties/{pid}/items 的 confirm_status/category/page/size
 *     分区请求；GET /properties/{pid}/overview 只提供分区计数与徽标；
 *   - category 是开放字符串（契约无闭集）：筛选项来自已加载类别与设计建议，可自行输入；
 *   - 候选确认/修改后确认/排除、已排除恢复、待复核四出口、差异处理保留既有契约调用；
 *   - F15 来源与历史抽屉只展示真实断言/历史/原文；F16 手动录入创建结果必为 pending。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isHttpStatus } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { formatItemValue } from "../../utils/item-value"
import { candidateConfirmBlockReason } from "../../utils/items"
import EmptyState from "../EmptyState.vue"
import EntryCard from "../EntryCard.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import CandidateCard from "./CandidateCard.vue"
import DifferenceDrawer from "./DifferenceDrawer.vue"
import ItemSourceDrawer from "./ItemSourceDrawer.vue"
import ManualItemDialog from "./ManualItemDialog.vue"
import RecheckPanel from "./RecheckPanel.vue"
import { ITEM_SOURCE_STATUS_TEXT, ITEM_VALUE_TYPE_TEXT } from "../../types/enums"
import type {
  Difference,
  Item,
  ItemConfirmStatus,
  ItemDetail,
  ItemValueInput,
  PageMeta,
  PropertyOverview,
  RecheckSplitPayload,
  RecheckValueInput,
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

interface SectionState {
  items: Item[]
  total: number
  page: number
  pageCount: number
}

interface SectionPayload {
  key: SectionKey
  body: PageMeta & { items: Item[] }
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

/** 分页 size 契约上限 100；默认 20 与 yaml 一致 */
const PAGE_SIZE_OPTIONS = [5, 10, 20, 50] as const
const DEFAULT_PAGE_SIZE = 20

/** 产品设计建议类别；category 本身是开放字符串，允许自行输入 */
const DEFAULT_CATEGORIES = [
  "位置与交通",
  "房屋基本情况",
  "租金与费用",
  "房屋设施",
  "居住环境",
  "租赁条件",
  "其他",
] as const

const props = defineProps<{ pid: string }>()

function emptySection(): SectionState {
  return { items: [], total: 0, page: 1, pageCount: 1 }
}

const sections = reactive<Record<SectionKey, SectionState>>({
  pending: emptySection(),
  confirmed: emptySection(),
  recheck: emptySection(),
  excluded: emptySection(),
})
const sectionLoading = reactive<Record<SectionKey, boolean>>({
  pending: false,
  confirmed: false,
  recheck: false,
  excluded: false,
})

const overview = ref<PropertyOverview | null>(null)
const overviewDegraded = ref(false)
const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)

const categoryFilter = ref("")
const pageSize = ref<number>(DEFAULT_PAGE_SIZE)
const categoryOptions = ref<string[]>([...DEFAULT_CATEGORIES])
const excludedOpen = ref(false)

const detailCache = reactive<Record<string, ItemDetail>>({})
const detailLoadingId = ref<string | null>(null)
const recheckOpenId = ref<string | null>(null)
const busyId = ref<string | null>(null)

const differenceItemId = ref<string | null>(null)
const differenceCache = reactive<Record<string, Difference[]>>({})
const differenceLoadingId = ref<string | null>(null)
const differenceBusy = ref(false)

const manualOpen = ref(false)
const sourceItemId = ref<string | null>(null)
let sourceOpenSeq = 0

let requestSeq = 0

const activeCategory = computed(() => (categoryFilter.value ?? "").trim())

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

function rememberCategories(list: Item[]): void {
  const values = new Set(categoryOptions.value)
  let changed = false
  for (const item of list) {
    if (item.category !== "" && !values.has(item.category)) {
      values.add(item.category)
      changed = true
    }
  }
  if (changed) {
    categoryOptions.value = Array.from(values).sort((left, right) =>
      left.localeCompare(right, "zh-Hans-CN"),
    )
  }
}

function findItem(itemId: string): Item | null {
  for (const section of SECTION_DEFS) {
    const found = sections[section.key].items.find((item) => item.id === itemId)
    if (found !== undefined) {
      return found
    }
  }
  return null
}

/* ---------------------------------------------------------------------------
 * 列表请求（分页/筛选以正式契约为准）
 * ------------------------------------------------------------------------- */

async function requestSection(
  key: SectionKey,
  page: number,
  seq: number,
): Promise<SectionPayload | null> {
  const query: Record<string, string> = {
    confirm_status: key,
    page: String(page),
    size: String(pageSize.value),
  }
  if (activeCategory.value !== "") {
    query.category = activeCategory.value
  }
  const response = await apiRequest<PageMeta & { items: Item[] }>({
    path: `/properties/${props.pid}/items`,
    query,
  })
  if (!isActive(seq)) {
    return null
  }
  const body = response.body
  if (body === null || !Array.isArray(body.items)) {
    throw new Error("档案响应数据为空，请重试")
  }
  return { key, body }
}

function applySection(key: SectionKey, body: PageMeta & { items: Item[] }): void {
  const state = sections[key]
  state.items = body.items
  state.total = body.total
  state.page = body.page >= 1 ? body.page : 1
  state.pageCount = Math.max(1, Math.ceil(body.total / Math.max(1, body.size)))
  rememberCategories(body.items)
}

async function loadArchive(silent = false): Promise<void> {
  if (props.pid === "") {
    error.value = "缺少房源标识，无法加载档案"
    loading.value = false
    refreshing.value = false
    return
  }
  requestSeq += 1
  const seq = requestSeq
  if (!silent) {
    loading.value = true
  } else {
    refreshing.value = true
  }
  error.value = null

  const overviewTask = apiRequest<PropertyOverview>({
    path: `/properties/${props.pid}/overview`,
  }).then(
    (response) => ({ ok: true as const, body: response.body }),
    (err: unknown) => ({ ok: false as const, error: err }),
  )

  try {
    const [sectionResults, overviewResult] = await Promise.all([
      Promise.allSettled(
        SECTION_DEFS.map((section) =>
          requestSection(section.key, sections[section.key].page, seq),
        ),
      ),
      overviewTask,
    ])
    if (!isActive(seq)) {
      return
    }

    const failed = sectionResults.find((result) => result.status === "rejected")
    if (failed !== undefined) {
      throw failed.reason
    }
    for (const result of sectionResults) {
      if (result.status === "fulfilled" && result.value !== null) {
        applySection(result.value.key, result.value.body)
      }
    }

    if (overviewResult.ok && overviewResult.body !== null) {
      overview.value = overviewResult.body
      overviewDegraded.value = false
    } else {
      overview.value = null
      overviewDegraded.value = true
    }

    // 动作后总数减少时，当前页可能越界：收敛到最后一页并重新拉取该分区
    const clamped: SectionKey[] = []
    for (const section of SECTION_DEFS) {
      const state = sections[section.key]
      if (state.page > state.pageCount) {
        state.page = state.pageCount
        clamped.push(section.key)
      }
    }
    if (clamped.length > 0) {
      const retryResults = await Promise.allSettled(
        clamped.map((key) => requestSection(key, sections[key].page, seq)),
      )
      if (!isActive(seq)) {
        return
      }
      const retryFailed = retryResults.find((result) => result.status === "rejected")
      if (retryFailed !== undefined) {
        throw retryFailed.reason
      }
      for (const result of retryResults) {
        if (result.status === "fulfilled" && result.value !== null) {
          applySection(result.value.key, result.value.body)
        }
      }
    }
  } catch (err) {
    if (isActive(seq)) {
      if (silent) {
        ElMessage.error(describeApiError(err))
      } else {
        error.value = describeApiError(err)
      }
    }
  } finally {
    if (isActive(seq)) {
      loading.value = false
      refreshing.value = false
    }
  }
}

async function reloadArchive(): Promise<void> {
  closeSourceDrawer()
  clearDetails()
  await loadArchive(true)
}

function onFilterChange(): void {
  categoryFilter.value = activeCategory.value
  for (const section of SECTION_DEFS) {
    sections[section.key].page = 1
  }
  void loadArchive(false)
}

function onPageSizeChange(): void {
  for (const section of SECTION_DEFS) {
    sections[section.key].page = 1
  }
  void loadArchive(false)
}

async function goPage(key: SectionKey, target: number): Promise<void> {
  const state = sections[key]
  if (sectionLoading[key] || target < 1 || target > state.pageCount) {
    return
  }
  const seq = requestSeq
  const previousPage = state.page
  state.page = target
  sectionLoading[key] = true
  try {
    const payload = await requestSection(key, target, seq)
    if (payload === null || seq !== requestSeq) {
      return
    }
    applySection(key, payload.body)
  } catch (err) {
    if (seq === requestSeq) {
      state.page = previousPage
      ElMessage.error(describeApiError(err))
    }
  } finally {
    sectionLoading[key] = false
  }
}

/* ---------------------------------------------------------------------------
 * 信息项详情 / 差异 / 待复核
 * ------------------------------------------------------------------------- */

const differenceItem = computed<Item | null>(() => {
  const id = differenceItemId.value
  return id === null ? null : findItem(id)
})

const activeDifferences = computed<Difference[]>(() => {
  const id = differenceItemId.value
  return id === null ? [] : differenceCache[id] ?? []
})

const differenceLoading = computed<boolean>(() => {
  const id = differenceItemId.value
  return id !== null && differenceLoadingId.value === id && differenceCache[id] === undefined
})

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

/* ---------------------------------------------------------------------------
 * 档案操作
 * ------------------------------------------------------------------------- */

async function confirmItem(item: Item, value?: ItemValueInput): Promise<void> {
  if (busyId.value !== null) {
    return
  }
  // A6：待复核只能走 recheck 四出口，普通 confirm 仅对 pending 开放
  if (item.confirm_status !== "pending") {
    ElMessage.error("当前状态不能确认，请使用待复核处置")
    return
  }
  // A-04：来源全部失效/候选值已清除的候选不得重新确认（页面按钮与直接调用共用此守卫）
  const blockReason = candidateConfirmBlockReason(item, value !== undefined)
  if (blockReason !== null) {
    ElMessage.error(blockReason)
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
  outcome: "keep" | "adopt" | "split" | "uncertain"
  value?: RecheckValueInput
  split?: RecheckSplitPayload
}): Promise<void> {
  const itemId = recheckOpenId.value
  if (itemId === null || busyId.value !== null) {
    return
  }
  const item = findItem(itemId)
  if (item === null) {
    return
  }
  busyId.value = itemId
  try {
    const body: {
      outcome: string
      version: number
      payload?: RecheckValueInput | RecheckSplitPayload
    } = {
      outcome: payload.outcome,
      version: item.version,
    }
    if (payload.split !== undefined) {
      body.payload = payload.split
    } else if (payload.value !== undefined) {
      body.payload = payload.value
    }
    await apiRequest<{ items: Item[] }>({
      method: "POST",
      path: `/items/${itemId}/recheck`,
      body,
    })
    if (payload.outcome === "uncertain") {
      ElMessage.success("已标记不确定，信息仍保持待复核")
    } else if (payload.outcome === "split") {
      ElMessage.success("已拆分为两个条件并确认")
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

/* ---------------------------------------------------------------------------
 * F15 来源抽屉 / F16 手动录入
 * ------------------------------------------------------------------------- */

const sourceItem = computed<Item | null>(() => {
  const id = sourceItemId.value
  return id === null ? null : findItem(id)
})

async function openSource(item: Item): Promise<void> {
  sourceOpenSeq += 1
  const seq = sourceOpenSeq
  const detail = await loadDetail(item.id)
  if (detail !== null && seq === sourceOpenSeq) {
    sourceItemId.value = item.id
  }
}

function closeSourceDrawer(): void {
  sourceOpenSeq += 1
  sourceItemId.value = null
}

function onManualCreated(item: Item): void {
  ElMessage.success(`「${item.name}」已保存为待确认，请在待确认区确认后入档`)
  // 清空类别筛选并回到第 1 页，避免新建项被当前筛选隐藏
  categoryFilter.value = ""
  for (const section of SECTION_DEFS) {
    sections[section.key].page = 1
  }
  void loadArchive(true)
}

/* ---------------------------------------------------------------------------
 * 分区/分组展示
 * ------------------------------------------------------------------------- */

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
  pending: groupByCategory(sections.pending.items),
  confirmed: groupByCategory(sections.confirmed.items),
  recheck: groupByCategory(sections.recheck.items),
  excluded: groupByCategory(sections.excluded.items),
}))

function sectionCount(key: SectionKey): number {
  if (activeCategory.value !== "") {
    return sections[key].total
  }
  return overview.value?.sections[key] ?? sections[key].total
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

const recheckPanelItem = computed<ItemDetail | null>(() => {
  const detail = recheckItem.value
  if (detail === null) {
    return null
  }
  return sections.recheck.items.some((item) => item.id === detail.id) ? detail : null
})

const badges = computed(() => overview.value?.badges ?? null)

/* 分页后目标项不在当前页时关闭浮层，避免翻页返回时意外重新打开 */
watch(sourceItem, (item) => {
  if (item === null && sourceItemId.value !== null) {
    closeSourceDrawer()
  }
})

watch(differenceItem, (item) => {
  if (item === null && differenceItemId.value !== null) {
    differenceItemId.value = null
  }
})

watch(recheckPanelItem, (item) => {
  if (item === null && recheckOpenId.value !== null) {
    recheckOpenId.value = null
  }
})

/* ---------------------------------------------------------------------------
 * 监听
 * ------------------------------------------------------------------------- */

watch(
  () => props.pid,
  () => {
    requestSeq += 1
    categoryFilter.value = ""
    pageSize.value = DEFAULT_PAGE_SIZE
    categoryOptions.value = [...DEFAULT_CATEGORIES]
    for (const section of SECTION_DEFS) {
      sections[section.key] = emptySection()
      sectionLoading[section.key] = false
    }
    overview.value = null
    overviewDegraded.value = false
    error.value = null
    loading.value = false
    refreshing.value = false
    excludedOpen.value = false
    manualOpen.value = false
    closeSourceDrawer()
    clearDetails()
    clearDifferenceState()
    void loadArchive()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  requestSeq += 1
  sourceOpenSeq += 1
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
      <div class="archive-toolbar">
        <div class="filter-group">
          <el-select
            v-model="categoryFilter"
            class="category-select"
            clearable
            filterable
            allow-create
            default-first-option
            placeholder="全部类别"
            @change="onFilterChange"
          >
            <el-option
              v-for="category in categoryOptions"
              :key="category"
              :label="category"
              :value="category"
            />
          </el-select>
          <el-select v-model="pageSize" class="page-size-select" @change="onPageSizeChange">
            <el-option
              v-for="size in PAGE_SIZE_OPTIONS"
              :key="size"
              :label="`每区 ${size} 条`"
              :value="size"
            />
          </el-select>
        </div>
        <div class="toolbar-actions">
          <el-button size="small" :loading="refreshing" @click="reloadArchive()">刷新</el-button>
          <el-button size="small" type="primary" class="rm-brand-btn" @click="manualOpen = true">
            手动录入
          </el-button>
        </div>
      </div>
      <p v-if="activeCategory !== ''" class="filter-hint">
        当前按类别「{{ activeCategory }}」筛选；差异与来源徽标仍为全量口径。
      </p>
      <p v-if="overviewDegraded" class="filter-hint">
        档案汇总暂不可用，分区计数按列表结果展示。
      </p>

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
          <span v-if="sectionLoading[section.key]" class="refresh-hint">正在加载…</span>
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
                    @source="openSource(item)"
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
                      <el-button size="small" text @click="openSource(item)">来源与历史</el-button>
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

            <div v-if="section.key === 'recheck' && recheckPanelItem !== null" class="recheck-wrap">
              <RecheckPanel
                :item="recheckPanelItem"
                :busy="busyId === recheckPanelItem.id"
                @resolve="onResolveRecheck"
              />
            </div>
          </template>

          <div v-if="sections[section.key].total > 0" class="section-pager">
            <span class="pager-summary">
              共 {{ sections[section.key].total }} 条 · 第 {{ sections[section.key].page }} /
              {{ sections[section.key].pageCount }} 页
            </span>
            <div class="pager-actions">
              <el-button
                size="small"
                text
                :disabled="sections[section.key].page <= 1 || sectionLoading[section.key]"
                @click="goPage(section.key, sections[section.key].page - 1)"
              >
                上一页
              </el-button>
              <el-button
                size="small"
                text
                :disabled="
                  sections[section.key].page >= sections[section.key].pageCount ||
                  sectionLoading[section.key]
                "
                @click="goPage(section.key, sections[section.key].page + 1)"
              >
                下一页
              </el-button>
            </div>
          </div>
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

    <ItemSourceDrawer
      :item="sourceItem"
      :pid="pid"
      :detail="sourceItem !== null ? detailCache[sourceItem.id] : undefined"
      @close="closeSourceDrawer"
    />

    <ManualItemDialog
      v-model="manualOpen"
      :pid="pid"
      :category-suggestions="categoryOptions"
      @created="onManualCreated"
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

.archive-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.filter-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.category-select {
  width: 180px;
}

.page-size-select {
  width: 130px;
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.filter-hint {
  margin: -6px 0 0;
  font-size: 11px;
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

.section-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed #eef1f5;
}

.pager-summary {
  font-size: 11px;
  color: #6b7280;
}

.pager-actions {
  display: flex;
  align-items: center;
  gap: 4px;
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

  .archive-toolbar {
    align-items: stretch;
  }

  .filter-group {
    width: 100%;
  }

  .category-select,
  .page-size-select {
    width: 100%;
  }

  .toolbar-actions {
    width: 100%;
  }
}
</style>
