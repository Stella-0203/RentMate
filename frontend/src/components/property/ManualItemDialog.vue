<script setup lang="ts">
/**
 * F16 手动录入信息项（弹窗）
 *
 * 契约：POST /properties/{pid}/items（ITEM-02）
 *   - 必填 name/category/nature/value_type；值只开放 value_text/value_number/value_unit；
 *   - 创建结果一律为 pending，必须回到待确认区经 F13 确认后才进入有效档案；
 *   - 不发送 item_code：F16 方案字段表未包含该输入项；
 *   - boolean 手动录入暂停，等待 value_bool 契约补齐；现有 Boolean 待确认项仍可在档案中处理。
 *
 * 易用性改造：
 *   - 用户只填「信息名称」「具体内容」「补充说明」；
 *   - 类别、性质、值类型、单位按名称和内容自动推断，高级设置里才允许覆盖；
 *   - 提交时仍映射到原契约字段，不新增字段、不改变 pending 业务语义。
 */
import { computed, nextTick, reactive, ref, watch } from "vue"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isValidationError } from "../../utils/errors"
import { applyServerFieldErrors, clearFieldErrors } from "../../utils/form-errors"
import { confirmAction } from "../../utils/confirm"
import type { Item, ManualItemCreateInput } from "../../types/api"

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

type ItemTypeOverride = "" | "text" | "number"

interface ItemPreset {
  key: string
  label: string
  name: string
  category: string
  nature: string
  valueType: "text" | "number"
  unit: string
  placeholder: string
}

/** 常见信息模板：一键带出名称、归类、性质与单位；内容仍由用户填写 */
const ITEM_PRESETS: readonly ItemPreset[] = [
  {
    key: "rent",
    label: "租金",
    name: "租金",
    category: "租金与费用",
    nature: "费用信息",
    valueType: "number",
    unit: "元/月",
    placeholder: "例如 7800",
  },
  {
    key: "deposit",
    label: "押金",
    name: "押金",
    category: "租金与费用",
    nature: "费用信息",
    valueType: "number",
    unit: "元",
    placeholder: "例如 15600",
  },
  {
    key: "payment",
    label: "付款方式",
    name: "付款方式",
    category: "租金与费用",
    nature: "条件约定",
    valueType: "text",
    unit: "",
    placeholder: "例如 押二付一",
  },
  {
    key: "movein",
    label: "入住时间",
    name: "入住时间",
    category: "租赁条件",
    nature: "条件约定",
    valueType: "text",
    unit: "",
    placeholder: "例如 2026-12-20",
  },
  {
    key: "pet",
    label: "是否可养宠物",
    name: "是否可养宠物",
    category: "租赁条件",
    nature: "条件约定",
    valueType: "text",
    unit: "",
    placeholder: "例如 可以养猫",
  },
  {
    key: "orientation",
    label: "朝向",
    name: "朝向",
    category: "房屋基本情况",
    nature: "客观属性",
    valueType: "text",
    unit: "",
    placeholder: "例如 南",
  },
  {
    key: "layout",
    label: "户型",
    name: "户型",
    category: "房屋基本情况",
    nature: "客观属性",
    valueType: "text",
    unit: "",
    placeholder: "例如 两房一厅",
  },
  {
    key: "area",
    label: "面积",
    name: "面积",
    category: "房屋基本情况",
    nature: "客观属性",
    valueType: "number",
    unit: "㎡",
    placeholder: "例如 89",
  },
  {
    key: "floor",
    label: "楼层",
    name: "楼层",
    category: "房屋基本情况",
    nature: "客观属性",
    valueType: "text",
    unit: "",
    placeholder: "例如 18/32 层",
  },
  {
    key: "commute",
    label: "通勤时间",
    name: "通勤时间",
    category: "位置与交通",
    nature: "客观属性",
    valueType: "number",
    unit: "分钟",
    placeholder: "例如 22",
  },
  {
    key: "property-fee",
    label: "物业费",
    name: "物业费",
    category: "租金与费用",
    nature: "费用信息",
    valueType: "text",
    unit: "",
    placeholder: "例如 房东承担",
  },
]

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

const FIELD_LABELS: Record<string, string> = {
  name: "信息名称",
  category: "信息类别",
  nature: "信息性质",
  value_type: "内容形式",
  value_text: "具体内容",
  value_number: "具体内容",
  value_unit: "单位",
  condition_label: "补充说明",
}

const formRef = ref<FormInstance>()
const form = reactive({
  name: "",
  content: "",
  note: "",
  categoryOverride: "",
  natureOverride: "",
  valueTypeOverride: "" as ItemTypeOverride,
  unitOverride: "",
})
const serverErrors = reactive<Record<string, string>>({})
const submitError = ref<string | null>(null)
const submitting = ref(false)
const baseline = ref("")
const advancedOpen = ref(false)

const rules: FormRules = {
  name: [{ required: true, message: "请填写信息名称", trigger: "blur" }],
}

const categoryOptions = computed(() => {
  const values = new Set<string>([...DEFAULT_CATEGORIES, ...props.categorySuggestions])
  return Array.from(values).sort((left, right) => left.localeCompare(right, "zh-Hans-CN"))
})

/** 名称 → 类别（自然语言规则，仅用于减少填写；高级设置可覆盖） */
function inferCategory(name: string): string {
  if (/租金|押金|付款|物业费|水电|燃气|网络费/.test(name)) {
    return "租金与费用"
  }
  if (/入住|租期|宠物|养猫|养狗|维修|退租|转租/.test(name)) {
    return "租赁条件"
  }
  if (/通勤|地铁|公交|交通|距离/.test(name)) {
    return "位置与交通"
  }
  if (/朝向|户型|面积|楼层|采光|装修|家电|家具|电梯/.test(name)) {
    return "房屋基本情况"
  }
  if (/噪音|环境|配套|小区|绿化|治安/.test(name)) {
    return "居住环境"
  }
  return "其他"
}

/** 名称 → 性质（自由字符串，不设闭集限制） */
function inferNature(name: string): string {
  if (/租金|押金|付款|物业费|水电|燃气|网络费|费用/.test(name)) {
    return "费用信息"
  }
  if (/入住|租期|宠物|养猫|养狗|维修|退租|转租|可否|是否|允许/.test(name)) {
    return "条件约定"
  }
  if (/评价|感受|印象/.test(name)) {
    return "用户评价"
  }
  if (/观察|发现|看到/.test(name)) {
    return "用户观察"
  }
  return "客观属性"
}

/** 名称 → 单位（能自动确定的不再让用户填写） */
function inferUnit(name: string): string {
  if (/租金|房租/.test(name)) {
    return "元/月"
  }
  if (/押金/.test(name)) {
    return "元"
  }
  if (/面积/.test(name)) {
    return "㎡"
  }
  if (/通勤|时间|分钟/.test(name)) {
    return "分钟"
  }
  return ""
}

function isNumericContent(raw: string): boolean {
  const text = raw.trim().replace(/,/g, "")
  return text !== "" && Number.isFinite(Number(text))
}

const effectiveCategory = computed<string>(
  () => form.categoryOverride || inferCategory(form.name) || "其他",
)
const effectiveNature = computed<string>(
  () => form.natureOverride || inferNature(form.name) || "客观属性",
)
const effectiveValueType = computed<"text" | "number">(() => {
  if (form.valueTypeOverride !== "") {
    return form.valueTypeOverride
  }
  return isNumericContent(form.content) ? "number" : "text"
})
const effectiveUnit = computed<string>(() => {
  if (form.unitOverride !== "") {
    return form.unitOverride
  }
  return effectiveValueType.value === "number" ? inferUnit(form.name) : ""
})

const valuePlaceholder = computed<string>(() => {
  const preset = ITEM_PRESETS.find((item) => item.name === form.name)
  if (preset !== undefined) {
    return preset.placeholder
  }
  if (effectiveValueType.value === "number") {
    return "例如 4500"
  }
  return "例如 房东承担物业费"
})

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
  form.content = ""
  form.note = ""
  form.categoryOverride = ""
  form.natureOverride = ""
  form.valueTypeOverride = ""
  form.unitOverride = ""
  advancedOpen.value = false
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

function applyPreset(preset: ItemPreset): void {
  form.name = preset.name
  form.content = ""
  form.categoryOverride = preset.category
  form.natureOverride = preset.nature
  form.valueTypeOverride = ""
  form.unitOverride = preset.unit
  submitError.value = null
  clearFieldErrors(serverErrors)
}

function onAdvancedToggle(event: Event): void {
  const target = event.target
  if (target instanceof HTMLDetailsElement) {
    advancedOpen.value = target.open
  }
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
    message: "放弃本次填写？未保存的内容将丢失。",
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
    message: "放弃本次填写？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      closeDialog()
    }
  })
}

function buildBody(): ManualItemCreateInput | null {
  const valueType = effectiveValueType.value
  const rawContent = form.content.trim()
  if (rawContent === "") {
    serverErrors.value_text = "请填写具体内容"
    return null
  }
  let valueNumber: number | null = null
  if (valueType === "number") {
    const normalized = rawContent.replace(/,/g, "")
    if (!Number.isFinite(Number(normalized))) {
      serverErrors.value_number = "这里看起来不是数字；如果要填写文字，请在高级设置里把内容形式改为“文字说明”"
      return null
    }
    valueNumber = Number(normalized)
  }
  return {
    name: form.name.trim(),
    category: effectiveCategory.value,
    nature: effectiveNature.value,
    value_type: valueType,
    value_text: valueType === "number" ? null : rawContent,
    value_number: valueNumber,
    value_unit: effectiveUnit.value.trim() === "" ? null : effectiveUnit.value.trim(),
    condition_label: form.note.trim() === "" ? null : form.note.trim(),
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
  if (form.name.trim() === "") {
    serverErrors.name = "请填写信息名称"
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
      submitError.value = "保存响应为空，请重试"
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
    title="添加房源信息"
    :width="'min(94vw, 560px)'"
    :top="'5vh'"
    :before-close="onBeforeClose"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-alert v-if="submitError !== null" type="error" :title="submitError" show-icon class="form-alert" />
    <p class="form-hint">
      只填“信息名称”和“具体内容”就能保存。保存后进入「待确认」，确认后才会计入有效档案。
    </p>

    <div class="preset-block">
      <p class="preset-label">常见信息，点一下带出名称和单位：</p>
      <div class="preset-row">
        <button
          v-for="preset in ITEM_PRESETS"
          :key="preset.key"
          type="button"
          class="preset-chip"
          :class="{ 'preset-chip-active': form.name === preset.name }"
          @click="applyPreset(preset)"
        >
          {{ preset.label }}
        </button>
      </div>
    </div>

    <el-form ref="formRef" :model="form" :rules="rules" label-position="top">
      <el-form-item label="信息名称" prop="name" :error="serverErrors.name">
        <el-input v-model.trim="form.name" maxlength="120" placeholder="例如：租金、朝向、是否可养猫" />
        <p class="field-note">写你以后能一眼看懂的名称，不用使用系统字段。</p>
      </el-form-item>

      <el-form-item
        label="具体内容"
        :error="serverError('value_text', 'value_number')"
      >
        <div v-if="effectiveValueType === 'number'" class="value-row">
          <el-input
            v-model="form.content"
            class="value-input"
            inputmode="decimal"
            :placeholder="valuePlaceholder"
          />
          <span v-if="effectiveUnit" class="unit-suffix">{{ effectiveUnit }}</span>
        </div>
        <el-input
          v-else
          v-model="form.content"
          type="textarea"
          :rows="2"
          maxlength="500"
          show-word-limit
          :placeholder="valuePlaceholder"
        />
        <p class="field-note">
          直接写实际情况，例如“7800”“押二付一”“房东承担物业费”；单位会自动带出。
        </p>
      </el-form-item>

      <el-form-item label="补充说明（选填）" prop="note" :error="serverErrors.condition_label">
        <el-input
          v-model="form.note"
          maxlength="200"
          placeholder="例如：仅在周末适用；或补充这句话的背景"
        />
        <p class="field-note">
          如果这条信息只在特定情况下成立（例如“工作日”“周末”），可以写在这里。
        </p>
      </el-form-item>

      <div class="save-preview">
        将保存为：{{ effectiveCategory }} · {{ effectiveNature }} ·
        {{ effectiveValueType === "number" ? "数值" : "文字" }}
        <template v-if="effectiveUnit"> · {{ effectiveUnit }}</template>
      </div>

      <details class="advanced-settings" :open="advancedOpen" @toggle="onAdvancedToggle">
        <summary>高级设置（一般不用改）</summary>
        <div class="advanced-body">
          <el-form-item label="内容形式">
            <el-radio-group v-model="form.valueTypeOverride">
              <el-radio value="">自动判断</el-radio>
              <el-radio value="text">文字说明</el-radio>
              <el-radio value="number">数值</el-radio>
            </el-radio-group>
          </el-form-item>

          <el-form-item label="信息类别">
            <el-select
              v-model="form.categoryOverride"
              class="full-select"
              filterable
              allow-create
              clearable
              :placeholder="`自动：${effectiveCategory}`"
            >
              <el-option v-for="category in categoryOptions" :key="category" :label="category" :value="category" />
            </el-select>
          </el-form-item>

          <el-form-item label="信息性质">
            <el-select
              v-model="form.natureOverride"
              class="full-select"
              filterable
              allow-create
              clearable
              :placeholder="`自动：${effectiveNature}`"
            >
              <el-option v-for="nature in NATURE_SUGGESTIONS" :key="nature" :label="nature" :value="nature" />
            </el-select>
          </el-form-item>

          <el-form-item label="单位">
            <el-input
              v-model.trim="form.unitOverride"
              maxlength="16"
              :placeholder="`自动：${inferUnit(form.name) || '无单位'}`"
            />
          </el-form-item>

          <p class="field-note">
            这些设置只影响这条信息在档案里的归类和比较时的显示，不会改变你填写的内容。
          </p>
        </div>
      </details>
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
  margin: 2px 0 0;
  font-size: 11.5px;
  color: var(--rm-text-muted);
  line-height: 1.6;
}

.preset-block {
  margin-bottom: 14px;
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

.value-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}

.value-input {
  flex: 1;
  min-width: 140px;
}

.unit-suffix {
  flex-shrink: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
  white-space: nowrap;
}

.save-preview {
  margin: 2px 0 10px;
  padding: 8px 10px;
  border-radius: var(--rm-radius);
  background: var(--rm-primary-soft);
  color: var(--rm-primary-strong);
  font-size: 12px;
  line-height: 1.6;
}

.advanced-settings {
  margin-top: 4px;
  border-top: 1px dashed var(--rm-border);
  padding-top: 10px;
}

.advanced-settings summary {
  cursor: pointer;
  font-size: 12.5px;
  color: var(--rm-text-secondary);
  user-select: none;
}

.advanced-body {
  padding-top: 10px;
}

@media (max-width: 480px) {
  .value-row {
    flex-wrap: wrap;
  }

  .unit-suffix {
    width: 100%;
  }
}
</style>
