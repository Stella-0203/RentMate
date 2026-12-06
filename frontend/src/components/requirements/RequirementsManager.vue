<script setup lang="ts">
/**
 * F08 需求管理（Day 1；承载于 F06 计划工作台内部，不新增路由）
 *
 * 职责：
 *   - 独立拉取当前计划全部需求（size=100 循环，不假设首页含全部）；
 *   - 新增 / 编辑 / 暂搁 / 删除四条写路径，全部经契约接口：
 *       POST /plans/{planId}/requirements（创建表单支持结构化需求字段）
 *       PATCH /requirements/{rid}（编辑表单支持修改 dimension/unit/operator/
 *         value_number/value_text；暂搁仅提交 status=shelved；本期不提供恢复）
 *       DELETE /requirements/{rid}（软删除，列表不再展示）
 *   - 422 details 映射到表单项；409/网络错误整体提示，不吞错；
 *   - 成功后重新拉取列表，计数与分组以服务端数据为准；
 *   - 返回父级计划工作台由 back 事件触发（父级负责刷新摘要与计划计数）。
 *
 * 边界：
 *   - PATCH 的结构化字段使用局部临时类型 RequirementStructuredPatch，
 *     因为 OpenAPI PATCH 请求体尚未声明这些字段；待契约同步后移除；
 *   - 结构化条件不提供 value_bool（需求模型没有该列）；
 *   - 不展示"恢复暂搁"操作（契约 shelved→active 返回 409）；
 *   - 不计算"符合/不符合"，不调用比较接口。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from "vue"
import { ElMessage } from "element-plus"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest } from "../../api/client"
import {
  describeApiError,
  isConflictError,
  isNotFoundError,
  isStateIllegalError,
  isValidationError,
} from "../../utils/errors"
import { applyServerFieldErrors, clearFieldErrors } from "../../utils/form-errors"
import { confirmAction } from "../../utils/confirm"
import { fetchAllPages } from "../../utils/paging"
import EmptyState from "../EmptyState.vue"
import EntryCard from "../EntryCard.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import {
  REQUIREMENT_IMPORTANCE_TEXT,
  REQUIREMENT_KIND_TEXT,
  REQUIREMENT_STATUS_TEXT,
} from "../../types/enums"
import type { Requirement, RequirementImportance, RequirementKind } from "../../types/api"

const props = defineProps<{
  planId: string
  planName: string
}>()

const emit = defineEmits<{ back: [] }>()

/* ---------------------------------------------------------------------------
 * 列表加载（独立请求序号 + 卸载标记）
 * ------------------------------------------------------------------------- */

const requirements = ref<Requirement[]>([])
const loading = ref(false)
const loadError = ref<string | null>(null)

let requestSeq = 0
let disposed = false

async function loadRequirements(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  loading.value = true
  loadError.value = null
  try {
    const items = await fetchAllPages<Requirement>(
      `/plans/${props.planId}/requirements`,
      () => !disposed && seq === requestSeq,
    )
    if (items === null || disposed || seq !== requestSeq) {
      return
    }
    // 元素浅拷贝：与 Mock 内存库活引用解耦
    requirements.value = items.map((item) => ({ ...item }))
  } catch (error) {
    if (disposed || seq !== requestSeq) {
      return
    }
    requirements.value = []
    loadError.value = describeApiError(error)
  } finally {
    if (!disposed && seq === requestSeq) {
      loading.value = false
    }
  }
}

onMounted(() => {
  void loadRequirements()
})

onBeforeUnmount(() => {
  disposed = true
  requestSeq += 1
})

/* ---------------------------------------------------------------------------
 * 派生分组与计数
 * ------------------------------------------------------------------------- */

const activeRequirements = computed(() =>
  requirements.value.filter((requirement) => requirement.status === "active"),
)
const shelvedRequirements = computed(() =>
  requirements.value.filter((requirement) => requirement.status === "shelved"),
)
const activeHardRequirements = computed(() =>
  activeRequirements.value.filter((requirement) => requirement.kind === "hard"),
)
const activePreferenceRequirements = computed(() =>
  activeRequirements.value.filter((requirement) => requirement.kind === "preference"),
)
const summary = computed(() => ({
  active: activeRequirements.value.length,
  hard: activeHardRequirements.value.length,
  preference: activePreferenceRequirements.value.length,
  shelved: shelvedRequirements.value.length,
}))

function kindTone(kind: RequirementKind): "brand" | "neutral" {
  return kind === "hard" ? "brand" : "neutral"
}

function importanceText(requirement: Requirement): string {
  if (requirement.importance === null || requirement.importance === undefined) {
    return "未填写"
  }
  return REQUIREMENT_IMPORTANCE_TEXT[requirement.importance]
}

/* ---------------------------------------------------------------------------
 * 新增 / 编辑表单
 * ------------------------------------------------------------------------- */

type DialogMode = "create" | "edit"
type RequirementInputMode = "number" | "date" | "text"
type RequirementComparator = "lte" | "gte" | "eq"
type RequirementCategoryKey =
  | "budget"
  | "commute"
  | "layout"
  | "movein"
  | "orientation"
  | "elevator"
  | "pet"
  | "custom"

interface RequirementCategory {
  key: RequirementCategoryKey
  label: string
  dimension: string
  mode: RequirementInputMode
  unit: string
  comparator: RequirementComparator
  placeholder: string
  help: string
  defaultKind: RequirementKind
  options?: string[]
}

/** 常见需求模板：用户选一个就能得到自然语言表单；字段仍映射到原契约 */
const REQUIREMENT_CATEGORIES: readonly RequirementCategory[] = [
  {
    key: "budget",
    label: "租金预算",
    dimension: "租金",
    mode: "number",
    unit: "元/月",
    comparator: "lte",
    placeholder: "例如 8000",
    help: "你每月最多愿意支付的租金。",
    defaultKind: "hard",
  },
  {
    key: "commute",
    label: "通勤时间",
    dimension: "通勤",
    mode: "number",
    unit: "分钟",
    comparator: "lte",
    placeholder: "例如 30",
    help: "从住处到公司单程最多愿意花的时间。",
    defaultKind: "hard",
  },
  {
    key: "layout",
    label: "户型",
    dimension: "户型",
    mode: "text",
    unit: "",
    comparator: "eq",
    placeholder: "例如 两房",
    help: "你需要几个独立房间。",
    defaultKind: "hard",
    options: ["一房", "两房", "三房", "四房及以上"],
  },
  {
    key: "movein",
    label: "入住时间",
    dimension: "入住",
    mode: "date",
    unit: "",
    comparator: "lte",
    placeholder: "选择日期",
    help: "最晚可以接受的入住日期。",
    defaultKind: "hard",
  },
  {
    key: "orientation",
    label: "朝向",
    dimension: "朝向",
    mode: "text",
    unit: "",
    comparator: "eq",
    placeholder: "例如 南",
    help: "对采光方向的偏好。",
    defaultKind: "preference",
    options: ["南", "东南", "东", "西南", "西", "北", "都可以"],
  },
  {
    key: "elevator",
    label: "电梯",
    dimension: "楼栋",
    mode: "text",
    unit: "",
    comparator: "eq",
    placeholder: "例如 有电梯",
    help: "是否要求电梯房。",
    defaultKind: "preference",
    options: ["有电梯", "无电梯", "都可以"],
  },
  {
    key: "pet",
    label: "宠物",
    dimension: "宠物",
    mode: "text",
    unit: "",
    comparator: "eq",
    placeholder: "例如 可养猫",
    help: "房东是否允许养宠物。",
    defaultKind: "preference",
    options: ["可养猫", "可养狗", "可养宠物", "不可养宠物", "不限"],
  },
  {
    key: "custom",
    label: "其他要求",
    dimension: "",
    mode: "text",
    unit: "",
    comparator: "eq",
    placeholder: "例如 希望有独立阳台",
    help: "用一句话描述你的要求。",
    defaultKind: "hard",
  },
]

const CATEGORY_MAP = new Map(REQUIREMENT_CATEGORIES.map((item) => [item.key, item]))

const COMPARATOR_OPTIONS: { value: RequirementComparator; label: string }[] = [
  { value: "lte", label: "不超过" },
  { value: "gte", label: "不少于" },
  { value: "eq", label: "等于" },
]

const MODE_OPTIONS: { value: RequirementInputMode; label: string }[] = [
  { value: "number", label: "金额或数量" },
  { value: "date", label: "日期" },
  { value: "text", label: "文字说明" },
]

const dialogVisible = ref(false)
const dialogMode = ref<DialogMode>("create")
const editingRequirement = ref<Requirement | null>(null)
const formRef = ref<FormInstance>()
const form = reactive<{
  name: string
  kind: RequirementKind | ""
  category: RequirementCategoryKey | ""
  customCategory: string
  mode: RequirementInputMode
  comparator: RequirementComparator
  value_number: string
  value_text: string
  unit: string
  content: string
  importance: RequirementImportance | null
}>({
  name: "",
  kind: "",
  category: "budget",
  customCategory: "",
  mode: "number",
  comparator: "lte",
  value_number: "",
  value_text: "",
  unit: "元/月",
  content: "",
  importance: null,
})
const formBaseline = ref("")
const submitting = ref(false)
const formError = ref<string | null>(null)
const serverErrors = reactive<Record<string, string>>({})
/** 高级设置默认收起：单位、自定义类别等只在需要时出现 */
const advancedOpen = ref(false)

const selectedCategory = computed<RequirementCategory | null>(() =>
  form.category === "" ? null : CATEGORY_MAP.get(form.category) ?? null,
)

const effectiveMode = computed<RequirementInputMode>(
  () => selectedCategory.value?.mode ?? form.mode,
)

const effectiveUnit = computed<string>(() => {
  if (effectiveMode.value !== "number") {
    return ""
  }
  return selectedCategory.value?.unit || form.unit.trim()
})

const valuePlaceholder = computed<string>(
  () => selectedCategory.value?.placeholder ?? "填写你的具体要求",
)

const textOptions = computed<string[]>(() => selectedCategory.value?.options ?? [])

const formRules: FormRules = {
  name: [
    { required: true, message: "请输入需求名称", trigger: "blur" },
    { max: 80, message: "需求名称不能超过 80 个字符", trigger: "blur" },
  ],
  kind: [{ required: true, message: "请选择需求类型", trigger: "change" }],
  category: [{ required: true, message: "请选择需求类别", trigger: "change" }],
  value_number: [
    {
      validator: (_rule, value, callback) => {
        const raw = typeof value === "string" ? value.trim() : ""
        if (raw === "" || Number.isFinite(Number(raw))) {
          callback()
        } else {
          callback(new Error("请输入有效数字"))
        }
      },
      trigger: "blur",
    },
  ],
  content: [{ max: 2000, message: "补充说明不能超过 2000 个字符", trigger: "blur" }],
}

/** 422 details 的字段名 → 中文标签（技术字段名只用于映射，不在界面展示） */
const FIELD_LABELS: Record<string, string> = {
  name: "需求名称",
  content: "补充说明",
  kind: "需求类型",
  dimension: "需求类别",
  unit: "单位",
  operator: "比较方式",
  value_number: "金额/数量",
  value_text: "具体内容",
  importance: "重要程度",
  status: "需求状态",
}

const importanceOptions: { value: RequirementImportance; label: string }[] = [
  { value: 1, label: REQUIREMENT_IMPORTANCE_TEXT[1] },
  { value: 2, label: REQUIREMENT_IMPORTANCE_TEXT[2] },
  { value: 3, label: REQUIREMENT_IMPORTANCE_TEXT[3] },
]

/**
 * 临时适配：OpenAPI PATCH /requirements/{rid} 尚未声明这些结构化字段；
 * 按负责人已确认的 B2 规则在前端与 Mock 先行支持，待契约同步后移除本类型。
 */
interface RequirementStructuredPatch {
  dimension: string
  unit: string | null
  operator: string | null
  value_number: number | null
  value_text: string | null
}

function parseOptionalNumber(raw: string): number | null {
  const text = raw.trim()
  if (text === "") {
    return null
  }
  const value = Number(text)
  return Number.isFinite(value) ? value : null
}

/** 列表展示：把技术运算符转成自然语言；未知运算符不原样暴露 */
function numberOperatorText(operator: string | null | undefined): string {
  const raw = (operator ?? "").trim().toLowerCase()
  if (raw === "lte" || raw === "<=" || raw === "不超过") {
    return "不超过"
  }
  if (raw === "gte" || raw === ">=" || raw === "不少于") {
    return "不少于"
  }
  if (raw === "eq" || raw === "=" || raw === "等于") {
    return "等于"
  }
  return ""
}

function dateOperatorText(operator: string | null | undefined): string {
  const raw = (operator ?? "").trim().toLowerCase()
  if (raw === "gte" || raw === ">=" || raw === "不早于") {
    return "不早于"
  }
  if (raw === "eq" || raw === "=" || raw === "就是") {
    return "就是"
  }
  return "不晚于"
}

function isDateText(value: string | null | undefined): boolean {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)
}

/** 自然语言需求摘要：不展示 dimension/operator 等技术字段 */
function requirementSummary(requirement: Requirement): string {
  const unit = requirement.unit ? ` ${requirement.unit}` : ""
  if (requirement.value_number !== null && requirement.value_number !== undefined) {
    const prefix = numberOperatorText(requirement.operator)
    return `${prefix ? `${prefix} ` : ""}${requirement.value_number}${unit}`.trim()
  }
  if (requirement.value_text !== null && requirement.value_text !== undefined && requirement.value_text !== "") {
    if (isDateText(requirement.value_text)) {
      return `${dateOperatorText(requirement.operator)} ${requirement.value_text}`
    }
    return requirement.value_text
  }
  return requirement.dimension
}

function inferMode(requirement: Requirement): RequirementInputMode {
  if (requirement.value_number !== null && requirement.value_number !== undefined) {
    return "number"
  }
  if (isDateText(requirement.value_text)) {
    return "date"
  }
  return "text"
}

function inferComparator(operator: string | null | undefined): RequirementComparator {
  const raw = (operator ?? "").trim().toLowerCase()
  if (raw === "gte" || raw === ">=" || raw === "不少于" || raw === "不早于") {
    return "gte"
  }
  if (raw === "eq" || raw === "=" || raw === "等于" || raw === "就是") {
    return "eq"
  }
  return "lte"
}

function resetForm(): void {
  form.name = "预算"
  form.kind = "hard"
  form.category = "budget"
  form.customCategory = ""
  form.mode = "number"
  form.comparator = "lte"
  form.value_number = ""
  form.value_text = ""
  form.unit = "元/月"
  form.content = ""
  form.importance = null
  advancedOpen.value = false
  formBaseline.value = JSON.stringify(form)
  formError.value = null
  clearFieldErrors(serverErrors)
  void nextTick(() => {
    formRef.value?.clearValidate()
  })
}

/** 创建时的常见需求快捷模板：只改表单，不改契约字段 */
function applyPreset(key: RequirementCategoryKey): void {
  const category = CATEGORY_MAP.get(key)
  if (category === undefined) {
    return
  }
  form.category = key
  form.name = category.label
  form.kind = category.defaultKind
  form.mode = category.mode
  form.comparator = category.comparator
  form.unit = category.unit
  form.value_number = ""
  form.value_text = ""
  form.customCategory = ""
  advancedOpen.value = false
  formError.value = null
  clearFieldErrors(serverErrors)
}

function onCategoryChange(): void {
  const category = selectedCategory.value
  if (category === null) {
    advancedOpen.value = true
    return
  }
  form.mode = category.mode
  form.comparator = category.comparator
  form.unit = category.unit
  if (dialogMode.value === "create" && textOptions.value.length === 0) {
    form.value_number = ""
    form.value_text = ""
  }
}

function openCreateDialog(): void {
  dialogMode.value = "create"
  editingRequirement.value = null
  resetForm()
  dialogVisible.value = true
}

function openEditDialog(requirement: Requirement): void {
  dialogMode.value = "edit"
  editingRequirement.value = requirement
  const actualMode = inferMode(requirement)
  const matched = REQUIREMENT_CATEGORIES.find(
    (category) => category.dimension === requirement.dimension && category.mode === actualMode,
  )
  form.name = requirement.name
  form.kind = requirement.kind
  form.category = matched?.key ?? "custom"
  form.customCategory = matched ? "" : requirement.dimension
  form.mode = actualMode
  form.comparator = inferComparator(requirement.operator)
  form.unit = requirement.unit ?? matched?.unit ?? ""
  form.value_number =
    requirement.value_number === null || requirement.value_number === undefined
      ? ""
      : String(requirement.value_number)
  form.value_text = requirement.value_text ?? ""
  form.content = requirement.content ?? ""
  form.importance = requirement.importance ?? null
  advancedOpen.value = matched === undefined
  formBaseline.value = JSON.stringify(form)
  formError.value = null
  clearFieldErrors(serverErrors)
  dialogVisible.value = true
  void nextTick(() => {
    formRef.value?.clearValidate()
  })
}

function formDirty(): boolean {
  return JSON.stringify(form) !== formBaseline.value
}

/** 关闭（X / 遮罩 / ESC）与取消共用：有未保存修改先确认 */
function closeDialogIfAllowed(done: () => void): void {
  if (submitting.value) {
    return
  }
  if (!formDirty()) {
    done()
    return
  }
  void confirmAction({
    title: "放弃填写",
    message: "放弃本次填写？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      done()
    }
  })
}

function cancelDialog(): void {
  closeDialogIfAllowed(() => {
    dialogVisible.value = false
  })
}

async function submitForm(): Promise<void> {
  if (submitting.value) {
    return
  }
  const formInstance = formRef.value
  if (formInstance === undefined) {
    return
  }
  try {
    await formInstance.validate()
  } catch {
    return
  }
  const kind: RequirementKind | null =
    form.kind === "hard" || form.kind === "preference" ? form.kind : null
  if (kind === null) {
    return
  }
  const category = selectedCategory.value
  const dimension = (category?.dimension || form.customCategory.trim() || form.name.trim()).slice(0, 32)
  if (dimension === "") {
    formError.value = "请选择或填写需求类别"
    return
  }
  const mode = effectiveMode.value
  let valueNumber: number | null = null
  let valueText: string | null = null
  if (mode === "number") {
    if (form.value_number.trim() === "") {
      formError.value = "请填写具体的金额或数量"
      return
    }
    valueNumber = parseOptionalNumber(form.value_number)
    if (valueNumber === null) {
      formError.value = "请输入有效数字"
      return
    }
  } else {
    valueText = form.value_text.trim()
    if (valueText === "") {
      formError.value = mode === "date" ? "请选择日期" : "请填写具体要求"
      return
    }
    if (mode === "date" && !isDateText(valueText)) {
      formError.value = "请选择有效日期"
      return
    }
  }
  const structured: RequirementStructuredPatch = {
    dimension,
    unit: mode === "number" ? effectiveUnit.value || null : null,
    operator: mode === "text" ? null : form.comparator,
    value_number: valueNumber,
    value_text: valueText,
  }
  clearFieldErrors(serverErrors)
  formError.value = null
  submitting.value = true
  try {
    if (dialogMode.value === "create") {
      await apiRequest<Requirement>({
        method: "POST",
        path: `/plans/${props.planId}/requirements`,
        body: {
          name: form.name,
          content: form.content === "" ? null : form.content,
          kind,
          ...structured,
          importance: form.importance ?? null,
        },
      })
      if (disposed) {
        return
      }
      ElMessage.success("需求已新增")
    } else {
      const target = editingRequirement.value
      if (target === null) {
        return
      }
      await apiRequest<Requirement>({
        method: "PATCH",
        path: `/requirements/${target.id}`,
        body: {
          name: form.name,
          content: form.content === "" ? null : form.content,
          kind,
          ...structured,
          importance: form.importance ?? null,
        },
      })
      if (disposed) {
        return
      }
      ElMessage.success("需求已更新")
    }
    dialogVisible.value = false
    await loadRequirements()
  } catch (error) {
    if (disposed) {
      return
    }
    if (isValidationError(error)) {
      applyServerFieldErrors(error.payload.details, serverErrors, FIELD_LABELS)
      formError.value = error.payload.message
    } else if (isConflictError(error) || isNotFoundError(error)) {
      // 已删除/不存在：关闭弹窗并刷新，避免继续编辑终态数据
      ElMessage.warning(describeApiError(error))
      dialogVisible.value = false
      await loadRequirements()
    } else {
      formError.value = describeApiError(error)
    }
  } finally {
    if (!disposed) {
      submitting.value = false
    }
  }
}

/* ---------------------------------------------------------------------------
 * 行操作：暂搁 / 删除（互斥，防止重复提交）
 * ------------------------------------------------------------------------- */

const actionBusy = ref(false)

async function shelveRequirement(requirement: Requirement): Promise<void> {
  if (actionBusy.value) {
    return
  }
  const confirmed = await confirmAction({
    title: "暂搁需求",
    message: "暂搁后该需求仍留在本页，但不参与新的比较和新的看房清单。本期不支持恢复。",
    confirmText: "暂搁",
    cancelText: "取消",
  })
  if (!confirmed || disposed) {
    return
  }
  actionBusy.value = true
  try {
    await apiRequest<Requirement>({
      method: "PATCH",
      path: `/requirements/${requirement.id}`,
      body: { status: "shelved" },
    })
    if (disposed) {
      return
    }
    ElMessage.success("需求已暂搁")
    await loadRequirements()
  } catch (error) {
    if (disposed) {
      return
    }
    if (isConflictError(error) || isNotFoundError(error)) {
      ElMessage.warning(describeApiError(error))
      await loadRequirements()
    } else {
      ElMessage.error(describeApiError(error))
    }
  } finally {
    if (!disposed) {
      actionBusy.value = false
    }
  }
}

async function deleteRequirement(requirement: Requirement): Promise<void> {
  if (actionBusy.value) {
    return
  }
  const confirmed = await confirmAction({
    title: "删除需求",
    message: "删除后不再使用这条需求。已经生成的比较结果保持原样。",
    confirmText: "删除",
    cancelText: "取消",
  })
  if (!confirmed || disposed) {
    return
  }
  actionBusy.value = true
  try {
    await apiRequest({
      method: "DELETE",
      path: `/requirements/${requirement.id}`,
    })
    if (disposed) {
      return
    }
    ElMessage.success("需求已删除")
    await loadRequirements()
  } catch (error) {
    if (disposed) {
      return
    }
    if (isStateIllegalError(error)) {
      // B3：重复删除是终态冲突，刷新列表让陈旧项消失，不重试、不重复弹窗
      ElMessage.warning("该需求已删除，列表已刷新")
      await loadRequirements()
    } else if (isConflictError(error) || isNotFoundError(error)) {
      ElMessage.warning(describeApiError(error))
      await loadRequirements()
    } else {
      ElMessage.error(describeApiError(error))
    }
  } finally {
    if (!disposed) {
      actionBusy.value = false
    }
  }
}
</script>

<template>
  <div class="req-manager">
    <div class="req-toolbar">
      <button type="button" class="req-back" @click="emit('back')">← 返回计划工作台</button>
      <el-button type="primary" class="rm-brand-btn" @click="openCreateDialog">新增需求</el-button>
    </div>

    <section class="rm-panel req-overview" aria-label="需求总览">
      <h2 class="overview-title">需求总览</h2>
      <div class="overview-grid">
        <div class="overview-item">
          <strong>{{ summary.active }}</strong>
          <span>正在使用</span>
        </div>
        <div class="overview-item">
          <strong>{{ summary.hard }}</strong>
          <span>硬性条件</span>
        </div>
        <div class="overview-item">
          <strong>{{ summary.preference }}</strong>
          <span>偏好</span>
        </div>
        <div class="overview-item">
          <strong>{{ summary.shelved }}</strong>
          <span>暂搁</span>
        </div>
      </div>
    </section>

    <p v-if="loading" class="hint">正在加载需求…</p>

    <ErrorState
      v-else-if="loadError !== null"
      :message="loadError"
      hint="需求列表加载失败，可点击重试。"
      :loading="loading"
      @retry="loadRequirements"
    />

    <template v-else>
      <section class="req-group" aria-label="正在使用的需求">
        <h2 class="group-title">正在使用（{{ activeRequirements.length }}）</h2>
        <EmptyState
          v-if="activeRequirements.length === 0"
          compact
          title="还没有正在使用的需求"
          description="没有需求也可以继续添加房源；比较时只展示房源信息，不做是否符合的判断。"
        />
        <template v-else>
          <div v-if="activeHardRequirements.length > 0" class="req-subgroup">
            <h3 class="subgroup-title">硬性条件（{{ activeHardRequirements.length }}）</h3>
            <div class="req-list">
              <EntryCard
                v-for="requirement in activeHardRequirements"
                :key="requirement.id"
                class="req-card"
              >
                <template #title>
                  <span class="req-name">{{ requirement.name }}</span>
                </template>
                <template #actions>
                  <el-button size="small" @click="openEditDialog(requirement)">编辑</el-button>
                  <el-button
                    size="small"
                    :disabled="actionBusy"
                    @click="shelveRequirement(requirement)"
                  >
                    暂搁
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    plain
                    :disabled="actionBusy"
                    @click="deleteRequirement(requirement)"
                  >
                    删除
                  </el-button>
                </template>
                <template #meta>
                  <StatusBadge :text="REQUIREMENT_KIND_TEXT[requirement.kind]" :tone="kindTone(requirement.kind)" />
                  <StatusBadge :text="`重要程度：${importanceText(requirement)}`" />
                  <StatusBadge :text="REQUIREMENT_STATUS_TEXT[requirement.status]" tone="success" />
                  <span class="req-dimension">要求：{{ requirementSummary(requirement) }}</span>
                </template>
                <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
              </EntryCard>
            </div>
          </div>

          <div v-if="activePreferenceRequirements.length > 0" class="req-subgroup">
            <h3 class="subgroup-title">偏好（{{ activePreferenceRequirements.length }}）</h3>
            <div class="req-list">
              <EntryCard
                v-for="requirement in activePreferenceRequirements"
                :key="requirement.id"
                class="req-card"
              >
                <template #title>
                  <span class="req-name">{{ requirement.name }}</span>
                </template>
                <template #actions>
                  <el-button size="small" @click="openEditDialog(requirement)">编辑</el-button>
                  <el-button
                    size="small"
                    :disabled="actionBusy"
                    @click="shelveRequirement(requirement)"
                  >
                    暂搁
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    plain
                    :disabled="actionBusy"
                    @click="deleteRequirement(requirement)"
                  >
                    删除
                  </el-button>
                </template>
                <template #meta>
                  <StatusBadge :text="REQUIREMENT_KIND_TEXT[requirement.kind]" :tone="kindTone(requirement.kind)" />
                  <StatusBadge :text="`重要程度：${importanceText(requirement)}`" />
                  <StatusBadge :text="REQUIREMENT_STATUS_TEXT[requirement.status]" tone="success" />
                  <span class="req-dimension">要求：{{ requirementSummary(requirement) }}</span>
                </template>
                <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
              </EntryCard>
            </div>
          </div>
        </template>
      </section>

      <section class="req-group req-group-shelved" aria-label="暂搁的需求">
        <h2 class="group-title">暂搁（{{ shelvedRequirements.length }}）</h2>
        <EmptyState
          v-if="shelvedRequirements.length === 0"
          compact
          title="没有暂搁的需求"
        />
        <div v-else class="req-list">
          <EntryCard
            v-for="requirement in shelvedRequirements"
            :key="requirement.id"
            class="req-card"
          >
            <template #title>
              <span class="req-name">{{ requirement.name }}</span>
            </template>
            <template #actions>
              <el-button size="small" @click="openEditDialog(requirement)">编辑</el-button>
              <el-button
                size="small"
                type="danger"
                plain
                :disabled="actionBusy"
                @click="deleteRequirement(requirement)"
              >
                删除
              </el-button>
            </template>
            <template #meta>
              <StatusBadge :text="REQUIREMENT_KIND_TEXT[requirement.kind]" :tone="kindTone(requirement.kind)" />
              <StatusBadge
                :text="`重要程度：${importanceText(requirement)}`"
                :tone="requirement.importance === 3 ? 'danger' : 'neutral'"
              />
              <StatusBadge :text="REQUIREMENT_STATUS_TEXT[requirement.status]" tone="warning" />
              <span class="req-dimension">要求：{{ requirementSummary(requirement) }}</span>
            </template>
            <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
          </EntryCard>
        </div>
      </section>
    </template>

    <!-- 新增 / 编辑共用表单：界面使用自然语言，提交时映射回原契约字段 -->
    <el-dialog
      v-model="dialogVisible"
      :title="dialogMode === 'create' ? '新增需求' : '编辑需求'"
      :width="'min(94vw, 560px)'"
      :top="'5vh'"
      :before-close="closeDialogIfAllowed"
    >
      <el-alert v-if="formError" type="error" :title="formError" show-icon class="form-alert" />
      <p class="form-context">所属计划：{{ planName }}</p>

      <div v-if="dialogMode === 'create'" class="preset-block">
        <div class="preset-row">
          <button
            v-for="category in REQUIREMENT_CATEGORIES"
            :key="category.key"
            type="button"
            class="preset-chip"
            :class="{ 'preset-chip-active': form.category === category.key }"
            @click="applyPreset(category.key)"
          >
            {{ category.label }}
          </button>
        </div>
      </div>

      <el-form ref="formRef" :model="form" :rules="formRules" label-position="top">
        <el-form-item label="需求名称" prop="name" :error="serverErrors.name">
          <el-input
            v-model.trim="form.name"
            maxlength="80"
            show-word-limit
            placeholder="例如：预算、通勤时间、希望有阳台"
          />
        </el-form-item>

        <el-form-item label="需求类型" prop="kind" :error="serverErrors.kind">
          <el-radio-group v-model="form.kind">
            <el-radio value="hard">硬性条件</el-radio>
            <el-radio value="preference">偏好</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="需求类别" prop="category" :error="serverErrors.category">
          <el-select
            v-model="form.category"
            class="category-select"
            placeholder="选择这条需求属于哪一类"
            @change="onCategoryChange"
          >
            <el-option
              v-for="category in REQUIREMENT_CATEGORIES"
              :key="category.key"
              :value="category.key"
              :label="category.label"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="具体要求" prop="value_text" :error="serverErrors.value_text || serverErrors.value_number">
          <div v-if="effectiveMode === 'number'" class="value-row">
            <el-select v-model="form.comparator" class="comparator-select">
              <el-option
                v-for="option in COMPARATOR_OPTIONS"
                :key="option.value"
                :value="option.value"
                :label="option.label"
              />
            </el-select>
            <el-input
              v-model="form.value_number"
              class="value-input"
              inputmode="decimal"
              :placeholder="valuePlaceholder"
            />
            <span v-if="effectiveUnit" class="unit-suffix">{{ effectiveUnit }}</span>
          </div>

          <div v-else-if="effectiveMode === 'date'" class="value-row">
            <el-select v-model="form.comparator" class="comparator-select">
              <el-option
                v-for="option in COMPARATOR_OPTIONS"
                :key="option.value"
                :value="option.value"
                :label="option.label"
              />
            </el-select>
            <el-input
              v-model="form.value_text"
              type="date"
              class="value-input"
              aria-label="选择日期"
            />
          </div>

          <el-select
            v-else-if="textOptions.length > 0"
            v-model="form.value_text"
            class="text-value-select"
            filterable
            allow-create
            default-first-option
            :placeholder="valuePlaceholder"
          >
            <el-option v-for="option in textOptions" :key="option" :value="option" :label="option" />
          </el-select>

          <el-input
            v-else
            v-model.trim="form.value_text"
            maxlength="200"
            :placeholder="valuePlaceholder"
          />
        </el-form-item>

        <el-form-item label="补充说明（选填）" prop="content" :error="serverErrors.content">
          <el-input
            v-model="form.content"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            placeholder="例如：不含水电费；物业费由房东承担；周末看房更方便"
          />
        </el-form-item>

        <el-form-item label="重要程度（选填）" prop="importance" :error="serverErrors.importance">
          <el-select v-model="form.importance" placeholder="不设置" clearable class="importance-select">
            <el-option
              v-for="option in importanceOptions"
              :key="option.value"
              :value="option.value"
              :label="option.label"
            />
          </el-select>
        </el-form-item>

        <details class="advanced-settings">
          <summary>高级设置（一般不用改）</summary>
          <div class="advanced-body">
            <el-form-item v-if="form.category === 'custom'" label="自定义类别（选填）">
              <el-input
                v-model.trim="form.customCategory"
                maxlength="32"
                show-word-limit
                placeholder="不填时会使用需求名称"
              />
            </el-form-item>
            <el-form-item v-if="form.category === 'custom'" label="具体内容形式">
              <el-radio-group v-model="form.mode">
                <el-radio v-for="option in MODE_OPTIONS" :key="option.value" :value="option.value">
                  {{ option.label }}
                </el-radio>
              </el-radio-group>
            </el-form-item>
            <el-form-item
              v-if="effectiveMode === 'number' && !selectedCategory?.unit"
              label="单位（选填）"
            >
              <el-input v-model.trim="form.unit" maxlength="16" placeholder="例如 元/月、分钟、㎡" />
            </el-form-item>
          </div>
        </details>
      </el-form>

      <template #footer>
        <el-button :disabled="submitting" @click="cancelDialog">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitForm">
          {{ dialogMode === "create" ? "保存需求" : "保存修改" }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.hint {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.req-manager {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.req-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.req-back {
  border: none;
  background: transparent;
  padding: 4px 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
  cursor: pointer;
}

.req-back:hover,
.req-back:focus-visible {
  color: var(--rm-primary);
}

.req-overview {
  padding: 16px;
}

.overview-title {
  margin: 0 0 12px;
  font-size: 16px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.overview-item {
  background: var(--rm-surface-subtle);
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.overview-item strong {
  font-size: 20px;
  font-weight: 700;
  color: var(--rm-text-strong);
}

.overview-item span {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.req-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.group-title {
  margin: 4px 0 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.subgroup-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-secondary);
}

.req-subgroup + .req-subgroup {
  margin-top: 14px;
}

.req-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.req-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text);
  word-break: break-all;
}

.req-dimension {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.req-content {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.form-alert {
  margin-bottom: 16px;
}

.form-context {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.readonly-value {
  margin: 0;
  font-size: 14px;
  color: var(--rm-text);
}

.structured-note {
  margin: -6px 0 12px;
  line-height: 1.6;
}

.importance-select {
  width: 160px;
}

.preset-block {
  margin-bottom: 14px;
  padding: 12px;
  border: 1px dashed var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
}

.preset-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.preset-chip {
  border: 1px solid var(--rm-border);
  border-radius: 999px;
  background: var(--rm-surface);
  color: var(--rm-text);
  padding: 5px 11px;
  font-size: 12.5px;
  line-height: 1.4;
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease;
}

.preset-chip:hover {
  border-color: var(--rm-primary-border);
  color: var(--rm-primary-strong);
}

.preset-chip-active {
  border-color: var(--rm-primary);
  background: var(--rm-primary-soft);
  color: var(--rm-primary-strong);
  font-weight: 600;
}

.category-select,
.text-value-select {
  width: 100%;
}

.value-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  flex-wrap: wrap;
}

.comparator-select {
  width: 110px;
  flex-shrink: 0;
}

.value-input {
  flex: 1;
  min-width: 150px;
}

.unit-suffix {
  flex-shrink: 0;
  color: var(--rm-text-secondary);
  font-size: 13px;
  white-space: nowrap;
}

.advanced-settings {
  margin-top: 4px;
  border-top: 1px dashed var(--rm-border);
  padding-top: 10px;
}

.advanced-settings summary {
  cursor: pointer;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
  user-select: none;
}

.advanced-body {
  padding-top: 10px;
}

@media (max-width: 768px) {
  .overview-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .req-toolbar :deep(.el-button) {
    min-height: 32px;
  }

  .comparator-select {
    width: 100px;
  }

  .value-row {
    gap: 6px;
  }
}
</style>
