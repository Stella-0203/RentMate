<script setup lang="ts">
/**
 * F20 看房列表 + F21 单次看房记录
 *
 * F20：GET /properties/{pid}/viewings，多次记录独立保存，历史不被覆盖；列表在需要时展示。
 * F21：POST /properties/{pid}/viewings 开始看房；GET/PATCH /viewings/{vid}；
 *      checklist 整份替换（B13）；POST observations 追加观察；
 *      整理与当前轮 Claims 三种处置（写入档案/转为问题/仅保留）由子组件负责。
 *      历史轮次处置不在本页（B12）。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError } from "../../utils/errors"
import { requirementSummary } from "../../utils/requirements"
import { confirmAction } from "../../utils/confirm"
import { CHECKLIST_ITEM_SOURCE_TYPE_TEXT } from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import ObservationMaterialLinkDialog from "./ObservationMaterialLinkDialog.vue"
import ViewingClaimsPanel from "./ViewingClaimsPanel.vue"
import ViewingMaterialsPanel from "./ViewingMaterialsPanel.vue"
import type {
  ChecklistItem,
  Material,
  MaterialImpact,
  Requirement,
  Viewing,
  ViewingObservation,
} from "../../types/api"

const props = defineProps<{ pid: string; planId?: string }>()

const route = useRoute()
const router = useRouter()

interface ChecklistDraftItem {
  id: string
  text: string
  source_type: ChecklistItem["source_type"]
  source_ref: string | null
  checked: boolean
  note: string
  order: number
}

const viewings = ref<Viewing[]>([])
const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)

const selectedId = ref<string | null>(null)
const selectedViewing = ref<Viewing | null>(null)

const remarkDraft = ref("")
const checklistDrafts = ref<ChecklistDraftItem[]>([])
const baseline = ref("")
const saving = ref(false)
const saveError = ref<string | null>(null)

const observationText = ref("")
const observationError = ref<string | null>(null)
const observationSubmitting = ref(false)

/** 计划需求：仅用于把清单里的"需求"行展开成自然语言，不改变清单本身 */
const planRequirements = ref<Requirement[]>([])
const planRequirementsLoading = ref(false)
const planRequirementsError = ref<string | null>(null)
let planRequirementsSeq = 0

/** F03 观察级材料关联：观察 id → 当前关联材料（只读取 material_link，不做推断） */
const observationMaterials = ref<Record<string, { id: string; name: string }[]>>({})
const observationMaterialsLoading = ref(false)
const observationMaterialsError = ref<string | null>(null)
const observationLinkTarget = ref<ViewingObservation | null>(null)
const materialsRefreshToken = ref(0)

let observationMaterialsSeq = 0

const creating = ref(false)
const createError = ref<string | null>(null)
/** 新建看房时间：默认当前本地时间，可改成实际看房时间；仍提交同一个 viewed_at 字段 */
const viewedAtInput = ref(toLocalInputValue(new Date()))

let requestSeq = 0

function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

/** 本地时区 ISO（带偏移），避免 new Date().toISOString() 在界面显示为 UTC */
function toLocalInputValue(date: Date): string {
  const pad = (value: number): string => String(value).padStart(2, "0")
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function localIsoString(date: Date): string {
  const pad = (value: number): string => String(value).padStart(2, "0")
  const offsetMinutes = -date.getTimezoneOffset()
  const sign = offsetMinutes >= 0 ? "+" : "-"
  const absolute = Math.abs(offsetMinutes)
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}` +
    `${sign}${pad(Math.floor(absolute / 60))}:${pad(absolute % 60)}`
  )
}

/** 当前轮判定：与 Mock currentViewingForProperty 同一口径（时间相同以数组中更晚创建者为准） */
function latestViewingId(list: Viewing[]): string | null {
  let latest: Viewing | null = null
  let latestTime = Number.NEGATIVE_INFINITY
  for (const viewing of list) {
    const time = Date.parse(viewing.viewed_at)
    if (latest === null || (Number.isFinite(time) && time >= latestTime)) {
      latest = viewing
      latestTime = Number.isFinite(time) ? time : latestTime
    }
  }
  return latest?.id ?? null
}

/**
 * 看房轮次排序：按 viewed_at 倒序；时间相同或无法解析时，以接口返回顺序中
 * 更晚创建的一条为更新。
 */
function sortViewings(list: Viewing[]): Viewing[] {
  return list
    .map((viewing, index) => ({ viewing, index }))
    .sort((left, right) => {
      const leftTime = Date.parse(left.viewing.viewed_at)
      const rightTime = Date.parse(right.viewing.viewed_at)
      if (Number.isFinite(leftTime) && Number.isFinite(rightTime) && leftTime !== rightTime) {
        return rightTime - leftTime
      }
      return right.index - left.index
    })
    .map((entry) => entry.viewing)
}

function checklistTotal(viewing: Viewing): number {
  return viewing.checklist.length
}

function checklistDone(viewing: Viewing): number {
  return viewing.checklist.filter((item) => item.checked).length
}

function toDraftItem(item: ChecklistItem): ChecklistDraftItem {
  return {
    id: item.id,
    text: item.text,
    source_type: item.source_type,
    source_ref: item.source_ref ?? null,
    checked: item.checked,
    note: item.note ?? "",
    order: item.order,
  }
}

function sortedDrafts(viewing: Viewing): ChecklistDraftItem[] {
  return viewing.checklist
    .map(toDraftItem)
    .sort((left, right) => left.order - right.order)
}

function draftSnapshot(): string {
  return JSON.stringify({
    remark: remarkDraft.value,
    checklist: checklistDrafts.value,
  })
}

function resetDrafts(viewing: Viewing | null): void {
  if (viewing === null) {
    remarkDraft.value = ""
    checklistDrafts.value = []
    baseline.value = ""
    return
  }
  remarkDraft.value = viewing.remark ?? ""
  checklistDrafts.value = sortedDrafts(viewing)
  baseline.value = draftSnapshot()
}

function isDirty(): boolean {
  if (selectedViewing.value === null) {
    return false
  }
  return draftSnapshot() !== baseline.value
}

const checklistDoneCount = computed(
  () => checklistDrafts.value.filter((item) => item.checked).length,
)

/** 当前看房的观察列表；仅用于前端展示，不改变观察数据本身 */
const observations = computed(() => selectedViewing.value?.observations ?? [])

/** 当前轮 = 最新一次看房；其余轮次为历史轮，只读 */
const currentViewingId = computed(() => latestViewingId(viewings.value))
const selectedIsHistorical = computed(
  () =>
    selectedViewing.value !== null &&
    currentViewingId.value !== null &&
    selectedViewing.value.id !== currentViewingId.value,
)

function queryViewingId(): string | null {
  const raw = route.query.viewing
  return typeof raw === "string" && raw !== "" ? raw : null
}

function syncViewingQuery(id: string | null): void {
  const current = typeof route.query.viewing === "string" ? route.query.viewing : null
  if (current === id) {
    return
  }
  const query = { ...route.query }
  if (id === null || id === "") {
    delete query.viewing
  } else {
    query.viewing = id
  }
  void router.replace({ query })
}

function findViewing(id: string): Viewing | null {
  return viewings.value.find((viewing) => viewing.id === id) ?? null
}

function applyViewing(viewing: Viewing, preserveDrafts = false): void {
  selectedViewing.value = viewing
  const index = viewings.value.findIndex((candidate) => candidate.id === viewing.id)
  if (index >= 0) {
    viewings.value[index] = viewing
  }
  if (!preserveDrafts) {
    resetDrafts(viewing)
  }
}

function activateViewing(id: string, viewing?: Viewing): void {
  const target = viewing ?? findViewing(id)
  if (target === null) {
    return
  }
  selectedId.value = target.id
  applyViewing(target)
  syncViewingQuery(target.id)
  observationText.value = ""
  observationError.value = null
}

async function requestSelect(id: string): Promise<void> {
  if (id === selectedId.value) {
    return
  }
  if (isDirty()) {
    const discard = await confirmAction({
      title: "放弃未保存修改",
      message: "当前看房记录有未保存的清单或备注修改，切换后将丢失。",
      confirmText: "放弃修改",
      cancelText: "继续编辑",
    })
    if (!discard) {
      syncViewingQuery(selectedId.value)
      return
    }
  }
  activateViewing(id)
}

async function loadViewings(silent = false): Promise<void> {
  if (props.pid === "") {
    error.value = "缺少房源标识，无法加载看房记录"
    viewings.value = []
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
    const response = await apiRequest<{ items: Viewing[] }>({
      path: `/properties/${props.pid}/viewings`,
    })
    if (seq !== requestSeq) {
      return
    }
    if (response.body === null) {
      error.value = "看房记录响应为空，请重试"
      return
    }
    viewings.value = sortViewings(response.body.items.map((viewing) => ({ ...viewing })))

    const currentId = selectedId.value
    if (currentId !== null) {
      const current = viewings.value.find((viewing) => viewing.id === currentId)
      if (current !== undefined) {
        applyViewing(current, isDirty())
        return
      }
    }

    const requested = queryViewingId()
    const targetId =
      requested !== null && viewings.value.some((viewing) => viewing.id === requested)
        ? requested
        : viewings.value[0]?.id ?? null
    if (targetId === null) {
      selectedId.value = null
      selectedViewing.value = null
      resetDrafts(null)
      syncViewingQuery(null)
      return
    }
    activateViewing(targetId)
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    if (silent) {
      ElMessage.error(describeApiError(err))
    } else {
      viewings.value = []
      selectedId.value = null
      selectedViewing.value = null
      resetDrafts(null)
      error.value = describeApiError(err)
    }
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

async function startViewing(): Promise<void> {
  if (creating.value) {
    return
  }
  if (isDirty()) {
    const discard = await confirmAction({
      title: "放弃未保存修改",
      message: "当前看房记录有未保存的清单或备注修改，开始新看房后将丢失。",
      confirmText: "放弃并开始",
      cancelText: "继续编辑",
    })
    if (!discard) {
      return
    }
  }
  const viewedAt = new Date(viewedAtInput.value)
  if (!Number.isFinite(viewedAt.getTime())) {
    createError.value = "请选择有效的看房时间"
    return
  }
  creating.value = true
  createError.value = null
  try {
    const response = await apiRequest<Viewing>({
      method: "POST",
      path: `/properties/${props.pid}/viewings`,
      body: {
        viewed_at: localIsoString(viewedAt),
        remark: null,
      },
    })
    if (response.body === null) {
      createError.value = "创建看房记录响应为空，请重试"
      return
    }
    viewings.value = sortViewings([response.body, ...viewings.value])
    activateViewing(response.body.id, response.body)
    ElMessage.success("已开始看房，基础清单已生成")
  } catch (err) {
    createError.value = describeApiError(err)
  } finally {
    creating.value = false
  }
}

function removeChecklistItem(itemId: string): void {
  checklistDrafts.value = checklistDrafts.value.filter((item) => item.id !== itemId)
}

async function saveRecord(): Promise<void> {
  const viewing = selectedViewing.value
  if (viewing === null || saving.value) {
    return
  }
  if (selectedIsHistorical.value) {
    saveError.value = "历史轮次只读，不能修改清单或备注。"
    return
  }
  saving.value = true
  saveError.value = null
  try {
    // B13：整份替换；省略项会被删除，空数组表示清空；不传 checklist 才表示不修改。
    const response = await apiRequest<Viewing>({
      method: "PATCH",
      path: `/viewings/${viewing.id}`,
      body: {
        remark: remarkDraft.value.trim() === "" ? null : remarkDraft.value,
        checklist: checklistDrafts.value.map((item) => ({
          id: item.id,
          text: item.text,
          source_type: item.source_type,
          source_ref: item.source_ref,
          checked: item.checked,
          note: item.note.trim() === "" ? null : item.note,
          order: item.order,
        })),
      },
    })
    if (response.body === null) {
      saveError.value = "保存响应为空，请重试"
      return
    }
    applyViewing(response.body)
    ElMessage.success("看房清单与备注已保存")
  } catch (err) {
    saveError.value = describeApiError(err)
  } finally {
    saving.value = false
  }
}

async function addObservation(): Promise<void> {
  const viewing = selectedViewing.value
  if (viewing === null || observationSubmitting.value) {
    return
  }
  if (selectedIsHistorical.value) {
    observationError.value = "历史轮次只读，不能追加观察；请开始新的看房记录。"
    return
  }
  const content = observationText.value.trim()
  if (content === "") {
    observationError.value = "请输入观察内容"
    return
  }
  if (content.length > 2000) {
    observationError.value = "观察内容不能超过 2000 个字符"
    return
  }
  observationSubmitting.value = true
  observationError.value = null
  try {
    await apiRequest<null>({
      method: "POST",
      path: `/viewings/${viewing.id}/observations`,
      body: { content },
    })
    observationText.value = ""
    ElMessage.success("观察已追加；可点击“整理观察”生成候选条目")
    await loadViewings(true)
  } catch (err) {
    observationError.value = describeApiError(err)
  } finally {
    observationSubmitting.value = false
  }
}

/** 读取当前观察已关联的材料；单条影响读取失败不阻断整体展示 */
async function loadObservationMaterials(viewing: Viewing): Promise<void> {
  const observations = viewing.observations ?? []
  observationMaterialsSeq += 1
  const seq = observationMaterialsSeq
  observationMaterials.value = {}
  observationMaterialsError.value = null
  if (observations.length === 0 || props.pid === "") {
    observationMaterialsLoading.value = false
    return
  }
  observationMaterialsLoading.value = true
  try {
    const materials = await fetchAllPages<Material>(
      `/properties/${props.pid}/materials`,
      () => seq === observationMaterialsSeq,
    )
    if (materials === null || seq !== observationMaterialsSeq) {
      return
    }
    const observationIds = new Set(observations.map((observation) => observation.id))
    const next: Record<string, { id: string; name: string }[]> = {}
    await Promise.all(
      materials
        .filter((material) => !material.is_deleted)
        .map(async (material) => {
          try {
            const response = await apiRequest<MaterialImpact>({
              path: `/materials/${material.id}/impact`,
            })
            if (seq !== observationMaterialsSeq) {
              return
            }
            for (const link of response.body?.links ?? []) {
              if (
                link.target_type === "viewing_observation" &&
                observationIds.has(link.target_id)
              ) {
                const list = next[link.target_id] ?? []
                list.push({ id: material.id, name: material.original_filename })
                next[link.target_id] = list
              }
            }
          } catch {
            // 单个材料的引用读取失败：不伪造“未关联”，仅保持该材料不出现在摘要中
          }
        }),
    )
    if (seq === observationMaterialsSeq) {
      observationMaterials.value = next
    }
  } catch (err) {
    if (seq === observationMaterialsSeq) {
      observationMaterialsError.value = describeApiError(err)
    }
  } finally {
    if (seq === observationMaterialsSeq) {
      observationMaterialsLoading.value = false
    }
  }
}

function observationMaterialNames(observationId: string): string {
  const list = observationMaterials.value[observationId] ?? []
  return list.map((material) => material.name).join("、")
}

function openObservationLink(observation: ViewingObservation): void {
  if (selectedIsHistorical.value) {
    return
  }
  observationLinkTarget.value = observation
}

function closeObservationLink(): void {
  observationLinkTarget.value = null
}

function onObservationMaterialLinked(): void {
  materialsRefreshToken.value += 1
  if (selectedViewing.value !== null) {
    void loadObservationMaterials(selectedViewing.value)
  }
}

async function loadPlanRequirements(): Promise<void> {
  const planId = props.planId ?? ""
  if (planId === "") {
    planRequirements.value = []
    return
  }
  planRequirementsSeq += 1
  const seq = planRequirementsSeq
  planRequirementsLoading.value = true
  planRequirementsError.value = null
  try {
    const list = await fetchAllPages<Requirement>(
      `/plans/${planId}/requirements`,
      () => seq === planRequirementsSeq,
    )
    if (list === null || seq !== planRequirementsSeq) {
      return
    }
    planRequirements.value = list
  } catch (error) {
    if (seq === planRequirementsSeq) {
      planRequirements.value = []
      planRequirementsError.value = describeApiError(error)
    }
  } finally {
    if (seq === planRequirementsSeq) {
      planRequirementsLoading.value = false
    }
  }
}

const planRequirementMap = computed(
  () => new Map(planRequirements.value.map((requirement) => [requirement.id, requirement])),
)

function checklistRequirementText(item: ChecklistDraftItem): string {
  if (item.source_type !== "requirement" || item.source_ref === null) {
    return ""
  }
  const requirement = planRequirementMap.value.get(item.source_ref)
  return requirement === undefined ? "" : requirementSummary(requirement)
}

watch(
  () => props.planId,
  () => {
    void loadPlanRequirements()
  },
  { immediate: true },
)

watch(
  () => props.pid,
  () => {
    requestSeq += 1
    viewings.value = []
    selectedId.value = null
    selectedViewing.value = null
    resetDrafts(null)
    loading.value = false
    refreshing.value = false
    error.value = null
    createError.value = null
    saveError.value = null
    observationText.value = ""
    observationError.value = null
    observationMaterials.value = {}
    observationMaterialsError.value = null
    observationLinkTarget.value = null
    viewedAtInput.value = toLocalInputValue(new Date())
    void loadViewings()
  },
  { immediate: true },
)

watch(
  () => [
    selectedViewing.value?.id ?? "",
    (selectedViewing.value?.observations ?? []).length,
  ] as const,
  () => {
    observationMaterialsSeq += 1
    observationMaterials.value = {}
    observationMaterialsError.value = null
    if (selectedViewing.value !== null) {
      void loadObservationMaterials(selectedViewing.value)
    }
  },
)

watch(
  () => route.query.viewing,
  (raw) => {
    if (typeof raw !== "string" || raw === "" || raw === selectedId.value) {
      return
    }
    if (!viewings.value.some((viewing) => viewing.id === raw)) {
      return
    }
    void requestSelect(raw)
  },
)

onBeforeRouteUpdate(async (to, from) => {
  if (from.query.tab !== "viewings" || to.query.tab === "viewings") {
    return true
  }
  if (!isDirty()) {
    return true
  }
  return await confirmAction({
    title: "离开看房页",
    message: "当前看房记录有未保存的清单或备注修改，离开后将丢失。",
    confirmText: "放弃并离开",
    cancelText: "继续编辑",
  })
})

onBeforeRouteLeave(async () => {
  if (!isDirty()) {
    return true
  }
  return await confirmAction({
    title: "离开看房页",
    message: "当前看房记录有未保存的清单或备注修改，离开后将丢失。",
    confirmText: "放弃并离开",
    cancelText: "继续编辑",
  })
})

onBeforeUnmount(() => {
  requestSeq += 1
})
</script>

<template>
  <div class="viewings-tab">
    <header class="viewings-toolbar">
      <h4 class="list-title">看房记录</h4>
      <div class="head-actions">
        <el-button
          size="small"
          :loading="refreshing"
          :disabled="loading"
          @click="loadViewings(true)"
        >
          刷新
        </el-button>
        <el-button
          v-if="viewings.length > 0 || loading || error !== null"
          size="small"
          type="primary"
          class="rm-brand-btn"
          :loading="creating"
          :disabled="loading"
          @click="startViewing"
        >
          新建看房记录
        </el-button>
      </div>
    </header>

    <div class="new-viewing-bar">
      <label class="new-viewing-label" for="new-viewed-at">看房时间</label>
      <el-input
        id="new-viewed-at"
        v-model="viewedAtInput"
        type="datetime-local"
        size="small"
        class="new-viewed-at"
      />
      <span class="new-viewing-hint">默认当前时间，可改成实际看房时间</span>
    </div>

    <el-alert
      v-if="createError !== null"
      type="error"
      :title="createError"
      show-icon
      :closable="false"
    />

    <p v-if="loading" class="viewings-loading">正在加载看房记录…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="看房记录加载失败，请重试。"
      @retry="loadViewings()"
    />

    <template v-else>
      <EmptyState
        v-if="viewings.length === 0"
        title="还没有看房记录"
        description="记录一次现场看房，并生成基础清单。"
        compact
      >
        <el-button type="primary" class="rm-brand-btn" :loading="creating" @click="startViewing">
          新建看房记录
        </el-button>
      </EmptyState>

      <div v-else class="viewings-layout">
        <aside class="viewing-list" aria-label="看房记录列表">
          <button
            v-for="viewing in viewings"
            :key="viewing.id"
            type="button"
            class="viewing-item"
            :class="{ 'viewing-item-active': viewing.id === selectedId }"
            @click="requestSelect(viewing.id)"
          >
            <span class="item-top">
              <span class="item-date">{{ formatDateTime(viewing.viewed_at) }}</span>
              <StatusBadge
                v-if="viewing.id === currentViewingId"
                text="当前轮"
                tone="brand"
              />
            </span>
            <span class="item-remark">{{ viewing.remark?.trim() || "无备注" }}</span>
            <span class="item-counts">
              清单 {{ checklistDone(viewing) }}/{{ checklistTotal(viewing) }} · 观察
              {{ (viewing.observations ?? []).length }} 条
            </span>
          </button>
        </aside>

        <section v-if="selectedViewing !== null" class="viewing-detail" aria-label="单次看房记录">
          <header class="detail-head">
            <div class="detail-heading">
              <h4 class="detail-title">
                {{ selectedIsHistorical ? "历史看房（只读）" : "本次看房" }}
              </h4>
              <p class="detail-date">{{ formatDateTime(selectedViewing.viewed_at) }}</p>
            </div>
            <div class="detail-actions">
              <span v-if="isDirty()" class="dirty-hint">有未保存修改</span>
              <el-button
                size="small"
                type="primary"
                class="rm-brand-btn"
                :loading="saving"
                :disabled="!isDirty() || selectedIsHistorical"
                @click="saveRecord"
              >
                保存清单与备注
              </el-button>
            </div>
          </header>

          <el-alert
            v-if="selectedIsHistorical"
            type="info"
            title="历史轮次只读"
            show-icon
            :closable="false"
          >
            <p class="history-round-note">不能修改清单、追加观察或处置候选。</p>
          </el-alert>

          <el-alert
            v-if="saveError !== null"
            type="error"
            :title="saveError"
            show-icon
            :closable="false"
          />

          <section class="detail-section" aria-label="备注">
            <h5 class="section-title">备注</h5>
            <el-input
              v-model="remarkDraft"
              type="textarea"
              :rows="2"
              :disabled="selectedIsHistorical"
              placeholder="可选备注"
            />
          </section>

          <section class="detail-section" aria-label="看房清单">
            <header class="section-head">
              <h5 class="section-title">看房清单</h5>
              <span class="section-count">已检查 {{ checklistDoneCount }}/{{ checklistDrafts.length }}</span>
            </header>
            <p class="section-note">
              勾选表示这项已经核对；每项下面可以记录现场实际情况。清单不会自动改档案。
            </p>

            <EmptyState
              v-if="checklistDrafts.length === 0"
              title="清单为空"
              description="如需重新生成清单，请新建一次看房。"
              compact
            />

            <div v-else class="checklist">
              <div v-for="item in checklistDrafts" :key="item.id" class="checklist-row">
                <el-checkbox v-model="item.checked" :disabled="selectedIsHistorical" />
                <div class="checklist-main">
                  <div class="checklist-title-row">
                    <p class="checklist-text">{{ item.text }}</p>
                    <span class="check-status" :class="{ 'check-status-done': item.checked }">
                      {{ item.checked ? "已检查" : "待检查" }}
                    </span>
                  </div>
                  <p v-if="checklistRequirementText(item) !== ''" class="checklist-requirement">
                    你的要求：{{ checklistRequirementText(item) }}
                  </p>
                  <p v-else-if="planRequirementsLoading" class="checklist-requirement">
                    正在读取对应要求…
                  </p>
                  <div class="checklist-meta">
                    <StatusBadge :text="CHECKLIST_ITEM_SOURCE_TYPE_TEXT[item.source_type]" />
                  </div>
                  <el-input
                    v-model="item.note"
                    size="small"
                    :disabled="selectedIsHistorical"
                    placeholder="现场情况（选填），记录实际看到的数值或情况"
                  />
                </div>
                <el-button
                  v-if="!selectedIsHistorical"
                  size="small"
                  text
                  type="danger"
                  @click="removeChecklistItem(item.id)"
                >
                  移除
                </el-button>
              </div>
            </div>
          </section>

          <section class="detail-section" aria-label="观察记录">
            <header class="section-head">
              <h5 class="section-title">第 1 步 · 现场观察</h5>
              <span class="section-count">{{ observations.length }} 条</span>
            </header>
            <p class="section-note">
              先记录现场看到的情况；写完后点下方“整理观察”，AI 只会生成候选，不会直接改档案。
            </p>
            <p v-if="planRequirementsError !== null" class="field-error">
              对应需求读取失败：{{ planRequirementsError }}
            </p>

            <div class="observation-card">
              <p v-if="observationMaterialsLoading" class="section-note">
                正在读取材料关联…
              </p>
              <p v-else-if="observationMaterialsError !== null" class="field-error">
                材料关联读取失败：{{ observationMaterialsError }}
              </p>

              <p v-if="observations.length === 0" class="observation-empty">
                {{ selectedIsHistorical ? "暂无观察。" : "暂无观察，可在下方记录。" }}
              </p>

              <ol v-else class="observation-list">
                <li
                  v-for="observation in observations"
                  :key="observation.id"
                  class="observation-row"
                >
                  <p class="observation-content">{{ observation.content }}</p>
                  <div class="observation-foot">
                    <span
                      v-if="observationMaterialNames(observation.id) !== ''"
                      class="observation-materials"
                    >
                      关联材料：{{ observationMaterialNames(observation.id) }}
                    </span>
                    <el-button
                      v-if="!selectedIsHistorical"
                      size="small"
                      text
                      type="primary"
                      @click="openObservationLink(observation)"
                    >
                      关联材料
                    </el-button>
                  </div>
                </li>
              </ol>

              <div v-if="!selectedIsHistorical" class="observation-form">
                <el-input
                  v-model="observationText"
                  type="textarea"
                  :rows="2"
                  :maxlength="2000"
                  show-word-limit
                  placeholder="记录一条现场观察"
                />
                <p v-if="observationError !== null" class="field-error">{{ observationError }}</p>
                <div class="observation-actions">
                  <el-button
                    type="primary"
                    class="rm-brand-btn"
                    :loading="observationSubmitting"
                    :disabled="observationText.trim() === ''"
                    @click="addObservation"
                  >
                    追加观察
                  </el-button>
                </div>
              </div>
            </div>
          </section>

          <ViewingClaimsPanel :viewing="selectedViewing" :pid="pid" :read-only="selectedIsHistorical" />

          <ViewingMaterialsPanel
            :viewing="selectedViewing"
            :pid="pid"
            :read-only="selectedIsHistorical"
            :refresh-token="materialsRefreshToken"
          />
        </section>

        <EmptyState
          v-else
          title="请选择一次看房"
          description="从左侧看房记录选择，或点击“新建看房记录”。"
          compact
        />
      </div>
    </template>

    <ObservationMaterialLinkDialog
      :open="observationLinkTarget !== null"
      :pid="pid"
      :viewing-id="selectedViewing?.id ?? ''"
      :observation="observationLinkTarget"
      :read-only="selectedIsHistorical"
      @close="closeObservationLink"
      @linked="onObservationMaterialLinked"
    />
  </div>
</template>

<style scoped>
.viewings-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.viewings-toolbar {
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

.new-viewing-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 0 10px;
}

.new-viewing-label {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.new-viewed-at {
  width: 210px;
}

.new-viewing-hint {
  font-size: 11.5px;
  color: var(--rm-text-muted);
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.viewings-loading {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
}

.viewings-layout {
  display: grid;
  grid-template-columns: 280px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

.viewing-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface-subtle);
}

.viewing-item {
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

.viewing-item:hover {
  border-color: var(--rm-primary-border);
}

.viewing-item-active {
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

.item-remark {
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.item-counts {
  font-size: 11px;
  color: var(--rm-text-secondary);
}

.viewing-detail {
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
}

.detail-date {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.history-round-note {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.detail-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.dirty-hint {
  font-size: 11px;
  color: var(--rm-warning);
}

.detail-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 8px;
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

.checklist {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.checklist-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.checklist-main {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex: 1;
  min-width: 0;
}

.checklist-text {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-strong);
  font-weight: 500;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.checklist-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.checklist-title-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.check-status {
  flex-shrink: 0;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--rm-surface-subtle);
  color: var(--rm-text-muted);
  font-size: 11px;
  line-height: 1.6;
}

.check-status-done {
  background: var(--rm-success-soft, #ecfdf5);
  color: var(--rm-success-strong, #047857);
}

.checklist-requirement {
  margin: 0;
  font-size: 12px;
  color: var(--rm-primary-strong);
  line-height: 1.5;
}

.observation-card {
  padding: 2px 12px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface);
}

.observation-empty {
  margin: 8px 0 2px;
  font-size: 12.5px;
  color: var(--rm-text-secondary);
}

.observation-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.observation-row {
  padding: 9px 0;
  border-top: 1px dashed var(--rm-border-soft);
}

.observation-row:first-child {
  padding-top: 8px;
  border-top: none;
}

.observation-content {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-strong);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.observation-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 3px;
}

.observation-materials {
  font-size: 11.5px;
  color: var(--rm-primary-strong);
  overflow-wrap: anywhere;
}

.section-note {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.observation-form {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
  padding-top: 9px;
  border-top: 1px solid var(--rm-border-soft);
}

.observation-actions {
  display: flex;
  justify-content: flex-end;
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

@media (max-width: 900px) {
  .viewings-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .viewings-toolbar,
  .detail-head {
    align-items: stretch;
    flex-direction: column;
  }

  .new-viewed-at {
    width: 100%;
  }

  .head-actions,
  .detail-actions {
    width: 100%;
  }

  .head-actions :deep(.el-button),
  .detail-actions :deep(.el-button) {
    flex: 1;
  }

  .checklist-row {
    flex-wrap: wrap;
  }

  .checklist-row > :deep(.el-button) {
    margin-left: auto;
  }
}
</style>
