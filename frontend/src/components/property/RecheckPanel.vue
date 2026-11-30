<script setup lang="ts">
/**
 * F12 待复核处置面板（D-104）
 *
 * 契约：POST /items/{iid}/recheck
 *   keep      → 回 confirmed，基线不变
 *   adopt     → 回 confirmed，更新基线
 *   uncertain → 保持 recheck，并开差异
 *   split     → 需接口负责人确认兄弟项语义，本批不提供
 *
 * 打开面板本身不改变任何状态；只有用户点击出口后才提交。
 */
import { computed } from "vue"
import StatusBadge from "../StatusBadge.vue"
import { formatRecheckSnapshot } from "../../utils/item-value"
import { ASSERTION_SOURCE_TYPE_TEXT } from "../../types/enums"
import type { ItemDetail, ItemValueInput } from "../../types/api"

const props = withDefaults(
  defineProps<{
    item: ItemDetail
    busy?: boolean
  }>(),
  { busy: false },
)

const emit = defineEmits<{
  (event: "resolve", payload: { outcome: "keep" | "adopt" | "uncertain"; value?: ItemValueInput }): void
}>()

const context = computed(() => props.item.recheck_context ?? null)
const hasContext = computed(() => context.value !== null)
const sourceLabel = computed(() => {
  const source = context.value?.source
  return source === undefined ? "" : ASSERTION_SOURCE_TYPE_TEXT[source.source_type]
})

function hasSnapshotValue(value: { value_text?: string | null; value_number?: number | null } | null | undefined): boolean {
  if (value === null || value === undefined) {
    return false
  }
  const text = value.value_text
  return (
    (text !== null && text !== undefined && text.trim() !== "") ||
    (value.value_number !== null && value.value_number !== undefined)
  )
}

const canAdopt = computed(() => hasSnapshotValue(context.value?.after))

function adoptNewValue(): void {
  const after = context.value?.after
  if (after === null || after === undefined || !canAdopt.value) {
    return
  }
  const payload: ItemValueInput = {
    value_text: after.value_text ?? null,
    value_number: after.value_number ?? null,
    value_unit: after.value_unit ?? null,
  }
  if (payload.value_number !== null && payload.value_number !== undefined) {
    payload.value_text = null
  }
  emit("resolve", { outcome: "adopt", value: payload })
}

function keepOriginal(): void {
  emit("resolve", { outcome: "keep" })
}

function markUncertain(): void {
  emit("resolve", { outcome: "uncertain" })
}
</script>

<template>
  <section class="recheck-panel" aria-label="待复核处置">
    <header class="recheck-head">
      <div>
        <h5 class="recheck-title">重新核对「{{ props.item.name }}」</h5>
        <p class="recheck-desc">
          打开面板不会改变状态；选择出口后才按契约处理。保留原值或采纳新值会回到已确认，标记不确定会保持待复核并开差异。
        </p>
      </div>
      <StatusBadge text="待复核" tone="warning" />
    </header>

    <p v-if="!hasContext" class="recheck-missing">缺少 recheck_context，无法展示来源修改前后内容。</p>
    <template v-else>
      <div class="recheck-grid">
        <div class="recheck-block">
          <p class="block-label">原确认值 / 基线</p>
          <p class="block-value">{{ formatRecheckSnapshot(context?.baseline) }}</p>
        </div>
        <div class="recheck-block">
          <p class="block-label">受影响来源</p>
          <p class="block-value">{{ sourceLabel === "" ? "未提供" : sourceLabel }}</p>
        </div>
        <div class="recheck-block">
          <p class="block-label">来源修改前</p>
          <p class="block-value">{{ formatRecheckSnapshot(context?.before) }}</p>
          <p v-if="context?.before.excerpt" class="block-excerpt">{{ context.before.excerpt }}</p>
        </div>
        <div class="recheck-block">
          <p class="block-label">来源修改后</p>
          <p class="block-value">{{ formatRecheckSnapshot(context?.after) }}</p>
          <p v-if="context?.after.excerpt" class="block-excerpt">{{ context.after.excerpt }}</p>
        </div>
      </div>

      <div class="recheck-actions">
        <el-button size="small" :disabled="props.busy" @click="keepOriginal">
          保留原值
        </el-button>
        <el-button
          size="small"
          type="primary"
          class="rm-brand-btn"
          :disabled="props.busy || !canAdopt"
          @click="adoptNewValue"
        >
          采纳新值
        </el-button>
        <el-button size="small" type="warning" plain :disabled="props.busy" @click="markUncertain">
          标记不确定
        </el-button>
        <span class="split-note">拆分信息将在后续批次提供。</span>
      </div>
    </template>
  </section>
</template>

<style scoped>
.recheck-panel {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid #fcd34d;
  border-radius: 4px;
  background: #fffdf5;
}

.recheck-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.recheck-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #92400e;
}

.recheck-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.recheck-missing {
  margin: 10px 0 0;
  font-size: 12px;
  color: #b91c1c;
}

.recheck-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
  margin-top: 12px;
}

.recheck-block {
  padding: 8px;
  border-radius: 4px;
  background: #ffffff;
  border: 1px solid #fde68a;
}

.block-label {
  margin: 0;
  font-size: 11px;
  color: #92400e;
}

.block-value {
  margin: 4px 0 0;
  font-size: 13px;
  font-weight: 600;
  color: #111827;
  overflow-wrap: anywhere;
}

.block-excerpt {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
  white-space: pre-wrap;
}

.recheck-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 12px;
}

.split-note {
  font-size: 11px;
  color: #9ca3af;
}
</style>
