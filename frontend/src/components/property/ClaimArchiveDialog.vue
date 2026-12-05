<script setup lang="ts">
/**
 * 提取条目入档对话框（最新 M07-C archive 契约）
 *
 * 契约：POST /claims/{clid}/dispose
 *   - archive 必须且只能指定 target_item_id 或 new_item；
 *   - value 为明确类型化值：text/number/boolean 三选一，单位可选；
 *   - 目标信息项已确认且值不同时，服务端返回 409 confirm_replace_required，
 *     用户确认后以 confirm_replace=true + expected_item_version 重发。
 *
 * 边界：客户端不做语义匹配、不自动选择档案项；目标/新项元数据均由用户选择或填写。
 */
import { computed, reactive, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest, ApiClientError } from "../../api/client"
import { describeApiError, isConflictError, isNotFoundError, isValidationError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { fetchAllPages } from "../../utils/paging"
import { formatItemValue } from "../../utils/item-value"
import { ITEM_CONFIRM_STATUS_TEXT } from "../../types/enums"
import type {
  Claim,
  ClaimArchiveDisposeInput,
  ArchiveNewItemInput,
  ArchiveValueInput,
  Item,
  ItemValueType,
} from "../../types/api"

const props = defineProps<{
  modelValue: boolean
  claim: Claim | null
  pid: string
  /** 当前条目编辑后的内容（作为默认文本值，不替代用户确认） */
  draftContent?: string
}>()

const emit = defineEmits<{
  (event: "update:modelValue", value: boolean): void
  (event: "archived", claim: Claim): void
}>()

type ArchiveMode = "new" | "existing"

interface ConfirmReplaceDetails {
  reason: "confirm_replace_required"
  item_id: string
  item_version: number
  current_value: ArchiveValueInput
  proposed_value: ArchiveValueInput
}

const mode = ref<ArchiveMode>("new")
const items = ref<Item[]>([])
const itemsLoading = ref(false)
const itemsError = ref<string | null>(null)
const itemsLoaded = ref(false)

const selectedItemId = ref("")

const form = reactive({
  name: "",
  category: "",
  nature: "",
  valueType: "text" as ItemValueType,
  itemCode: "",
  conditionLabel: "",
  unit: "",
  text: "",
  number: "",
  bool: null as boolean | null,
})

const submitting = ref(false)
const submitError = ref<string | null>(null)

let loadSeq = 0

const selectedItem = computed(() => items.value.find((item) => item.id === selectedItemId.value) ?? null)

const effectiveValueType = computed<ItemValueType>(() =>
  mode.value === "existing" ? selectedItem.value?.value_type ?? "text" : form.valueType,
)

const valueSummary = computed(() => {
  if (mode.value === "existing" && selectedItem.value !== null) {
    return `${formatItemValue(selectedItem.value)}（v${selectedItem.value.version}）`
  }
  return ""
})

function claimText(claim: Claim | null): string {
  const content = claim?.content?.trim() ?? ""
  return content !== "" ? content : claim?.excerpt?.trim() ?? ""
}

function shortText(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max)}…` : text
}

function effectiveContent(claim: Claim): string {
  const draft = props.draftContent?.trim() ?? ""
  return draft !== "" ? draft : claimText(claim)
}

function resetForm(): void {
  const claim = props.claim
  const content = props.draftContent?.trim() || claimText(claim)
  mode.value = "new"
  selectedItemId.value = ""
  form.name = shortText(claim?.target_item_name?.trim() || content || "沟通事项", 120)
  form.category = claim?.source_kind === "viewing_observation" ? "看房观察" : "沟通事项"
  form.nature =
    claim?.claim_type === "condition"
      ? "条件约定"
      : claim?.claim_type === "commitment"
        ? "承诺事项"
        : "待确认事项"
  form.valueType = "text"
  form.itemCode = claim?.target_item_code ?? ""
  form.conditionLabel = claim?.condition_label ?? ""
  form.unit = ""
  form.text = content
  form.number = ""
  form.bool = null
  submitError.value = null
}

async function loadItems(): Promise<void> {
  if (props.pid === "") {
    itemsError.value = "缺少房源标识，无法加载档案信息"
    return
  }
  loadSeq += 1
  const seq = loadSeq
  itemsLoading.value = true
  itemsError.value = null
  try {
    const list = await fetchAllPages<Item>(
      `/properties/${props.pid}/items`,
      () => seq === loadSeq,
    )
    if (list === null || seq !== loadSeq) {
      return
    }
    items.value = list
    itemsLoaded.value = true
  } catch (err) {
    if (seq === loadSeq) {
      itemsError.value = describeApiError(err)
    }
  } finally {
    if (seq === loadSeq) {
      itemsLoading.value = false
    }
  }
}

function openDialog(): void {
  resetForm()
  if (!itemsLoaded.value && !itemsLoading.value) {
    void loadItems()
  }
}

function onModeChange(): void {
  submitError.value = null
  if (mode.value === "existing" && selectedItem.value !== null) {
    applySelectedValue(selectedItem.value)
  }
}

function applySelectedValue(item: Item): void {
  form.unit = item.value_unit ?? ""
  form.text = claimText(props.claim)
  form.number = ""
  form.bool = null
  if (item.value_type === "text" || item.value_type === "enum") {
    form.text = claimText(props.claim) || item.value_text || ""
  } else if (item.value_type === "number") {
    form.number = ""
  } else {
    form.bool = null
  }
}

function onSelectedItemChange(value: string): void {
  selectedItemId.value = value
  submitError.value = null
  const item = items.value.find((candidate) => candidate.id === value)
  if (item !== undefined) {
    applySelectedValue(item)
  }
}

function itemLabel(item: Item): string {
  const status = ITEM_CONFIRM_STATUS_TEXT[item.confirm_status]
  return `${item.name} · ${formatItemValue(item)} · ${status}`
}

function buildValue(): ArchiveValueInput | null {
  const valueType = effectiveValueType.value
  const unit = form.unit.trim() === "" ? null : form.unit.trim()
  if (valueType === "number") {
    const raw = form.number.trim()
    if (raw === "" || !Number.isFinite(Number(raw))) {
      submitError.value = "请输入有效数值"
      return null
    }
    return { value_number: Number(raw), value_unit: unit }
  }
  if (valueType === "boolean") {
    if (form.bool === null) {
      submitError.value = "请选择是否"
      return null
    }
    return { value_bool: form.bool, value_unit: unit }
  }
  const text = form.text.trim()
  if (text === "") {
    submitError.value = "请填写文本值"
    return null
  }
  return { value_text: text, value_unit: unit }
}

function buildNewItem(): ArchiveNewItemInput | null {
  const name = form.name.trim()
  const category = form.category.trim()
  const nature = form.nature.trim()
  if (name === "" || category === "" || nature === "") {
    submitError.value = "请填写新信息项的名称、类别与性质"
    return null
  }
  return {
    item_code: form.itemCode.trim() === "" ? null : form.itemCode.trim(),
    name,
    category,
    nature,
    value_type: form.valueType,
    unit: form.unit.trim() === "" ? null : form.unit.trim(),
    condition_label: form.conditionLabel.trim() === "" ? null : form.conditionLabel.trim(),
  }
}

function readConfirmReplaceDetails(error: unknown): ConfirmReplaceDetails | null {
  if (!isConflictError(error) || !(error instanceof ApiClientError)) {
    return null
  }
  const details = error.payload.details
  if (details === null || typeof details !== "object" || Array.isArray(details)) {
    return null
  }
  const record = details as Record<string, unknown>
  if (record.reason !== "confirm_replace_required") {
    return null
  }
  const itemId = typeof record.item_id === "string" ? record.item_id : ""
  const itemVersion = typeof record.item_version === "number" ? record.item_version : 0
  const current = isArchiveValue(record.current_value) ? record.current_value : null
  const proposed = isArchiveValue(record.proposed_value) ? record.proposed_value : null
  if (itemId === "" || itemVersion < 1 || current === null || proposed === null) {
    return null
  }
  return {
    reason: "confirm_replace_required",
    item_id: itemId,
    item_version: itemVersion,
    current_value: current,
    proposed_value: proposed,
  }
}

function isArchiveValue(value: unknown): value is ArchiveValueInput {
  return value !== null && typeof value === "object" && !Array.isArray(value)
}

function valueText(value: ArchiveValueInput): string {
  if (value.value_text !== null && value.value_text !== undefined) {
    return value.value_text
  }
  if (value.value_number !== null && value.value_number !== undefined) {
    return `${value.value_number}${value.value_unit ? ` ${value.value_unit}` : ""}`
  }
  if (value.value_bool !== null && value.value_bool !== undefined) {
    return value.value_bool ? "是" : "否"
  }
  return "—"
}

async function submitArchive(confirmReplace = false, expectedVersion?: number): Promise<void> {
  const claim = props.claim
  if (claim === null || submitting.value) {
    return
  }
  const value = buildValue()
  if (value === null) {
    return
  }
  const body: ClaimArchiveDisposeInput = {
    action: "archive",
    content: effectiveContent(claim),
    value,
    confirm_replace: confirmReplace,
  }
  if (mode.value === "existing") {
    const item = selectedItem.value
    if (item === null) {
      submitError.value = "请选择要写入的档案信息项"
      return
    }
    body.target_item_id = item.id
    body.expected_item_version = expectedVersion ?? item.version
  } else {
    const newItem = buildNewItem()
    if (newItem === null) {
      return
    }
    body.new_item = newItem
  }

  submitting.value = true
  submitError.value = null
  try {
    const response = await apiRequest<Claim>({
      method: "POST",
      path: `/claims/${claim.id}/dispose`,
      body,
    })
    if (response.body === null) {
      submitError.value = "入档响应为空，请重试"
      return
    }
    ElMessage.success("已写入档案，条目原始摘录保留")
    emit("archived", response.body)
    emit("update:modelValue", false)
  } catch (error) {
    const details = readConfirmReplaceDetails(error)
    if (details !== null && !confirmReplace) {
      const confirmed = await confirmAction({
        title: "目标信息项已确认且值不同",
        message:
          `当前值：${valueText(details.current_value)}\n` +
          `拟写入值：${valueText(details.proposed_value)}\n` +
          "确认后将以新值替换该已确认信息项，原值进入历史记录。",
        confirmText: "确认替换",
        cancelText: "取消",
      })
      if (confirmed) {
        // 允许递归重发：外层的 submitting 仍为 true，先释放再由下一轮重新加锁。
        submitting.value = false
        await submitArchive(true, details.item_version)
        return
      }
      submitError.value = "已取消替换；未写入档案。"
    } else if (isNotFoundError(error)) {
      submitError.value = "条目或目标信息项不存在，请刷新后重试。"
    } else if (isValidationError(error)) {
      submitError.value = describeApiError(error)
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
      openDialog()
    }
  },
  { immediate: true },
)

watch(
  () => props.claim?.id,
  () => {
    if (props.modelValue) {
      resetForm()
    }
  },
)
</script>

<template>
  <el-dialog
    :model-value="props.modelValue"
    title="写入档案"
    :width="'min(94vw, 620px)'"
    :top="'5vh'"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="archive-dialog">
      <el-alert
        v-if="props.claim !== null"
        type="info"
        :closable="false"
        show-icon
        title="写入档案会记录明确值，不代表承诺已履行或事实已核实；原始摘录仍保留。"
      />
      <p v-if="props.claim !== null" class="claim-preview">
        条目：{{ claimText(props.claim) }}
      </p>

      <el-radio-group v-model="mode" :disabled="submitting" @change="onModeChange">
        <el-radio-button value="new">新建信息项</el-radio-button>
        <el-radio-button value="existing">关联已有信息项</el-radio-button>
      </el-radio-group>

      <template v-if="mode === 'existing'">
        <p v-if="itemsLoading" class="state-loading">正在加载档案信息项…</p>
        <el-alert
          v-else-if="itemsError !== null"
          type="error"
          :title="itemsError"
          :closable="false"
          show-icon
        />
        <template v-else>
          <label class="form-label">目标信息项</label>
          <el-select
            :model-value="selectedItemId"
            filterable
            class="full-select"
            placeholder="选择本房源档案中的信息项"
            @update:model-value="onSelectedItemChange"
          >
            <el-option
              v-for="item in items"
              :key="item.id"
              :value="item.id"
              :label="itemLabel(item)"
            />
          </el-select>
          <p v-if="selectedItem !== null" class="current-value">
            当前值：{{ valueSummary }}
          </p>
        </template>
      </template>

      <template v-else>
        <div class="form-grid">
          <label class="form-label">名称</label>
          <el-input v-model="form.name" maxlength="120" show-word-limit />
          <label class="form-label">类别</label>
          <el-input v-model="form.category" maxlength="32" show-word-limit />
          <label class="form-label">性质</label>
          <el-input v-model="form.nature" maxlength="32" show-word-limit />
          <label class="form-label">值类型</label>
          <el-select v-model="form.valueType" class="full-select" :disabled="submitting">
            <el-option value="text" label="文本" />
            <el-option value="number" label="数值" />
            <el-option value="boolean" label="是否" />
            <el-option value="enum" label="枚举（文本）" />
          </el-select>
          <label class="form-label">适用条件</label>
          <el-input v-model="form.conditionLabel" maxlength="200" placeholder="可选" />
          <label class="form-label">item_code</label>
          <el-input v-model="form.itemCode" maxlength="64" placeholder="可选，开放目录代码" />
        </div>
      </template>

      <div class="value-block">
        <label class="form-label">写入值</label>
        <el-input
          v-if="effectiveValueType === 'text' || effectiveValueType === 'enum'"
          v-model="form.text"
          type="textarea"
          :rows="3"
          maxlength="20000"
          show-word-limit
        />
        <el-input
          v-else-if="effectiveValueType === 'number'"
          v-model="form.number"
          placeholder="请输入数值"
        />
        <el-radio-group v-else v-model="form.bool">
          <el-radio :value="true">是</el-radio>
          <el-radio :value="false">否</el-radio>
        </el-radio-group>
        <el-input v-model="form.unit" maxlength="16" placeholder="单位（可选），如 元/月" />
      </div>

      <p v-if="submitError !== null" class="field-error">{{ submitError }}</p>
    </div>

    <template #footer>
      <el-button :disabled="submitting" @click="emit('update:modelValue', false)">取消</el-button>
      <el-button
        type="primary"
        class="rm-brand-btn"
        :loading="submitting"
        @click="submitArchive(false)"
      >
        写入档案
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.archive-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.claim-preview {
  margin: 0;
  font-size: 12.5px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.form-grid {
  display: grid;
  grid-template-columns: 76px minmax(0, 1fr);
  gap: 8px 10px;
  align-items: center;
}

.form-label {
  font-size: 12.5px;
  color: var(--rm-text-secondary);
}

.full-select {
  width: 100%;
}

.value-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 4px;
  border-top: 1px dashed var(--rm-border);
}

.current-value {
  margin: 0;
  font-size: 12.5px;
  color: var(--rm-text);
}

.state-loading {
  margin: 0;
  font-size: 12.5px;
  color: var(--rm-text-secondary);
}

.field-error {
  margin: 0;
  color: #b42318;
  font-size: 12.5px;
}

@media (max-width: 768px) {
  .form-grid {
    grid-template-columns: 1fr;
  }
}
</style>
