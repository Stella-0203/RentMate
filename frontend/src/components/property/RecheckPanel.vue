<script setup lang="ts">
/**
 * F12 待复核处置面板（A6/D-104）
 *
 * 契约：POST /items/{iid}/recheck
 *   keep      → 回 confirmed，基线不变
 *   adopt     → 回 confirmed，更新基线（支持 text/number/boolean）
 *   split     → 提交原项与兄弟项，成功后两项均为 confirmed
 *   uncertain → 保持 recheck，并开差异
 *
 * 打开面板本身不改变任何状态；只有用户点击出口后才提交。
 * F14 普通差异 split 仍冻结，本组件不涉及差异接口。
 */
import { computed, reactive, ref } from "vue"
import StatusBadge from "../StatusBadge.vue"
import { formatRecheckSnapshot } from "../../utils/item-value"
import { ASSERTION_SOURCE_TYPE_TEXT } from "../../types/enums"
import type {
  ItemDetail,
  RecheckSplitPayload,
  RecheckSplitSideInput,
  RecheckValueInput,
} from "../../types/api"

const props = withDefaults(
  defineProps<{
    item: ItemDetail
    busy?: boolean
  }>(),
  { busy: false },
)

type RecheckOutcome = "keep" | "adopt" | "split" | "uncertain"

const emit = defineEmits<{
  (event: "resolve", payload: {
    outcome: RecheckOutcome
    value?: RecheckValueInput
    split?: RecheckSplitPayload
  }): void
}>()

const context = computed(() => props.item.recheck_context ?? null)
const hasContext = computed(() => context.value !== null)
const sourceLabel = computed(() => {
  const source = context.value?.source
  return source === undefined ? "" : ASSERTION_SOURCE_TYPE_TEXT[source.source_type]
})

function hasSnapshotValue(
  value: { value_text?: string | null; value_number?: number | null; value_bool?: boolean | null } | null | undefined,
): boolean {
  if (value === null || value === undefined) {
    return false
  }
  const text = value.value_text
  return (
    (text !== null && text !== undefined && text.trim() !== "") ||
    (value.value_number !== null && value.value_number !== undefined) ||
    (value.value_bool !== null && value.value_bool !== undefined)
  )
}

const canAdopt = computed(() => hasSnapshotValue(context.value?.after))

function adoptNewValue(): void {
  const after = context.value?.after
  if (after === null || after === undefined || !canAdopt.value) {
    return
  }
  const payload: RecheckValueInput = {
    value_text: after.value_text ?? null,
    value_number: after.value_number ?? null,
    value_bool: after.value_bool ?? null,
    value_unit: after.value_unit ?? null,
  }
  if (payload.value_number !== null && payload.value_number !== undefined) {
    payload.value_text = null
  } else if (
    payload.value_text !== null &&
    payload.value_text !== undefined &&
    payload.value_text.trim() !== ""
  ) {
    payload.value_number = null
  }
  emit("resolve", { outcome: "adopt", value: payload })
}

function keepOriginal(): void {
  emit("resolve", { outcome: "keep" })
}

function markUncertain(): void {
  emit("resolve", { outcome: "uncertain" })
}

/* ---------------------------------------------------------------------------
 * split：原项 + 兄弟项
 * ------------------------------------------------------------------------- */

interface SplitSideForm {
  name: string
  condition_label: string
  value_text: string
  value_number: string
  value_bool: boolean | null
  value_unit: string
}

const splitOpen = ref(false)
const splitError = ref("")
const splitOriginal = reactive<SplitSideForm>({
  name: "",
  condition_label: "",
  value_text: "",
  value_number: "",
  value_bool: null,
  value_unit: "",
})
const splitSibling = reactive<SplitSideForm>({
  name: "",
  condition_label: "",
  value_text: "",
  value_number: "",
  value_bool: null,
  value_unit: "",
})

function numberText(value: number | null | undefined): string {
  return value === null || value === undefined ? "" : String(value)
}

function openSplit(): void {
  const after = context.value?.after
  splitOriginal.name = props.item.name
  splitOriginal.condition_label = props.item.condition_label ?? ""
  splitOriginal.value_text = props.item.value_text ?? ""
  splitOriginal.value_number = numberText(props.item.value_number)
  splitOriginal.value_bool = props.item.value_bool ?? null
  splitOriginal.value_unit = props.item.value_unit ?? ""

  splitSibling.name = props.item.name
  splitSibling.condition_label = ""
  splitSibling.value_text = after?.value_text ?? ""
  splitSibling.value_number = numberText(after?.value_number)
  splitSibling.value_bool = after?.value_bool ?? props.item.value_bool ?? null
  splitSibling.value_unit = after?.value_unit ?? ""

  splitError.value = ""
  splitOpen.value = true
}

function toggleSplit(): void {
  if (splitOpen.value) {
    splitOpen.value = false
    return
  }
  openSplit()
}

function buildSide(form: SplitSideForm, includeName: boolean): RecheckSplitSideInput {
  const side: RecheckSplitSideInput = {
    condition_label: form.condition_label.trim(),
  }
  if (includeName) {
    side.name = form.name.trim() === "" ? null : form.name.trim()
  }
  if (props.item.value_type === "number") {
    const raw = form.value_number.trim()
    side.value_number = raw === "" ? null : Number(raw)
    side.value_text = null
    side.value_bool = null
  } else if (props.item.value_type === "boolean") {
    side.value_bool = form.value_bool
    side.value_text = null
    side.value_number = null
  } else {
    side.value_text = form.value_text === "" ? null : form.value_text
    side.value_number = null
    side.value_bool = null
  }
  side.value_unit = form.value_unit.trim() === "" ? null : form.value_unit.trim()
  return side
}

function validateSide(form: SplitSideForm, label: string): string | null {
  if (form.condition_label.trim() === "") {
    return `${label}的条件标签不能为空`
  }
  if (
    props.item.value_type === "number" &&
    form.value_number.trim() !== "" &&
    !Number.isFinite(Number(form.value_number.trim()))
  ) {
    return `${label}的数值无效`
  }
  return null
}

function submitSplit(): void {
  if (props.busy) {
    return
  }
  const error = validateSide(splitOriginal, "原项") ?? validateSide(splitSibling, "兄弟项")
  if (error !== null) {
    splitError.value = error
    return
  }
  splitError.value = ""
  emit("resolve", {
    outcome: "split",
    split: {
      original: buildSide(splitOriginal, false),
      sibling: buildSide(splitSibling, true),
    },
  })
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
        <el-button size="small" type="warning" plain :disabled="props.busy" @click="toggleSplit">
          {{ splitOpen ? "收起拆分" : "拆成多条件" }}
        </el-button>
        <span class="split-note">拆分需核对原项与兄弟项后提交。</span>
      </div>

      <section v-if="splitOpen" class="split-panel" aria-label="拆分条件">
        <p class="split-hint">
          请检查原项与兄弟项的条件和值；提交后两项都会成为已确认信息。
        </p>
        <p v-if="splitError !== ''" class="split-error">{{ splitError }}</p>

        <div class="split-grid">
          <div class="split-side">
            <h6 class="split-title">原项</h6>
            <label class="split-field">
              <span class="split-label">条件标签</span>
              <el-input
                v-model.trim="splitOriginal.condition_label"
                placeholder="例如：工作日"
                :disabled="props.busy"
              />
            </label>
            <template v-if="props.item.value_type === 'number'">
              <label class="split-field">
                <span class="split-label">数值</span>
                <el-input
                  v-model="splitOriginal.value_number"
                  inputmode="decimal"
                  placeholder="数值"
                  :disabled="props.busy"
                />
              </label>
              <label class="split-field">
                <span class="split-label">单位</span>
                <el-input v-model.trim="splitOriginal.value_unit" placeholder="可选" :disabled="props.busy" />
              </label>
            </template>
            <label v-else-if="props.item.value_type === 'boolean'" class="split-field">
              <span class="split-label">值</span>
              <el-radio-group v-model="splitOriginal.value_bool" :disabled="props.busy">
                <el-radio :value="true">是</el-radio>
                <el-radio :value="false">否</el-radio>
              </el-radio-group>
            </label>
            <template v-else>
              <label class="split-field">
                <span class="split-label">文本值</span>
                <el-input v-model="splitOriginal.value_text" placeholder="文本值" :disabled="props.busy" />
              </label>
              <label class="split-field">
                <span class="split-label">单位</span>
                <el-input v-model.trim="splitOriginal.value_unit" placeholder="可选" :disabled="props.busy" />
              </label>
            </template>
          </div>

          <div class="split-side">
            <h6 class="split-title">兄弟项</h6>
            <label class="split-field">
              <span class="split-label">名称</span>
              <el-input v-model.trim="splitSibling.name" placeholder="默认为原名称" :disabled="props.busy" />
            </label>
            <label class="split-field">
              <span class="split-label">条件标签</span>
              <el-input
                v-model.trim="splitSibling.condition_label"
                placeholder="例如：周末"
                :disabled="props.busy"
              />
            </label>
            <template v-if="props.item.value_type === 'number'">
              <label class="split-field">
                <span class="split-label">数值</span>
                <el-input
                  v-model="splitSibling.value_number"
                  inputmode="decimal"
                  placeholder="数值"
                  :disabled="props.busy"
                />
              </label>
              <label class="split-field">
                <span class="split-label">单位</span>
                <el-input v-model.trim="splitSibling.value_unit" placeholder="可选" :disabled="props.busy" />
              </label>
            </template>
            <label v-else-if="props.item.value_type === 'boolean'" class="split-field">
              <span class="split-label">值</span>
              <el-radio-group v-model="splitSibling.value_bool" :disabled="props.busy">
                <el-radio :value="true">是</el-radio>
                <el-radio :value="false">否</el-radio>
              </el-radio-group>
            </label>
            <template v-else>
              <label class="split-field">
                <span class="split-label">文本值</span>
                <el-input v-model="splitSibling.value_text" placeholder="文本值" :disabled="props.busy" />
              </label>
              <label class="split-field">
                <span class="split-label">单位</span>
                <el-input v-model.trim="splitSibling.value_unit" placeholder="可选" :disabled="props.busy" />
              </label>
            </template>
          </div>
        </div>

        <div class="split-actions">
          <el-button size="small" :disabled="props.busy" @click="splitOpen = false">取消拆分</el-button>
          <el-button
            size="small"
            type="primary"
            class="rm-brand-btn"
            :disabled="props.busy"
            @click="submitSplit"
          >
            提交拆分并确认
          </el-button>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
.recheck-panel {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid #fcd34d;
  border-radius: var(--rm-radius);
  background: var(--rm-warning-soft);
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
  color: var(--rm-warning);
}

.recheck-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.recheck-missing {
  margin: 10px 0 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.recheck-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
  margin-top: 12px;
}

.recheck-block {
  padding: 8px;
  border-radius: var(--rm-radius);
  background: #ffffff;
  border: 1px solid #fde68a;
}

.block-label {
  margin: 0;
  font-size: 11px;
  color: var(--rm-warning);
}

.block-value {
  margin: 4px 0 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.block-excerpt {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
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
  color: var(--rm-text-muted);
}

.split-panel {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid #fcd34d;
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.split-hint {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.split-error {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.split-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
  margin-top: 10px;
}

.split-side {
  padding: 10px;
  border: 1px solid #fde68a;
  border-radius: var(--rm-radius);
  background: var(--rm-warning-soft);
}

.split-title {
  margin: 0 0 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--rm-warning);
}

.split-field {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.split-field:last-child {
  margin-bottom: 0;
}

.split-label {
  flex-shrink: 0;
  width: 56px;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.split-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}

@media (max-width: 768px) {
  .recheck-head {
    flex-direction: column;
  }

  .split-field {
    align-items: flex-start;
    flex-direction: column;
    gap: 4px;
  }

  .split-label {
    width: auto;
  }

  .split-actions {
    justify-content: flex-start;
  }
}
</style>
