<script setup lang="ts">
/**
 * F13 待确认候选卡
 *
 * 业务边界：
 *   - 只处理 confirm_status=pending 的信息项；
 *   - 确认/修改后确认/排除均交给父组件调用契约接口，本组件不直接请求；
 *   - 原始来源摘录通过 GET /items/{iid} 的 assertions 展示，用户修改值不覆盖摘录；
 *   - Boolean 候选可按原值确认（confirm 省略 value 时使用候选值，无需 value_bool）；
 *   - Boolean 的“修改后确认”需 confirm 请求体提供 value_bool，当前契约未开放，
 *     因此只开放原值确认，修改入口保持禁用（C 类接口缺口）。
 */
import { computed, ref } from "vue"
import EntryCard from "../EntryCard.vue"
import StatusBadge from "../StatusBadge.vue"
import SourceAssertions from "./SourceAssertions.vue"
import { formatItemValue } from "../../utils/item-value"
import { candidateConfirmBlockReason, itemHasCandidateValue } from "../../utils/items"
import {
  ITEM_SOURCE_STATUS_TEXT,
  ITEM_VALUE_TYPE_TEXT,
} from "../../types/enums"
import type { Item, ItemDetail, ItemValueInput } from "../../types/api"

const props = withDefaults(
  defineProps<{
    item: Item
    detail?: ItemDetail
    detailLoading?: boolean
    busy?: boolean
  }>(),
  {
    detail: undefined,
    detailLoading: false,
    busy: false,
  },
)

const emit = defineEmits<{
  (event: "confirm", payload: { value?: ItemValueInput }): void
  (event: "exclude"): void
  (event: "load-detail", itemId: string): void
  (event: "source"): void
}>()

const showDetail = ref(false)
const editing = ref(false)
const editText = ref("")
const editNumber = ref("")
const editUnit = ref("")
const editError = ref("")

const isBoolean = computed(() => props.item.value_type === "boolean")
const sourceInvalid = computed(() => props.item.source_status === "unavailable")
const valueMissing = computed(() => !itemHasCandidateValue(props.item))
/** 普通确认守卫：来源失效或候选值为空时不放行（修改后确认另行放行空值） */
const confirmBlockReason = computed(() => candidateConfirmBlockReason(props.item))
const sourceStatusText = computed(() => ITEM_SOURCE_STATUS_TEXT[props.item.source_status])
const sourceStatusTone = computed<"neutral" | "warning" | "danger">(() => {
  if (props.item.source_status === "unavailable") {
    return "danger"
  }
  if (props.item.source_status === "partial_deleted") {
    return "warning"
  }
  return "neutral"
})

function toggleDetail(): void {
  if (showDetail.value) {
    showDetail.value = false
    return
  }
  showDetail.value = true
  if (props.detail === undefined) {
    emit("load-detail", props.item.id)
  }
}

function startEdit(): void {
  if (isBoolean.value || sourceInvalid.value) {
    return
  }
  editing.value = true
  editError.value = ""
  editText.value = props.item.value_text ?? ""
  editNumber.value =
    props.item.value_number === null || props.item.value_number === undefined
      ? ""
      : String(props.item.value_number)
  editUnit.value = props.item.value_unit ?? ""
}

function cancelEdit(): void {
  editing.value = false
  editError.value = ""
}

function optionalUnit(): string | null {
  const unit = editUnit.value.trim()
  return unit === "" ? null : unit
}

function submitEdit(): void {
  if (props.busy || sourceInvalid.value) {
    return
  }
  if (props.item.value_type === "number") {
    const raw = editNumber.value.trim()
    const value = Number(raw)
    if (raw === "" || !Number.isFinite(value)) {
      editError.value = "请输入有效数值"
      return
    }
    emit("confirm", { value: { value_number: value, value_unit: optionalUnit() } })
    return
  }
  emit("confirm", { value: { value_text: editText.value, value_unit: optionalUnit() } })
}

function confirmOriginal(): void {
  if (props.busy || confirmBlockReason.value !== null) {
    return
  }
  emit("confirm", {})
}

function excludeItem(): void {
  if (props.busy) {
    return
  }
  emit("exclude")
}
</script>

<template>
  <EntryCard class="candidate-card">
    <template #title>
      <div class="candidate-title-row">
        <h4 class="candidate-name">{{ props.item.name }}</h4>
        <StatusBadge
          v-if="props.item.has_open_difference"
          text="存在待处理差异"
          tone="warning"
        />
        <StatusBadge
          v-if="props.item.source_status !== 'available'"
          :text="sourceStatusText"
          :tone="sourceStatusTone"
        />
      </div>
    </template>

    <template #actions>
      <el-button size="small" :disabled="props.busy" @click="toggleDetail">
        {{ showDetail ? "收起依据" : "查看依据" }}
      </el-button>
      <el-button size="small" text :disabled="props.busy" @click="emit('source')">
        来源与历史
      </el-button>
      <el-button
        size="small"
        type="primary"
        class="rm-brand-btn"
        :loading="props.busy"
        :disabled="confirmBlockReason !== null"
        @click="confirmOriginal"
      >
        确认
      </el-button>
      <el-button
        size="small"
        :disabled="props.busy || isBoolean || sourceInvalid"
        @click="startEdit"
      >
        修改后确认
      </el-button>
      <el-button size="small" type="danger" plain :disabled="props.busy" @click="excludeItem">
        排除
      </el-button>
    </template>

    <template #meta>
      <span>{{ props.item.category }}</span>
      <span>·</span>
      <span>{{ props.item.nature }}</span>
      <span>·</span>
      <span>值类型：{{ ITEM_VALUE_TYPE_TEXT[props.item.value_type] }}</span>
      <span>·</span>
      <span>来源 {{ props.item.assertion_count }} 条</span>
      <span>·</span>
      <span>版本 {{ props.item.version }}</span>
    </template>

    <div class="candidate-value">
      <span class="value-label">候选值</span>
      <span class="value-text">{{ formatItemValue(props.item) }}</span>
    </div>
    <p v-if="props.item.condition_label !== null && props.item.condition_label !== undefined" class="condition-text">
      适用条件：{{ props.item.condition_label }}
    </p>

    <p v-if="isBoolean" class="boolean-hint">
      该候选为 Boolean 类型，可按原值确认“是 / 否”。修改 Boolean 值需要 confirm 请求体提供
      <code>value_bool</code>，当前契约未开放，因此“修改后确认”暂不可用。
    </p>
    <p v-if="isBoolean && valueMissing" class="block-hint block-hint-warning">
      没有明确的是 / 否候选值，不能按原值确认。
    </p>

    <p v-if="sourceInvalid" class="block-hint block-hint-danger">
      原始来源已删除，候选值已清除；该信息项仍保留在待确认区，可查看依据或排除，但不能确认。
      如需恢复处理，请重新上传有效材料或手动录入新的信息项。
    </p>
    <p v-else-if="valueMissing && !isBoolean" class="block-hint block-hint-warning">
      {{ confirmBlockReason }}
    </p>

    <div v-if="showDetail" class="detail-block">
      <p v-if="props.detailLoading" class="detail-loading">正在加载原始来源…</p>
      <SourceAssertions
        v-else
        :assertions="props.detail?.assertions"
        empty-text="暂无可展示的来源摘录"
      />
      <p class="detail-note">原文摘录来自来源断言；用户修改后的值不会覆盖摘录。</p>
    </div>

    <div v-if="editing" class="edit-block">
      <p class="edit-title">修改后确认</p>
      <p v-if="editError !== ''" class="edit-error">{{ editError }}</p>
      <label class="edit-row">
        <span class="edit-label">新值</span>
        <el-input
          v-if="props.item.value_type === 'number'"
          v-model="editNumber"
          inputmode="decimal"
          placeholder="请输入数值"
        />
        <el-input v-else v-model="editText" placeholder="请输入候选值" />
      </label>
      <label class="edit-row">
        <span class="edit-label">单位</span>
        <el-input v-model="editUnit" placeholder="可选，例如 元/月" />
      </label>
      <div class="edit-actions">
        <el-button size="small" :disabled="props.busy" @click="cancelEdit">取消</el-button>
        <el-button
          size="small"
          type="primary"
          class="rm-brand-btn"
          :loading="props.busy"
          @click="submitEdit"
        >
          提交确认
        </el-button>
      </div>
    </div>

    <p class="pending-note">暂不处理：保持待确认，不提交任何变更。</p>
  </EntryCard>
</template>

<style scoped>
.candidate-card {
  height: 100%;
  box-sizing: border-box;
}

.candidate-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.candidate-name {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  overflow-wrap: anywhere;
}

.candidate-value {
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

.condition-text {
  margin: 6px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.boolean-hint {
  margin: 8px 0 0;
  padding: 6px 8px;
  border-radius: 4px;
  background: #fffbeb;
  color: #b45309;
  font-size: 12px;
  line-height: 1.6;
}

.boolean-hint code {
  font-size: 11px;
}

.block-hint {
  margin: 8px 0 0;
  padding: 6px 8px;
  border-radius: 4px;
  font-size: 12px;
  line-height: 1.6;
}

.block-hint-danger {
  background: #fef2f2;
  color: #b91c1c;
}

.block-hint-warning {
  background: #fffbeb;
  color: #b45309;
}

.detail-block {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed #e5e7eb;
}

.detail-loading {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
}

.detail-note {
  margin: 8px 0 0;
  font-size: 11px;
  color: #9ca3af;
}

.edit-block {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid #dbeafe;
  border-radius: 4px;
  background: #f8fbff;
}

.edit-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: #1d4ed8;
}

.edit-error {
  margin: 0 0 8px;
  font-size: 12px;
  color: #b91c1c;
}

.edit-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.edit-label {
  flex-shrink: 0;
  width: 36px;
  font-size: 12px;
  color: #4b5563;
}

.edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}

.pending-note {
  margin: 10px 0 0;
  font-size: 11px;
  color: #9ca3af;
}

@media (max-width: 768px) {
  .candidate-card :deep(.entry-actions) {
    width: 100%;
    flex-shrink: 1;
    justify-content: flex-start;
  }

  .edit-row {
    align-items: flex-start;
    flex-direction: column;
    gap: 4px;
  }

  .edit-label {
    width: auto;
  }
}
</style>
