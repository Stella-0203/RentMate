<script setup lang="ts">
/**
 * F09 比较方案 / F10 比较结果（同一路由的两个阶段）
 *
 * 正式定义：F09 决定比哪些房、按哪些维度比并生成；F10 展示不可变快照，
 * 过期只标记 stale，不改快照，来源复用 F15。
 *
 * 2026-12-05：已接入创建方案（计划工作台入口）、编辑维度（整体替换）、
 * 加入/移除参与房源、生成快照。只渲染 info_status/match_status，不自行计算
 * 匹配结论；不增加评分权重或推荐；stale 与原因只读接口字段。
 */
import { computed, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import {
  describeApiError,
  isNotFoundError,
  isValidationError,
} from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import AppShell from "../../components/AppShell.vue"
import EmptyState from "../../components/EmptyState.vue"
import ErrorState from "../../components/ErrorState.vue"
import PageError from "../../components/PageError.vue"
import StatusBadge from "../../components/StatusBadge.vue"
import ItemSourceDrawer from "../../components/property/ItemSourceDrawer.vue"
import {
  COMPARISON_DIMENSION_SOURCE_TEXT,
  COMPARISON_MATCH_STATUS_TEXT,
  PROPERTY_STATUS_TEXT,
} from "../../types/enums"
import {
  STALE_REASON_TEXT,
  comparisonInfoTone,
  comparisonMatchTone,
} from "../../utils/comparisons"
import type {
  ComparisonDimension,
  ComparisonDimensionSource,
  ComparisonPlan,
  Item,
  ItemDetail,
  Plan,
  Property,
  Result,
  ResultCell,
  ResultRow,
  StaleReason,
} from "../../types/api"

const route = useRoute()
const router = useRouter()

const planId = computed(() => {
  const raw = route.params.planId
  return typeof raw === "string" ? raw : ""
})

const comparisonId = computed(() => {
  const raw = route.params.cid
  return typeof raw === "string" ? raw : ""
})

const resultId = computed(() => {
  const raw = route.query.result
  return typeof raw === "string" && raw !== "" ? raw : null
})

const plan = ref<Plan | null>(null)
const comparison = ref<ComparisonPlan | null>(null)
const properties = ref<Property[]>([])
const results = ref<{ id: string; created_at: string; stale: boolean }[]>([])
const result = ref<Result | null>(null)

const loading = ref(false)
const error = ref<string | null>(null)
const notFoundKind = ref<"plan" | "comparison" | "result" | null>(null)

const sourceItem = ref<ItemDetail | null>(null)
const sourcePid = ref("")
const sourceLoadingId = ref<string | null>(null)

interface DimensionDraft {
  name: string
  note: string
  source: ComparisonDimensionSource
  sort_order: number
}

/** 常用比较项目：用户不需要理解 item_code，选名称即可 */
const COMMON_DIMENSION_NAMES = [
  "租金",
  "押金",
  "付款方式",
  "入住时间",
  "可否养猫",
  "通勤时间",
  "朝向",
  "物业费",
  "面积",
  "户型",
  "楼层",
] as const

/** F08 编辑维度 / 增删房源 / 生成快照 */
const dimensionDialogOpen = ref(false)
const dimensionDrafts = ref<DimensionDraft[]>([])
const dimensionSaving = ref(false)
const dimensionError = ref<string | null>(null)
const dimensionAddName = ref("")
const dimensionItemNames = ref<string[]>([])
const dimensionItemCodes = ref<Map<string, Set<string | null>>>(new Map())
const dimensionItemsLoading = ref(false)
const dimensionItemsWarn = ref<string | null>(null)

interface CoverageSummary {
  properties: number
  dimensions: number
  missing: number
  pending: number
  confirmed: number
}

const coverage = ref<CoverageSummary | null>(null)
const coverageLoading = ref(false)

const addPropertyDialogOpen = ref(false)
const planProperties = ref<Property[]>([])
const addPropertyLoading = ref(false)
const addPropertyError = ref<string | null>(null)
const addPropertyId = ref("")
const addPropertySaving = ref(false)

const removingPropertyId = ref<string | null>(null)
const propertyActionError = ref<string | null>(null)

const generating = ref(false)
const generateError = ref<string | null>(null)

let requestSeq = 0

const pageTitle = computed(() => (result.value === null ? "比较方案" : "比较结果"))
const backTo = computed(() => `/plans/${planId.value}`)

function formatDateTime(iso: string | undefined): string {
  if (iso === undefined || iso === "") {
    return "—"
  }
  return iso.replace("T", " ").slice(0, 16)
}

function staleReasonText(reason: StaleReason): string {
  return STALE_REASON_TEXT[reason] ?? "输入已变化"
}

/** 结果矩阵里的信息状态用完整自然语言展示，避免被读成“符合/不符合” */
function infoStatusLabel(status: ResultCell["info_status"]): string {
  switch (status) {
    case "confirmed":
      return "已确认的信息"
    case "pending":
      return "信息待确认"
    case "difference":
      return "不同房源存在差异"
    case "not_applicable":
      return "不适用"
    default:
      return "暂无相关记录"
  }
}

function sortedDimensions(): ComparisonDimension[] {
  const dimensions = comparison.value?.dimensions ?? []
  return [...dimensions].sort((left, right) => left.sort_order - right.sort_order)
}

interface DisplayColumn {
  property_id: string
  property_name: string
}

interface DisplayCell {
  column: DisplayColumn
  cell: ResultCell | undefined
}

interface DisplayRow {
  dimension: ComparisonDimension
  condition_label?: string | null
  cells: DisplayCell[]
}

const displayColumns = computed<DisplayColumn[]>(() =>
  (result.value?.columns ?? []).map((column) => ({
    property_id: column.property_id ?? "",
    property_name: column.property_name?.trim() || "未命名房源",
  })),
)

const displayRows = computed<DisplayRow[]>(() => {
  const rows = result.value?.rows ?? []
  return rows.map((row) => ({
    dimension: row.dimension,
    condition_label: row.condition_label ?? null,
    cells: displayColumns.value.map((column) => ({
      column,
      cell: cellFor(row, column.property_id),
    })),
  }))
})

const displayCards = computed(() =>
  displayColumns.value.map((column) => ({
    column,
    rows: displayRows.value.map((row) => ({
      dimension: row.dimension,
      condition_label: row.condition_label,
      cell: row.cells.find((entry) => entry.column.property_id === column.property_id)?.cell,
    })),
  })),
)

/**
 * 结果摘要：仅按矩阵单元格的 info_status 做客观计数。
 * 不计算评分、权重、推荐或“更好”的结论；no_info 不推断为 false，
 * pending 不计入 confirmed。
 */
const resultStatusCounts = computed<Record<ResultCell["info_status"], number>>(() => {
  const counts: Record<ResultCell["info_status"], number> = {
    confirmed: 0,
    pending: 0,
    no_info: 0,
    difference: 0,
    not_applicable: 0,
  }
  for (const row of result.value?.rows ?? []) {
    for (const cell of row.cells) {
      counts[cell.info_status] += 1
    }
  }
  return counts
})

function propertyById(id: string): Property | undefined {
  return properties.value.find((property) => property.id === id)
}

function propertyName(id: string): string {
  return propertyById(id)?.name ?? `房源 ${id.slice(0, 8)}`
}

function cellFor(row: ResultRow, propertyId: string): ResultCell | undefined {
  return row.cells.find((cell) => cell.property_id === propertyId)
}

function cellValue(cell: ResultCell | undefined): string {
  const display = cell?.value_display?.trim() ?? ""
  return display === "" ? "—" : display
}

function cellIsMuted(cell: ResultCell): boolean {
  return cell.info_status === "no_info" || cell.info_status === "not_applicable"
}

async function loadProperties(ids: string[]): Promise<void> {
  const loaded = await Promise.all(
    ids.map(async (id) => {
      try {
        const response = await apiRequest<Property>({ path: `/properties/${id}` })
        return response.body ?? undefined
      } catch {
        return undefined
      }
    }),
  )
  properties.value = loaded.filter((property): property is Property => property !== undefined)
}

async function loadResult(id: string): Promise<void> {
  const response = await apiRequest<Result>({ path: `/results/${id}` })
  if (response.body === null) {
    throw new Error("比较结果响应为空")
  }
  if (response.body.comparison_id !== comparisonId.value) {
    notFoundKind.value = "result"
    result.value = null
    return
  }
  result.value = response.body
}

async function loadPage(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  loading.value = true
  error.value = null
  notFoundKind.value = null
  plan.value = null
  comparison.value = null
  properties.value = []
  results.value = []
  result.value = null
  sourceItem.value = null
  planProperties.value = []

  if (planId.value === "" || comparisonId.value === "") {
    notFoundKind.value = "comparison"
    loading.value = false
    return
  }

  try {
    const planResponse = await apiRequest<Plan>({ path: `/plans/${planId.value}` })
    if (seq !== requestSeq) {
      return
    }
    if (planResponse.body === null) {
      error.value = "计划响应为空，请重试"
      return
    }
    plan.value = planResponse.body

    const comparisonResponse = await apiRequest<ComparisonPlan>({
      path: `/comparisons/${comparisonId.value}`,
    })
    if (seq !== requestSeq) {
      return
    }
    if (comparisonResponse.body === null) {
      error.value = "比较方案响应为空，请重试"
      return
    }
    if (comparisonResponse.body.plan_id !== planId.value) {
      notFoundKind.value = "comparison"
      return
    }
    comparison.value = comparisonResponse.body

    await loadProperties(comparisonResponse.body.property_ids)
    if (seq !== requestSeq) {
      return
    }

    const resultsResponse = await apiRequest<{
      items: { id: string; created_at: string; stale: boolean }[]
    }>({ path: `/comparisons/${comparisonId.value}/results` })
    if (seq !== requestSeq) {
      return
    }
    if (resultsResponse.body === null) {
      error.value = "比较结果列表响应为空，请重试"
      return
    }
    results.value = resultsResponse.body.items

    if (resultId.value !== null) {
      await loadResult(resultId.value)
    }
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    if (isNotFoundError(err)) {
      notFoundKind.value =
        plan.value === null ? "plan" : resultId.value !== null ? "result" : "comparison"
      return
    }
    error.value = describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

function openResult(id: string): void {
  void router.push({ query: { ...route.query, result: id } })
}

function closeResult(): void {
  const query = { ...route.query }
  delete query.result
  void router.push({ query })
}

async function openSource(cell: ResultCell): Promise<void> {
  const itemId = cell.source_item_id
  if (itemId === undefined || itemId === null || itemId === "") {
    return
  }
  if (sourceLoadingId.value !== null) {
    return
  }
  sourceLoadingId.value = itemId
  try {
    const response = await apiRequest<ItemDetail>({ path: `/items/${itemId}` })
    if (response.body === null) {
      ElMessage.error("信息项详情为空，请重试")
      return
    }
    sourcePid.value = cell.property_id
    sourceItem.value = response.body
  } catch (err) {
    ElMessage.error(isNotFoundError(err) ? "来源信息项不存在或不可访问" : describeApiError(err))
  } finally {
    sourceLoadingId.value = null
  }
}

/* ---------------------------------------------------------------------------
 * F08 方案编辑：维度整体替换 / 加入房源 / 移除房源 / 生成快照
 * ------------------------------------------------------------------------- */

function openDimensionEditor(): void {
  if (comparison.value === null) {
    return
  }
  dimensionDrafts.value = sortedDimensions().map((dimension, index) => ({
    name: dimension.name,
    note: dimension.note ?? "",
    source: dimension.source,
    sort_order: index + 1,
  }))
  dimensionError.value = null
  dimensionAddName.value = ""
  dimensionDialogOpen.value = true
  if (!dimensionItemsLoading.value) {
    void loadDimensionItemNames()
  }
}

/** 读取参与房源的档案信息名称，用于下拉选择和自动匹配；不暴露 item_code */
async function loadDimensionItemNames(): Promise<void> {
  const current = comparison.value
  if (current === null) {
    return
  }
  dimensionItemsLoading.value = true
  dimensionItemsWarn.value = null
  const names = new Set<string>()
  const codes = new Map<string, Set<string | null>>()
  let failed = 0
  await Promise.all(
    current.property_ids.map(async (propertyId) => {
      try {
        const list = await fetchAllPages<Item>(
          `/properties/${propertyId}/items`,
          () => true,
        )
        if (list === null) {
          return
        }
        for (const item of list) {
          const name = item.name.trim()
          if (name === "") {
            continue
          }
          names.add(name)
          const codeSet = codes.get(name) ?? new Set<string | null>()
          codeSet.add(item.item_code ?? null)
          codes.set(name, codeSet)
        }
      } catch {
        failed += 1
      }
    }),
  )
  dimensionItemNames.value = Array.from(names).sort((left, right) =>
    left.localeCompare(right, "zh-Hans-CN"),
  )
  dimensionItemCodes.value = codes
  if (failed > 0) {
    dimensionItemsWarn.value = `${failed} 套房源的档案信息读取失败；仍可手动输入比较项目。`
  }
  dimensionItemsLoading.value = false
}

const dimensionChoices = computed<string[]>(() => {
  const selected = new Set(dimensionDrafts.value.map((dimension) => dimension.name))
  return Array.from(new Set<string>([...COMMON_DIMENSION_NAMES, ...dimensionItemNames.value]))
    .filter((name) => !selected.has(name))
})

function dimensionHasArchiveInfo(name: string): boolean {
  return dimensionItemNames.value.includes(name)
}

function itemCodeForDimension(name: string): string | null {
  const codeSet = dimensionItemCodes.value.get(name)
  if (codeSet !== undefined) {
    // 各房源同名信息的代码不一致（或有些没有代码）时，退回按名称匹配
    if (codeSet.size !== 1) {
      return null
    }
    return Array.from(codeSet)[0] ?? null
  }
  return sortedDimensions().find((dimension) => dimension.name === name)?.item_code ?? null
}

function addDimensionByName(raw: string): void {
  const name = raw.trim()
  if (name === "") {
    dimensionError.value = "请选择或输入要比较的内容"
    return
  }
  if (name.length > 40) {
    dimensionError.value = "比较项目名称不能超过 40 个字符"
    return
  }
  if (dimensionDrafts.value.some((dimension) => dimension.name === name)) {
    dimensionError.value = `「${name}」已经在比较项目里了`
    return
  }
  dimensionDrafts.value = [
    ...dimensionDrafts.value,
    {
      name,
      note: "",
      source: (COMMON_DIMENSION_NAMES as readonly string[]).includes(name) ? "default" : "custom",
      sort_order: dimensionDrafts.value.length + 1,
    },
  ]
  dimensionAddName.value = ""
  dimensionError.value = null
}

function removeDimensionRow(index: number): void {
  dimensionDrafts.value = dimensionDrafts.value
    .filter((_, position) => position !== index)
    .map((dimension, position) => ({ ...dimension, sort_order: position + 1 }))
}

function moveDimensionRow(index: number, offset: number): void {
  const target = index + offset
  if (target < 0 || target >= dimensionDrafts.value.length) {
    return
  }
  const next = [...dimensionDrafts.value]
  const [moved] = next.splice(index, 1)
  if (moved === undefined) {
    return
  }
  next.splice(target, 0, moved)
  dimensionDrafts.value = next.map((dimension, position) => ({
    ...dimension,
    sort_order: position + 1,
  }))
}

async function saveDimensions(): Promise<void> {
  const current = comparison.value
  if (current === null || dimensionSaving.value) {
    return
  }
  if (dimensionItemsLoading.value) {
    dimensionError.value = "正在读取档案信息，请稍候再保存"
    return
  }
  for (const [index, dimension] of dimensionDrafts.value.entries()) {
    if (dimension.name.trim() === "") {
      dimensionError.value = `第 ${index + 1} 个比较项目缺少名称`
      return
    }
  }
  dimensionSaving.value = true
  dimensionError.value = null
  try {
    const response = await apiRequest<ComparisonPlan>({
      method: "PATCH",
      path: `/comparisons/${current.id}`,
      body: {
        dimensions: dimensionDrafts.value.map((dimension) => ({
          name: dimension.name.trim(),
          // 自动匹配档案字段；用户永远不需要看到或填写 item_code
          item_code: itemCodeForDimension(dimension.name),
          note: dimension.note.trim() === "" ? null : dimension.note.trim(),
          source: dimension.source,
          sort_order: dimension.sort_order,
        })),
      },
    })
    if (response.body === null) {
      dimensionError.value = "比较项目保存响应为空，请重试"
      return
    }
    comparison.value = response.body
    dimensionDialogOpen.value = false
    ElMessage.success("比较项目已保存；已有快照不会被改写")
    await reloadResults()
  } catch (error) {
    dimensionError.value = isValidationError(error)
      ? describeApiError(error)
      : describeApiError(error)
  } finally {
    dimensionSaving.value = false
  }
}

/** 生成前读取一次信息覆盖情况，用于提示缺失/待确认，不改变快照内容 */
async function loadCoverage(): Promise<void> {
  const current = comparison.value
  if (current === null) {
    return
  }
  coverageLoading.value = true
  const itemsByProperty = new Map<string, Item[]>()
  await Promise.all(
    current.property_ids.map(async (propertyId) => {
      try {
        const list = await fetchAllPages<Item>(
          `/properties/${propertyId}/items`,
          () => true,
        )
        if (list !== null) {
          itemsByProperty.set(propertyId, list)
        }
      } catch {
        // 覆盖情况只是提示；读取失败不阻止生成，生成仍以服务端结果为准
      }
    }),
  )
  const dimensions = sortedDimensions()
  let missing = 0
  let pending = 0
  let confirmed = 0
  for (const dimension of dimensions) {
    for (const propertyId of current.property_ids) {
      const items = itemsByProperty.get(propertyId) ?? []
      const item =
        items.find((candidate) => candidate.name === dimension.name) ??
        (dimension.item_code !== null && dimension.item_code !== undefined
          ? items.find((candidate) => candidate.item_code === dimension.item_code)
          : undefined)
      if (item === undefined || item.confirm_status === "excluded") {
        missing += 1
      } else if (item.confirm_status === "confirmed" && !item.has_open_difference) {
        confirmed += 1
      } else {
        pending += 1
      }
    }
  }
  coverage.value = {
    properties: current.property_ids.length,
    dimensions: dimensions.length,
    missing,
    pending,
    confirmed,
  }
  coverageLoading.value = false
}

async function reloadResults(): Promise<void> {
  if (comparison.value === null) {
    return
  }
  const response = await apiRequest<{
    items: { id: string; created_at: string; stale: boolean }[]
  }>({ path: `/comparisons/${comparison.value.id}/results` })
  if (response.body !== null) {
    results.value = response.body.items
  }
}

async function openAddProperty(): Promise<void> {
  const current = comparison.value
  if (current === null) {
    return
  }
  addPropertyDialogOpen.value = true
  addPropertyError.value = null
  addPropertyId.value = ""
  if (planProperties.value.length > 0) {
    return
  }
  addPropertyLoading.value = true
  try {
    const list = await fetchAllPages<Property>(
      `/plans/${planId.value}/properties`,
      () => addPropertyDialogOpen.value,
    )
    if (list === null) {
      return
    }
    planProperties.value = list
  } catch (error) {
    addPropertyError.value = describeApiError(error)
  } finally {
    addPropertyLoading.value = false
  }
}

function addableProperties(): Property[] {
  const current = comparison.value
  if (current === null) {
    return []
  }
  return planProperties.value.filter(
    (property) => !current.property_ids.includes(property.id),
  )
}

async function addProperty(): Promise<void> {
  const current = comparison.value
  if (current === null || addPropertyId.value === "" || addPropertySaving.value) {
    return
  }
  addPropertySaving.value = true
  addPropertyError.value = null
  try {
    const response = await apiRequest<ComparisonPlan>({
      method: "POST",
      path: `/comparisons/${current.id}/properties`,
      body: { property_id: addPropertyId.value },
    })
    if (response.body === null) {
      addPropertyError.value = "加入房源响应为空，请重试"
      return
    }
    comparison.value = response.body
    const added = planProperties.value.find(
      (property) => property.id === addPropertyId.value,
    )
    if (added !== undefined && !properties.value.some((property) => property.id === added.id)) {
      properties.value = [...properties.value, added]
    }
    addPropertyDialogOpen.value = false
    ElMessage.success("已加入比较方案；已有快照不会被改写")
  } catch (error) {
    addPropertyError.value = isValidationError(error)
      ? describeApiError(error)
      : describeApiError(error)
  } finally {
    addPropertySaving.value = false
  }
}

async function removeProperty(propertyId: string): Promise<void> {
  const current = comparison.value
  if (current === null || removingPropertyId.value !== null) {
    return
  }
  const name = propertyName(propertyId)
  const confirmed = await confirmAction({
    title: "移除参与房源",
    message:
      `将从比较方案中移除「${name}」。已生成的快照不会被修改，也不会删除房源本身。` +
      "移除后少于两套房源将无法生成新快照。",
    confirmText: "移除",
    cancelText: "取消",
  })
  if (!confirmed) {
    return
  }
  removingPropertyId.value = propertyId
  propertyActionError.value = null
  try {
    const response = await apiRequest<null>({
      method: "DELETE",
      path: `/comparisons/${current.id}/properties/${propertyId}`,
    })
    if (response.status !== 204) {
      propertyActionError.value = "移除房源响应异常，请刷新确认。"
      return
    }
    comparison.value = {
      ...current,
      property_ids: current.property_ids.filter((id) => id !== propertyId),
    }
    ElMessage.success("已从比较方案移除房源")
  } catch (error) {
    if (isNotFoundError(error)) {
      await loadPage()
    } else {
      propertyActionError.value = describeApiError(error)
    }
  } finally {
    removingPropertyId.value = null
  }
}

async function generateSnapshot(): Promise<void> {
  const current = comparison.value
  if (current === null || generating.value) {
    return
  }
  if (current.property_ids.length < 2) {
    generateError.value = "参与房源不足两套，无法生成快照。"
    return
  }
  await loadCoverage()
  const summary = coverage.value
  const coverageText =
    summary === null
      ? ""
      : `\n\n本次将比较 ${summary.properties} 套房源、${summary.dimensions} 个项目；` +
        `${summary.confirmed} 处已有确认信息，${summary.pending} 处待确认，${summary.missing} 处暂无信息。`
  const confirmed = await confirmAction({
    title: "生成比较快照",
    message:
      "会按当前参与房源和比较项目生成一份不可变快照，不会修改档案，也不会判定哪套更好。" +
      coverageText +
      "\n\n生成后即使档案变化，这份快照也不会自动更新。是否继续？",
    confirmText: "生成快照",
    cancelText: "取消",
  })
  if (!confirmed) {
    return
  }
  generating.value = true
  generateError.value = null
  try {
    const response = await apiRequest<Result & { replayed: boolean }>({
      method: "POST",
      path: `/comparisons/${current.id}/generate`,
      headers: { "Idempotency-Key": crypto.randomUUID() },
    })
    if (response.body === null) {
      generateError.value = "生成快照响应为空，请重试"
      return
    }
    ElMessage.success(response.body.replayed ? "已返回同一份快照（重复提交）" : "比较快照已生成")
    await reloadResults()
    openResult(response.body.id)
  } catch (error) {
    if (isValidationError(error)) {
      generateError.value = describeApiError(error)
    } else {
      generateError.value = describeApiError(error)
    }
  } finally {
    generating.value = false
  }
}

function retry(): void {
  void loadPage()
}

watch(
  () => [planId.value, comparisonId.value, resultId.value],
  () => {
    void loadPage()
  },
  { immediate: true },
)
</script>

<template>
  <AppShell :title="pageTitle" :back-to="backTo">
    <p v-if="loading" class="state-loading">正在加载比较数据…</p>

    <PageError
      v-else-if="notFoundKind === 'plan'"
      title="计划不存在或不可访问"
      hint="请返回计划列表重新选择。"
    >
      <el-button type="primary" class="rm-brand-btn" @click="router.push('/plans')">
        返回计划列表
      </el-button>
    </PageError>

    <PageError
      v-else-if="notFoundKind === 'comparison'"
      title="比较方案不存在或不可访问"
      hint="当前地址没有可展示的比较方案；请返回计划工作台重新选择或创建方案。"
    >
      <el-button type="primary" class="rm-brand-btn" @click="router.push(backTo)">
        返回计划工作台
      </el-button>
    </PageError>

    <PageError
      v-else-if="notFoundKind === 'result'"
      title="比较结果不存在或不属于当前方案"
      hint="结果快照不可跨方案读取，请返回方案后重新选择。"
    >
      <el-button type="primary" class="rm-brand-btn" @click="closeResult">
        返回比较方案
      </el-button>
    </PageError>

    <PageError v-else-if="error !== null" title="比较数据加载失败" :hint="error">
      <el-button type="primary" class="rm-brand-btn" :loading="loading" @click="retry">
        重试
      </el-button>
      <el-button @click="router.push(backTo)">返回计划工作台</el-button>
    </PageError>

    <template v-else-if="plan !== null && comparison !== null">
      <!-- F10 结果态 -->
      <template v-if="resultId !== null">
        <ErrorState
          v-if="result === null"
          message="比较结果不存在或不属于当前方案"
          hint="结果快照不可跨方案读取。"
          @retry="retry"
        />

        <template v-else>
          <section class="rm-panel result-head" aria-label="比较结果信息">
            <div class="result-head-main">
              <div class="result-title-row">
                <h1 class="result-title">比较结果快照</h1>
                <StatusBadge
                  :text="result.stale ? '可能过期' : '快照有效'"
                  :tone="result.stale ? 'warning' : 'success'"
                />
              </div>
              <p class="result-meta">
                所属计划：{{ plan.name }} · 方案：{{ comparison.name }} · 生成于
                {{ formatDateTime(result.created_at) }}
              </p>
              <p class="result-immutable">
                这是生成时的记录；之后房源档案变化不会自动更新。需要最新结果时，请重新生成快照。
              </p>
            </div>
            <div class="result-head-actions">
              <el-button size="small" @click="closeResult">返回方案</el-button>
            </div>
          </section>

          <el-alert
            v-if="result.stale"
            type="warning"
            :closable="false"
            show-icon
            class="stale-alert"
            title="该结果可能已过期"
          >
            <p class="stale-reasons">
              原因：{{ (result.stale_reason ?? []).map(staleReasonText).join("、") || "输入已变化" }}。
              快照内容不会被修改，也不会自动重算。
            </p>
          </el-alert>

          <section class="rm-panel result-summary" aria-label="结果摘要">
            <span>参与房源 {{ result.columns.length }} 套</span>
            <span>比较项目 {{ result.rows.length }} 项</span>
            <span>已确认 {{ resultStatusCounts.confirmed }} 格</span>
            <span>待确认 {{ resultStatusCounts.pending }} 格</span>
            <span>存在差异 {{ resultStatusCounts.difference }} 格</span>
            <span>暂无信息 {{ resultStatusCounts.no_info }} 格</span>
            <span>不适用 {{ resultStatusCounts.not_applicable }} 格</span>
            <span v-if="result.open_issue_count !== undefined">
              未处理问题 {{ result.open_issue_count }} 个（仅参考）
            </span>
            <p class="result-count-note">
              统计按结果矩阵单元格计算：待确认不计入已确认，暂无信息不代表不存在或不符合；
              本页不提供综合评分或最优房源推荐。
            </p>
          </section>

          <!-- 桌面矩阵 -->
          <section class="rm-panel comparison-table-wrap" aria-label="比较矩阵">
            <table class="comparison-table">
              <thead>
                <tr>
                  <th scope="col">比较项目</th>
                  <th v-for="column in displayColumns" :key="column.property_id" scope="col">
                    {{ column.property_name }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, rowIndex) in displayRows" :key="`${row.dimension.sort_order}-${row.condition_label ?? ''}-${rowIndex}`">
                  <th scope="row" class="dimension-cell">
                    <span class="dimension-name">{{ row.dimension.name }}</span>
                    <span v-if="row.condition_label" class="dimension-condition">
                      条件：{{ row.condition_label }}
                    </span>
                    <span class="dimension-meta">
                      {{ COMPARISON_DIMENSION_SOURCE_TEXT[row.dimension.source] }}
                      <template v-if="row.dimension.note"> · {{ row.dimension.note }}</template>
                    </span>
                  </th>
                  <td
                    v-for="entry in row.cells"
                    :key="`${row.dimension.sort_order}-${entry.column.property_id}`"
                    class="value-cell"
                  >
                    <template v-if="entry.cell !== undefined">
                      <div class="cell-value" :class="{ 'cell-muted': cellIsMuted(entry.cell) }">
                        {{ cellValue(entry.cell) }}
                      </div>
                      <div class="cell-badges">
                        <StatusBadge
                          :text="infoStatusLabel(entry.cell.info_status)"
                          :tone="comparisonInfoTone(entry.cell.info_status)"
                        />
                        <StatusBadge
                          v-if="entry.cell.match_status"
                          :text="COMPARISON_MATCH_STATUS_TEXT[entry.cell.match_status]"
                          :tone="comparisonMatchTone(entry.cell.match_status)"
                        />
                      </div>
                      <p v-if="entry.cell.source_status !== 'available'" class="cell-note">
                        来源不可查证
                      </p>
                      <div class="cell-foot">
                        <span v-if="entry.cell.evidence_count > 0" class="cell-evidence">
                          证据 {{ entry.cell.evidence_count }} 条
                        </span>
                        <el-button
                          v-if="entry.cell.source_item_id"
                          size="small"
                          text
                          type="primary"
                          :loading="sourceLoadingId === entry.cell.source_item_id"
                          @click="openSource(entry.cell)"
                        >
                          查看来源
                        </el-button>
                      </div>
                    </template>
                    <span v-else class="cell-empty">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </section>

          <!-- 手机横向卡片 -->
          <section class="comparison-cards" aria-label="比较卡片">
            <article
              v-for="card in displayCards"
              :key="`card-${card.column.property_id}`"
              class="comparison-card"
            >
              <h2 class="card-title">{{ card.column.property_name }}</h2>
              <div
                v-for="(row, rowIndex) in card.rows"
                :key="`${card.column.property_id}-${row.dimension.sort_order}-${row.condition_label ?? ''}-${rowIndex}`"
                class="card-row"
              >
                <p class="card-dimension">
                  {{ row.dimension.name }}
                  <span v-if="row.condition_label" class="dimension-condition">
                    条件：{{ row.condition_label }}
                  </span>
                  <span class="dimension-meta">{{ COMPARISON_DIMENSION_SOURCE_TEXT[row.dimension.source] }}</span>
                </p>
                <template v-if="row.cell !== undefined">
                  <p class="card-value" :class="{ 'cell-muted': cellIsMuted(row.cell) }">{{ cellValue(row.cell) }}</p>
                  <div class="cell-badges">
                    <StatusBadge
                      :text="infoStatusLabel(row.cell.info_status)"
                      :tone="comparisonInfoTone(row.cell.info_status)"
                    />
                    <StatusBadge
                      v-if="row.cell.match_status"
                      :text="COMPARISON_MATCH_STATUS_TEXT[row.cell.match_status]"
                      :tone="comparisonMatchTone(row.cell.match_status)"
                    />
                  </div>
                  <p v-if="row.cell.source_status !== 'available'" class="cell-note">来源不可查证</p>
                  <div class="cell-foot">
                    <span v-if="row.cell.evidence_count > 0" class="cell-evidence">
                      证据 {{ row.cell.evidence_count }} 条
                    </span>
                    <el-button
                      v-if="row.cell.source_item_id"
                      size="small"
                      text
                      type="primary"
                      :loading="sourceLoadingId === row.cell.source_item_id"
                      @click="openSource(row.cell)"
                    >
                      查看来源
                    </el-button>
                  </div>
                </template>
                <span v-else class="cell-empty">—</span>
              </div>
            </article>
          </section>
        </template>
      </template>

      <!-- F09 方案态 -->
      <template v-else>
        <section class="rm-panel plan-head" aria-label="比较方案信息">
          <div>
            <h1 class="plan-title">{{ comparison.name }}</h1>
            <p class="plan-meta">所属计划：{{ plan.name }} · 参与房源 {{ comparison.property_ids.length }} 套</p>
          </div>
          <div class="plan-actions">
            <el-button size="small" @click="openAddProperty">加入房源</el-button>
            <el-button size="small" @click="openDimensionEditor">选择比较项目</el-button>
            <el-button
              size="small"
              type="primary"
              class="rm-brand-btn"
              :loading="generating"
              :disabled="comparison.property_ids.length < 2"
              @click="generateSnapshot"
            >
              生成快照
            </el-button>
          </div>
        </section>

        <p v-if="generateError !== null" class="field-error">{{ generateError }}</p>
        <p v-if="propertyActionError !== null" class="field-error">{{ propertyActionError }}</p>

        <section class="rm-panel" aria-label="比较项目">
          <header class="section-head">
            <h2 class="section-title">比较项目（{{ sortedDimensions().length }}）</h2>
            <span class="section-hint">修改后只影响之后生成的快照</span>
          </header>
          <EmptyState
            v-if="sortedDimensions().length === 0"
            title="还没有选择比较项目"
            description="点“选择比较项目”，从常用项目或档案信息里挑你想比较的内容。"
            compact
          />
          <ul v-else class="dimension-list">
            <li v-for="dimension in sortedDimensions()" :key="`${dimension.sort_order}-${dimension.name}`" class="dimension-item">
              <span class="dimension-order">{{ dimension.sort_order }}</span>
              <span class="dimension-name">{{ dimension.name }}</span>
              <StatusBadge :text="COMPARISON_DIMENSION_SOURCE_TEXT[dimension.source]" />
              <span v-if="dimension.note" class="dimension-note">{{ dimension.note }}</span>
            </li>
          </ul>
        </section>

        <section class="rm-panel" aria-label="参与房源">
          <header class="section-head">
            <h2 class="section-title">参与房源（{{ comparison.property_ids.length }}）</h2>
          </header>
          <EmptyState
            v-if="comparison.property_ids.length === 0"
            title="暂无参与房源"
            description="点击“加入房源”选择当前计划内的房源；至少两套才能生成快照。"
            compact
          />
          <ul v-else class="property-list">
            <li v-for="id in comparison.property_ids" :key="id" class="property-item">
              <router-link class="property-link" :to="`/plans/${planId}/properties/${id}`">
                {{ propertyName(id) }}
              </router-link>
              <StatusBadge
                v-if="propertyById(id) !== undefined"
                :text="PROPERTY_STATUS_TEXT[propertyById(id)?.status ?? 'considering']"
              />
              <span v-if="propertyById(id)?.status === 'abandoned' || propertyById(id)?.status === 'signed'" class="property-note">
                默认不进入新的比较
              </span>
              <el-button
                size="small"
                text
                type="danger"
                :loading="removingPropertyId === id"
                :disabled="removingPropertyId !== null"
                @click="removeProperty(id)"
              >
                移除
              </el-button>
            </li>
          </ul>
        </section>

        <section class="rm-panel" aria-label="历史结果">
          <header class="section-head">
            <h2 class="section-title">结果快照（{{ results.length }}）</h2>
            <span class="section-hint">快照不可变；过期只标记，不改内容</span>
          </header>
          <EmptyState
            v-if="results.length === 0"
            title="暂无比较结果"
            description="点击“生成快照”按当前比较项目与房源生成第一份结果。"
            compact
          />
          <ul v-else class="result-list">
            <li v-for="item in results" :key="item.id" class="result-item">
              <span class="result-time">{{ formatDateTime(item.created_at) }}</span>
              <StatusBadge
                :text="item.stale ? '可能过期' : '快照有效'"
                :tone="item.stale ? 'warning' : 'success'"
              />
              <el-button size="small" type="primary" class="rm-brand-btn" @click="openResult(item.id)">
                查看结果
              </el-button>
            </li>
          </ul>
        </section>
      </template>
    </template>

    <!-- F08 选择比较项目：整体替换（含排序） -->
    <el-dialog
      v-model="dimensionDialogOpen"
      title="选择比较项目"
      :width="'min(94vw, 680px)'"
      :top="'6vh'"
    >
      <div class="dimension-editor">
        <p class="dialog-desc">
          选择你想比较的内容即可，系统会自动去档案里找同名信息，不需要填写技术字段。已生成的快照不会被改写。
        </p>

        <div class="preset-block">
          <p class="preset-label">常用比较项目：</p>
          <div class="preset-row">
            <button
              v-for="name in COMMON_DIMENSION_NAMES"
              :key="name"
              type="button"
              class="preset-chip"
              :disabled="dimensionDrafts.some((dimension) => dimension.name === name)"
              @click="addDimensionByName(name)"
            >
              {{ name }}
            </button>
          </div>
        </div>

        <p v-if="dimensionItemsLoading" class="hint">正在读取档案里的信息名称…</p>
        <p v-else-if="dimensionItemsWarn !== null" class="hint hint-warning">
          {{ dimensionItemsWarn }}
        </p>

        <EmptyState
          v-if="dimensionDrafts.length === 0"
          title="还没有选择比较项目"
          description="从上面的常用项目点一个，或在下面输入你想比较的内容。"
          compact
        />
        <ul v-else class="dimension-edit-list">
          <li
            v-for="(dimension, index) in dimensionDrafts"
            :key="`${index}-${dimension.sort_order}`"
            class="dimension-edit-item"
          >
            <div class="dimension-edit-row">
              <span class="dimension-order">{{ index + 1 }}</span>
              <span class="dimension-name">{{ dimension.name }}</span>
              <StatusBadge
                :text="dimensionHasArchiveInfo(dimension.name) ? '档案里已有' : '档案里暂无'"
                :tone="dimensionHasArchiveInfo(dimension.name) ? 'success' : 'warning'"
              />
              <el-button
                size="small"
                text
                :disabled="index === 0"
                @click="moveDimensionRow(index, -1)"
              >
                上移
              </el-button>
              <el-button
                size="small"
                text
                :disabled="index === dimensionDrafts.length - 1"
                @click="moveDimensionRow(index, 1)"
              >
                下移
              </el-button>
              <el-button size="small" text type="danger" @click="removeDimensionRow(index)">
                删除
              </el-button>
            </div>
            <p v-if="!dimensionHasArchiveInfo(dimension.name) && !dimensionItemsLoading" class="dimension-missing">
              档案里暂时没有叫「{{ dimension.name }}」的信息；生成快照后这一项会显示“暂无信息”。
            </p>
          </li>
        </ul>

        <div class="dimension-add">
          <el-select
            v-model="dimensionAddName"
            class="dimension-add-select"
            filterable
            allow-create
            clearable
            placeholder="输入或选择想比较的内容，例如 租金、通勤时间"
          >
            <el-option
              v-for="name in dimensionChoices"
              :key="name"
              :value="name"
              :label="name"
            />
          </el-select>
          <el-button size="small" @click="addDimensionByName(dimensionAddName)">
            添加比较项目
          </el-button>
        </div>
        <p v-if="dimensionError !== null" class="field-error">{{ dimensionError }}</p>
      </div>
      <template #footer>
        <el-button :disabled="dimensionSaving" @click="dimensionDialogOpen = false">取消</el-button>
        <el-button
          type="primary"
          class="rm-brand-btn"
          :loading="dimensionSaving"
          :disabled="dimensionItemsLoading"
          @click="saveDimensions"
        >
          保存比较项目
        </el-button>
      </template>
    </el-dialog>

    <!-- F08 加入房源 -->
    <el-dialog
      v-model="addPropertyDialogOpen"
      title="加入参与房源"
      :width="'min(92vw, 520px)'"
      :top="'8vh'"
    >
      <div class="add-property">
        <p class="dialog-desc">只列出当前计划内、尚未加入本方案的房源。</p>
        <p v-if="addPropertyLoading" class="state-loading">正在加载计划房源…</p>
        <el-alert
          v-else-if="addPropertyError !== null"
          type="error"
          :title="addPropertyError"
          show-icon
          :closable="false"
        />
        <EmptyState
          v-else-if="addableProperties().length === 0"
          title="没有可加入的房源"
          description="当前计划的房源都已在本方案中，或计划内暂无房源。"
          compact
        />
        <el-select
          v-else
          v-model="addPropertyId"
          class="full-select"
          filterable
          placeholder="选择要加入的房源"
        >
          <el-option
            v-for="property in addableProperties()"
            :key="property.id"
            :label="property.name"
            :value="property.id"
          >
            <span>{{ property.name }}</span>
            <span class="option-desc">{{ PROPERTY_STATUS_TEXT[property.status] }}</span>
          </el-option>
        </el-select>
      </div>
      <template #footer>
        <el-button :disabled="addPropertySaving" @click="addPropertyDialogOpen = false">
          取消
        </el-button>
        <el-button
          type="primary"
          class="rm-brand-btn"
          :loading="addPropertySaving"
          :disabled="addPropertyId === ''"
          @click="addProperty"
        >
          加入
        </el-button>
      </template>
    </el-dialog>

    <ItemSourceDrawer
      :item="sourceItem"
      :pid="sourcePid"
      :detail="sourceItem ?? undefined"
      @close="sourceItem = null"
    />
  </AppShell>
</template>

<style scoped>
.state-loading {
  padding: 24px 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
}

.result-head,
.plan-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.result-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.result-title,
.plan-title {
  margin: 0;
  font-size: 18px;
  color: var(--rm-text-strong);
}

.result-meta,
.plan-meta {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
}

.result-head-actions {
  display: flex;
  gap: 8px;
}

.stale-alert {
  margin-top: 12px;
}

.stale-reasons {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.result-summary {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  margin-top: 12px;
  font-size: 13px;
  color: var(--rm-text);
}

.result-count-note {
  width: 100%;
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.comparison-table-wrap {
  margin-top: 12px;
  overflow-x: auto;
}

.comparison-table {
  width: 100%;
  border-collapse: collapse;
  min-width: 720px;
}

.comparison-table th,
.comparison-table td {
  border: 1px solid var(--rm-border);
  padding: 10px;
  vertical-align: top;
  text-align: left;
}

.comparison-table thead th {
  background: var(--rm-surface-subtle);
  font-size: 13px;
  color: var(--rm-text);
}

.dimension-cell {
  width: 180px;
  background: var(--rm-surface-subtle);
}

.dimension-name {
  display: block;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.dimension-meta {
  display: block;
  margin-top: 4px;
  font-size: 12px;
  color: var(--rm-text-muted);
}

.dimension-condition {
  display: block;
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--rm-primary-strong);
}

.cell-value {
  font-size: 13px;
  color: var(--rm-text-strong);
  line-height: 1.5;
  word-break: break-word;
}

.cell-muted {
  color: var(--rm-text-muted);
}

.cell-badges {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 6px;
}

.cell-note {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-warning);
}

.cell-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
}

.cell-evidence {
  font-size: 12px;
  color: var(--rm-text-muted);
}

.cell-empty {
  color: #cbd5e1;
}

.comparison-cards {
  display: none;
}

.deferred-note {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.plan-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.dialog-desc {
  margin: 0 0 10px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.dimension-editor,
.add-property {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.dimension-edit-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.dimension-edit-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
}

.dimension-edit-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.dimension-edit-row.secondary {
  padding-left: 24px;
}

.dimension-name-input {
  flex: 1;
  min-width: 140px;
}

.dimension-source {
  width: 110px;
}

.dimension-code-input,
.dimension-note-input {
  flex: 1;
  min-width: 140px;
}

.dimension-add {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.dimension-add-select {
  flex: 1;
  min-width: 220px;
}

.dimension-edit-row .dimension-name {
  flex: 1;
  min-width: 120px;
  font-size: 13.5px;
}

.dimension-missing {
  margin: 0;
  padding-left: 24px;
  font-size: 11.5px;
  color: var(--rm-warning);
  line-height: 1.5;
}

.preset-block {
  padding: 10px;
  border: 1px dashed var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
}

.preset-label {
  margin: 0 0 7px;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.preset-row {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}

.preset-chip {
  border: 1px solid var(--rm-border);
  border-radius: 999px;
  background: var(--rm-surface);
  color: var(--rm-text);
  padding: 4px 10px;
  font-size: 12px;
  line-height: 1.4;
  cursor: pointer;
}

.preset-chip:hover:not(:disabled) {
  border-color: var(--rm-primary-border);
  color: var(--rm-primary-strong);
}

.preset-chip:disabled {
  opacity: 0.55;
  cursor: default;
}

.hint-warning {
  color: var(--rm-warning);
}

.hint {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.full-select {
  width: 100%;
}

.option-desc {
  margin-left: 8px;
  font-size: 11px;
  color: var(--rm-text-muted);
}

.section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.section-title {
  margin: 0;
  font-size: 14px;
  color: var(--rm-text-strong);
}

.section-hint {
  font-size: 12px;
  color: var(--rm-text-muted);
}

.dimension-list,
.property-list,
.result-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.dimension-item,
.property-item,
.result-item {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.dimension-order {
  display: inline-block;
  min-width: 18px;
  height: 18px;
  border-radius: 9px;
  background: var(--rm-surface-subtle);
  color: var(--rm-text-secondary);
  font-size: 11px;
  line-height: 18px;
  text-align: center;
}

.dimension-code,
.dimension-note,
.property-note {
  font-size: 12px;
  color: var(--rm-text-muted);
}

.property-link {
  font-size: 13px;
  color: var(--rm-primary-strong);
  text-decoration: none;
}

.property-link:hover {
  text-decoration: underline;
}

.result-time {
  font-size: 13px;
  color: var(--rm-text);
}

@media (max-width: 768px) {
  .comparison-table-wrap {
    display: none;
  }

  .comparison-cards {
    display: flex;
    flex-direction: column;
    gap: 10px;
    overflow-x: visible;
    padding-bottom: 0;
    margin-top: 12px;
  }

  .comparison-card {
    flex: none;
    width: 100%;
    background: #ffffff;
    border: 1px solid var(--rm-border);
    border-radius: var(--rm-radius);
    padding: 12px;
    box-shadow: var(--rm-shadow-card);
  }

  .card-title {
    margin: 0 0 10px;
    font-size: 14px;
    color: var(--rm-text-strong);
  }

  .card-row {
    padding: 8px 0;
    border-top: 1px solid var(--rm-surface-subtle);
  }

  .card-dimension {
    margin: 0 0 4px;
    font-size: 12px;
    color: var(--rm-text-secondary);
  }

  .card-value {
    margin: 0;
    font-size: 13px;
    color: var(--rm-text-strong);
    word-break: break-word;
  }
}
</style>
