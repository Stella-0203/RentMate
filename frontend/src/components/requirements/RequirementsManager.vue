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

const dialogVisible = ref(false)
const dialogMode = ref<DialogMode>("create")
const editingRequirement = ref<Requirement | null>(null)
const formRef = ref<FormInstance>()
const form = reactive<{
  name: string
  kind: RequirementKind | ""
  dimension: string
  unit: string
  operator: string
  value_number: string
  value_text: string
  content: string
  importance: RequirementImportance | null
}>({
  name: "",
  kind: "",
  dimension: "",
  unit: "",
  operator: "",
  value_number: "",
  value_text: "",
  content: "",
  importance: null,
})
const formBaseline = ref("")
const submitting = ref(false)
const formError = ref<string | null>(null)
const serverErrors = reactive<Record<string, string>>({})

const formRules: FormRules = {
  name: [
    { required: true, message: "请输入需求名称", trigger: "blur" },
    { max: 80, message: "需求名称不能超过 80 个字符", trigger: "blur" },
  ],
  kind: [{ required: true, message: "请选择需求类型", trigger: "change" }],
  dimension: [
    { required: true, message: "请填写需求维度", trigger: "blur" },
    { max: 32, message: "维度不能超过 32 个字符", trigger: "blur" },
  ],
  value_number: [
    {
      validator: (_rule, value, callback) => {
        const raw = typeof value === "string" ? value.trim() : ""
        if (raw === "" || Number.isFinite(Number(raw))) {
          callback()
        } else {
          callback(new Error("请输入有效数值"))
        }
      },
      trigger: "blur",
    },
  ],
  content: [{ max: 2000, message: "补充说明不能超过 2000 个字符", trigger: "blur" }],
}

/** 422 details 的字段名 → 中文标签 */
const FIELD_LABELS: Record<string, string> = {
  name: "需求名称",
  content: "补充说明",
  kind: "需求类型",
  dimension: "维度",
  unit: "单位",
  operator: "比较运算符",
  value_number: "数值",
  value_text: "文本值",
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

/** 列表展示结构化条件；不改变任何值 */
function conditionSummary(requirement: Requirement): string {
  const parts: string[] = [requirement.dimension]
  if (requirement.operator !== null && requirement.operator !== undefined && requirement.operator !== "") {
    parts.push(requirement.operator)
  }
  const unitSuffix = requirement.unit ? ` ${requirement.unit}` : ""
  if (requirement.value_number !== null && requirement.value_number !== undefined) {
    parts.push(`${requirement.value_number}${unitSuffix}`)
  }
  if (
    requirement.value_text !== null &&
    requirement.value_text !== undefined &&
    requirement.value_text !== ""
  ) {
    // 数值已展示单位时，文本值不再重复单位
    const textUnit = requirement.value_number === null || requirement.value_number === undefined ? unitSuffix : ""
    parts.push(`${requirement.value_text}${textUnit}`)
  }
  if (
    (requirement.value_number === null || requirement.value_number === undefined) &&
    (requirement.value_text === null || requirement.value_text === undefined || requirement.value_text === "") &&
    requirement.unit !== null &&
    requirement.unit !== undefined &&
    requirement.unit !== ""
  ) {
    parts.push(requirement.unit)
  }
  return parts.join(" ")
}

function resetForm(): void {
  form.name = ""
  form.kind = ""
  form.dimension = ""
  form.unit = ""
  form.operator = ""
  form.value_number = ""
  form.value_text = ""
  form.content = ""
  form.importance = null
  formBaseline.value = JSON.stringify(form)
  formError.value = null
  clearFieldErrors(serverErrors)
  void nextTick(() => {
    formRef.value?.clearValidate()
  })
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
  form.name = requirement.name
  form.kind = requirement.kind
  form.dimension = requirement.dimension
  form.unit = requirement.unit ?? ""
  form.operator = requirement.operator ?? ""
  form.value_number =
    requirement.value_number === null || requirement.value_number === undefined
      ? ""
      : String(requirement.value_number)
  form.value_text = requirement.value_text ?? ""
  form.content = requirement.content ?? ""
  form.importance = requirement.importance ?? null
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
  const valueNumber = parseOptionalNumber(form.value_number)
  if (form.value_number.trim() !== "" && valueNumber === null) {
    formError.value = "数值必须为有效数字"
    return
  }
  const structured: RequirementStructuredPatch = {
    dimension: form.dimension,
    unit: form.unit === "" ? null : form.unit,
    operator: form.operator === "" ? null : form.operator,
    value_number: valueNumber,
    value_text: form.value_text === "" ? null : form.value_text,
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

    <p class="req-note">
      硬性条件不因偏好更合适而被抵消；暂搁的需求留在本页，但不参与新的比较和新的看房清单。
    </p>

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
                  <span class="req-dimension">条件：{{ conditionSummary(requirement) }}</span>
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
                  <span class="req-dimension">条件：{{ conditionSummary(requirement) }}</span>
                </template>
                <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
              </EntryCard>
            </div>
          </div>
        </template>
      </section>

      <section class="req-group req-group-shelved" aria-label="暂搁的需求">
        <h2 class="group-title">暂搁（{{ shelvedRequirements.length }}）</h2>
        <p class="group-hint">
          暂搁的需求不参与新的比较和看房清单；本期不支持恢复。
        </p>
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
              <span class="req-dimension">条件：{{ conditionSummary(requirement) }}</span>
            </template>
            <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
          </EntryCard>
        </div>
      </section>
    </template>

    <!-- 新增 / 编辑共用表单：B2 结构化字段在新增/编辑均开放；OpenAPI PATCH 声明待补 -->
    <el-dialog
      v-model="dialogVisible"
      :title="dialogMode === 'create' ? '新增需求' : '编辑需求'"
      :width="'min(92vw, 520px)'"
      :top="'6vh'"
      :before-close="closeDialogIfAllowed"
    >
      <el-alert v-if="formError" type="error" :title="formError" show-icon class="form-alert" />
      <p class="form-context">所属计划：{{ planName }}</p>
      <el-form ref="formRef" :model="form" :rules="formRules" label-position="top">
        <el-form-item label="需求名称" prop="name" :error="serverErrors.name">
          <el-input
            v-model.trim="form.name"
            maxlength="80"
            show-word-limit
            placeholder="1-80 个字符"
          />
        </el-form-item>

        <el-form-item label="需求类型" prop="kind" :error="serverErrors.kind">
          <el-radio-group v-model="form.kind">
            <el-radio value="hard">硬性条件</el-radio>
            <el-radio value="preference">偏好</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="维度" prop="dimension" :error="serverErrors.dimension">
          <el-input
            v-model.trim="form.dimension"
            maxlength="32"
            show-word-limit
            placeholder="例如预算、位置"
          />
        </el-form-item>

        <el-form-item label="单位（可选）" prop="unit" :error="serverErrors.unit">
          <el-input v-model.trim="form.unit" placeholder="例如 元/月、分钟" />
        </el-form-item>

        <el-form-item label="比较运算符（可选）" prop="operator" :error="serverErrors.operator">
          <el-input v-model.trim="form.operator" placeholder="例如 lte / gte / eq" />
        </el-form-item>

        <el-form-item label="数值（可选）" prop="value_number" :error="serverErrors.value_number">
          <el-input v-model="form.value_number" inputmode="decimal" placeholder="例如 4500" />
        </el-form-item>

        <el-form-item label="文本值（可选）" prop="value_text" :error="serverErrors.value_text">
          <el-input v-model.trim="form.value_text" placeholder="例如 朝南" />
        </el-form-item>

        <p class="field-note structured-note">
          结构化条件不提供布尔值；数值与文本值可分别留空，留空提交 null。
        </p>

        <el-form-item label="补充说明" prop="content" :error="serverErrors.content">
          <el-input
            v-model="form.content"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            placeholder="可选，记录判断依据或补充条件"
          />
        </el-form-item>

        <el-form-item label="重要程度（可选）" prop="importance" :error="serverErrors.importance">
          <el-select v-model="form.importance" placeholder="可不填" clearable class="importance-select">
            <el-option
              v-for="option in importanceOptions"
              :key="option.value"
              :value="option.value"
              :label="option.label"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="submitting" @click="cancelDialog">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitForm">保存</el-button>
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

.req-note {
  margin: 0;
  padding: 10px 12px;
  background: var(--rm-primary-soft);
  border-radius: var(--rm-radius);
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.6;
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

.req-group-shelved .group-hint {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-muted);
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

.field-note {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--rm-text-muted);
}

.structured-note {
  margin: -6px 0 12px;
  line-height: 1.6;
}

.importance-select {
  width: 160px;
}

@media (max-width: 768px) {
  .overview-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .req-toolbar :deep(.el-button) {
    min-height: 32px;
  }
}
</style>
