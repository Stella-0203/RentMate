<script setup lang="ts">
/**
 * F16 手动录入信息项（弹窗）
 *
 * 契约：POST /properties/{pid}/items（ITEM-02）
 *   - 必填 name/category/nature/value_type；值只开放 value_text/value_number/value_unit；
 *   - 创建结果一律为 pending，必须回到待确认区经 F13 确认后才进入有效档案；
 *   - 不发送 item_code：F16 方案字段表未包含该输入项；
 *   - enum 以文本录入；boolean 手动录入暂停，等待 value_bool 契约补齐（C 类接口缺口）。
 *     现有 Boolean 待确认项仍可在档案中查看、按原值确认或排除。
 *
 * 本组件只负责表单与提交；成功后由父组件刷新档案并展示待确认区。
 */
import { computed, nextTick, reactive, ref, watch } from "vue"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isValidationError } from "../../utils/errors"
import { applyServerFieldErrors, clearFieldErrors } from "../../utils/form-errors"
import { confirmAction } from "../../utils/confirm"
import { ITEM_VALUE_TYPE_TEXT } from "../../types/enums"
import type { Item, ItemValueType, ManualItemCreateInput } from "../../types/api"

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    pid: string
    /** 已加载档案中出现过的类别，作为建议值 */
    categorySuggestions?: string[]
  }>(),
  { categorySuggestions: () => [] },
)

const emit = defineEmits<{
  (event: "update:modelValue", value: boolean): void
  (event: "created", item: Item): void
}>()

/** 产品设计建议值：类别与性质均为开放字符串，不作闭集校验 */
const DEFAULT_CATEGORIES = [
  "位置与交通",
  "房屋基本情况",
  "租金与费用",
  "房屋设施",
  "居住环境",
  "租赁条件",
  "其他",
] as const

const NATURE_SUGGESTIONS = ["客观属性", "费用信息", "条件约定", "用户观察", "用户评价"] as const

/**
 * B-03 V1.1：value_bool 契约补齐前，暂停手动创建新的 Boolean 信息项。
 * 选项保留但禁用，避免用户通过空值创建流程绕过限制。
 */
const VALUE_TYPE_OPTIONS = Object.entries(ITEM_VALUE_TYPE_TEXT).map(([value, label]) => ({
  value: value as ItemValueType,
  label: value === "boolean" ? `${label}（暂停）` : label,
  disabled: value === "boolean",
}))

const FIELD_LABELS: Record<string, string> = {
  name: "名称",
  category: "类别",
  nature: "性质",
  value_type: "值类型",
  value_text: "值",
  value_number: "值",
  value_unit: "单位",
  condition_label: "适用条件",
}

const formRef = ref<FormInstance>()
const form = reactive({
  name: "",
  category: "",
  nature: "",
  value_type: "text" as ItemValueType,
  valueText: "",
  valueNumber: "",
  /** Boolean 二选一控件的本地值；契约未开放 value_bool，当前仅用于展示控件 */
  valueBool: null as boolean | null,
  valueUnit: "",
  conditionLabel: "",
})
const serverErrors = reactive<Record<string, string>>({})
const submitError = ref<string | null>(null)
const submitting = ref(false)
const baseline = ref("")

const rules: FormRules = {
  name: [{ required: true, message: "请填写信息名称", trigger: "blur" }],
  category: [{ required: true, message: "请选择或填写类别", trigger: "change" }],
  nature: [{ required: true, message: "请填写信息性质", trigger: "blur" }],
  value_type: [{ required: true, message: "请选择值类型", trigger: "change" }],
}

const categoryOptions = computed(() => {
  const values = new Set<string>([...DEFAULT_CATEGORIES, ...props.categorySuggestions])
  return Array.from(values).sort((left, right) => left.localeCompare(right, "zh-Hans-CN"))
})

const valuePlaceholder = computed(() => {
  if (form.value_type === "number") {
    return "例如 4500"
  }
  if (form.value_type === "enum") {
    return "以文本录入，例如 押二付一"
  }
  return "例如 房东承担物业费"
})

const showTextValue = computed(
  () => form.value_type !== "number" && form.value_type !== "boolean",
)
const showBooleanInput = computed(() => form.value_type === "boolean")

function serverError(...keys: string[]): string | undefined {
  for (const key of keys) {
    const message = serverErrors[key]
    if (message !== undefined) {
      return message
    }
  }
  return undefined
}

function resetForm(): void {
  form.name = ""
  form.category = ""
  form.nature = ""
  form.value_type = "text"
  form.valueText = ""
  form.valueNumber = ""
  form.valueBool = null
  form.valueUnit = ""
  form.conditionLabel = ""
  submitError.value = null
  submitting.value = false
  clearFieldErrors(serverErrors)
  baseline.value = JSON.stringify(form)
  void nextTick(() => {
    formRef.value?.clearValidate()
  })
}

function isDirty(): boolean {
  return JSON.stringify(form) !== baseline.value
}

function onBeforeClose(done: () => void): void {
  if (submitting.value) {
    return
  }
  if (!isDirty()) {
    done()
    return
  }
  void confirmAction({
    title: "放弃填写",
    message: "放弃本次手动录入？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      done()
    }
  })
}

function closeDialog(): void {
  emit("update:modelValue", false)
}

function requestCancel(): void {
  if (submitting.value) {
    return
  }
  if (!isDirty()) {
    closeDialog()
    return
  }
  void confirmAction({
    title: "放弃填写",
    message: "放弃本次手动录入？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      closeDialog()
    }
  })
}

function buildBody(): ManualItemCreateInput | null {
  if (form.value_type === "boolean") {
    serverErrors.value_type = "Boolean 手动录入暂停：等待 value_bool 接口支持"
    return null
  }
  const isNumber = form.value_type === "number"
  const rawNumber = form.valueNumber.trim()
  if (isNumber && rawNumber !== "" && !Number.isFinite(Number(rawNumber))) {
    serverErrors.value_number = "请输入有效数值"
    return null
  }
  return {
    name: form.name.trim(),
    category: form.category.trim(),
    nature: form.nature.trim(),
    value_type: form.value_type,
    value_text: isNumber ? null : form.valueText.trim() === "" ? null : form.valueText,
    value_number: isNumber && rawNumber !== "" ? Number(rawNumber) : null,
    // Boolean 手动录入已在入口暂停；请求体不发送 value_bool。
    value_unit: form.valueUnit.trim() === "" ? null : form.valueUnit.trim(),
    condition_label: form.conditionLabel.trim() === "" ? null : form.conditionLabel.trim(),
  }
}

async function submit(): Promise<void> {
  const formInstance = formRef.value
  if (formInstance === undefined || submitting.value) {
    return
  }
  clearFieldErrors(serverErrors)
  submitError.value = null
  try {
    await formInstance.validate()
  } catch {
    return
  }
  // required 规则对纯空白字符串不生效，这里按业务要求补一次非空校验
  if (form.name.trim() === "") {
    serverErrors.name = "请填写信息名称"
    return
  }
  if (form.category.trim() === "") {
    serverErrors.category = "请选择或填写类别"
    return
  }
  if (form.nature.trim() === "") {
    serverErrors.nature = "请填写信息性质"
    return
  }
  const body = buildBody()
  if (body === null) {
    return
  }
  submitting.value = true
  try {
    const response = await apiRequest<Item>({
      method: "POST",
      path: `/properties/${props.pid}/items`,
      body,
    })
    if (response.body === null) {
      submitError.value = "创建响应为空，请重试"
      return
    }
    emit("created", response.body)
    closeDialog()
  } catch (error) {
    if (isValidationError(error)) {
      applyServerFieldErrors(error.payload.details, serverErrors, FIELD_LABELS)
      submitError.value = error.payload.message
    } else {
      submitError.value = describeApiError(error)
    }
  } finally {
    submitting.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      resetForm()
    }
  },
)
</script>

<template>
  <el-dialog
    :model-value="props.modelValue"
    title="手动录入信息项"
    :width="'min(92vw, 560px)'"
    :top="'6vh'"
    :before-close="onBeforeClose"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-alert v-if="submitError !== null" type="error" :title="submitError" show-icon class="form-alert" />
    <p class="form-hint">
      保存后进入「待确认」区，需在档案中确认后才计入有效档案，不会直接成为已确认信息。
    </p>

    <el-form ref="formRef" :model="form" :rules="rules" label-position="top">
      <el-form-item label="名称" prop="name" :error="serverErrors.name">
        <el-input v-model="form.name" placeholder="例如 租金" />
      </el-form-item>

      <el-form-item label="类别" prop="category" :error="serverErrors.category">
        <el-select
          v-model="form.category"
          class="full-select"
          filterable
          allow-create
          default-first-option
          placeholder="选择建议类别，或输入自定义类别"
        >
          <el-option v-for="category in categoryOptions" :key="category" :label="category" :value="category" />
        </el-select>
      </el-form-item>

      <el-form-item label="性质" prop="nature" :error="serverErrors.nature">
        <el-select
          v-model="form.nature"
          class="full-select"
          filterable
          allow-create
          default-first-option
          placeholder="选择建议性质，或输入自定义性质"
        >
          <el-option v-for="nature in NATURE_SUGGESTIONS" :key="nature" :label="nature" :value="nature" />
        </el-select>
      </el-form-item>

      <el-form-item label="值类型" prop="value_type" :error="serverErrors.value_type">
        <el-select v-model="form.value_type" class="full-select">
          <el-option
            v-for="option in VALUE_TYPE_OPTIONS"
            :key="option.value"
            :label="option.label"
            :value="option.value"
            :disabled="option.disabled"
          />
        </el-select>
      </el-form-item>
      <p class="field-note">
        「是否」类型手动录入暂停：等待 <code>value_bool</code> 接口支持；已有 Boolean
        待确认项仍可查看、按原值确认或排除。
      </p>

      <el-form-item
        label="值"
        :prop="showTextValue ? 'valueText' : form.value_type === 'number' ? 'valueNumber' : undefined"
        :error="serverError('value_text', 'value_number')"
      >
        <el-radio-group v-if="showBooleanInput" v-model="form.valueBool" disabled>
          <el-radio-button :value="true">是</el-radio-button>
          <el-radio-button :value="false">否</el-radio-button>
        </el-radio-group>
        <el-input
          v-else-if="showTextValue"
          v-model="form.valueText"
          :placeholder="valuePlaceholder"
        />
        <el-input v-else v-model="form.valueNumber" inputmode="decimal" placeholder="例如 4500" />
      </el-form-item>
      <p v-if="showBooleanInput" class="field-note">
        「是否」类型应使用二选一控件；当前 OpenAPI 创建与确认请求均未开放
        <code>value_bool</code>（C 类接口缺口），手动录入已暂停，当前不能保存新的 Boolean 信息项。
      </p>

      <el-form-item label="单位" prop="valueUnit" :error="serverErrors.value_unit">
        <el-input v-model="form.valueUnit" placeholder="可选，例如 元/月" />
      </el-form-item>

      <el-form-item label="适用条件" prop="conditionLabel" :error="serverErrors.condition_label">
        <el-input v-model="form.conditionLabel" placeholder="可选，例如 工作日、周末" />
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button :disabled="submitting" @click="requestCancel">取消</el-button>
      <el-button type="primary" class="rm-brand-btn" :loading="submitting" @click="submit">
        保存为待确认
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.form-alert {
  margin-bottom: 12px;
}

.form-hint {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.full-select {
  width: 100%;
}

.field-note {
  margin: -6px 0 12px;
  font-size: 11px;
  color: var(--rm-warning);
  line-height: 1.6;
}

.field-note code {
  font-size: 11px;
}
</style>
