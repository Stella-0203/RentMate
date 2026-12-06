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
 * 易用性改造：
 *   - 先展示 AI 整理结果，再让用户选择“新建一条档案信息 / 关联已有档案信息”；
 *   - 自动按名称与内容匹配已有档案项，匹配不到时只要求填名称和值；
 *   - 类别、性质、值类型、单位默认自动推断，高级设置里才允许覆盖；
 *   - 仍保留原 409 冲突确认、版本与证据追溯逻辑。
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
const suggestionApplied = ref(false)

const selectedItemId = ref("")

const form = reactive({
  name: "",
  category: "",
  nature: "",
  valueType: "text" as ItemValueType,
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

/** 名称 → 类别；只影响默认值，高级设置可覆盖 */
function inferCategory(name: string): string {
  if (/租金|押金|付款|物业费|水电|燃气|网络费/.test(name)) {
    return "租金与费用"
  }
  if (/入住|租期|宠物|养猫|养狗|维修|退租|转租|承诺/.test(name)) {
    return "租赁条件"
  }
  if (/通勤|地铁|公交|交通|距离/.test(name)) {
    return "位置与交通"
  }
  if (/朝向|户型|面积|楼层|采光|装修|家电|家具|电梯/.test(name)) {
    return "房屋基本情况"
  }
  if (/噪音|环境|配套|小区|绿化|治安|观察/.test(name)) {
    return "居住环境"
  }
  return "其他"
}

/** 名称 → 性质；自由字符串，不新增闭集 */
function inferNature(name: string, claim: Claim | null): string {
  if (/租金|押金|付款|物业费|水电|燃气|网络费|费用/.test(name)) {
    return "费用信息"
  }
  if (/入住|租期|宠物|养猫|养狗|维修|退租|转租|可否|是否|允许/.test(name)) {
    return "条件约定"
  }
  if (/评价|感受|印象/.test(name)) {
    return "用户评价"
  }
  if (claim?.source_kind === "viewing_observation" || /观察|发现|看到|采光|噪音/.test(name)) {
    return "用户观察"
  }
  return "客观属性"
}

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

function extractNumber(raw: string): string {
  const match = raw.replace(/,/g, "").match(/-?\d+(?:\.\d+)?/)
  return match?.[0] ?? ""
}

/** 从观察/沟通内容中猜一个用户能看懂的名称 */
function inferItemName(content: string, claim: Claim | null): string {
  if (/采光|朝南|南向/.test(content)) {
    return "采光"
  }
  if (/渗水|漏水|发霉/.test(content)) {
    return "渗水情况"
  }
  if (/养猫|养狗|宠物/.test(content)) {
    return "养宠约定"
  }
  if (/通勤|地铁|门到门|分钟/.test(content)) {
    return "通勤时间"
  }
  if (/租金|房租|月租/.test(content)) {
    return "租金"
  }
  if (/押金/.test(content)) {
    return "押金"
  }
  if (/物业费/.test(content)) {
    return "物业费"
  }
  return claim?.source_kind === "communication" ? "沟通事项" : "看房观察"
}

/* ---------------------------------------------------------------------------
 * 已有档案项匹配：只用于默认建议，不替用户做最终决定
 * ------------------------------------------------------------------------- */

interface MatchResult {
  item: Item
  score: number
}

const KEYWORD_GROUPS: { itemKey: string; words: string[] }[] = [
  { itemKey: "租金", words: ["租金", "房租", "月租"] },
  { itemKey: "押金", words: ["押金", "押一", "押二"] },
  { itemKey: "付款", words: ["付款", "付一", "付三", "月付", "季付", "押二付一"] },
  { itemKey: "入住", words: ["入住", "搬入", "起租", "空出"] },
  { itemKey: "猫", words: ["养猫", "猫", "宠物"] },
  { itemKey: "宠物", words: ["养猫", "养狗", "宠物"] },
  { itemKey: "通勤", words: ["通勤", "地铁", "公交", "门到门", "分钟"] },
  { itemKey: "朝向", words: ["朝向", "朝南", "南向", "东南", "采光"] },
  { itemKey: "物业", words: ["物业费", "物业"] },
  { itemKey: "面积", words: ["面积", "平米", "平方", "㎡"] },
  { itemKey: "户型", words: ["户型", "一房", "两房", "三房"] },
  { itemKey: "楼层", words: ["楼层", "几楼", "高层", "低层"] },
]

function matchScore(item: Item, content: string): number {
  const normalized = content.replace(/\s+/g, "")
  const name = item.name.replace(/\s+/g, "")
  let score = 0
  if (normalized.includes(name)) {
    score += 10
  }
  for (const group of KEYWORD_GROUPS) {
    if (!name.includes(group.itemKey)) {
      continue
    }
    for (const word of group.words) {
      if (normalized.includes(word)) {
        score += 2
      }
    }
  }
  return score
}

const bestMatch = computed<MatchResult | null>(() => {
  const claim = props.claim
  if (claim === null) {
    return null
  }
  const content = effectiveContent(claim)
  let best: MatchResult | null = null
  for (const item of items.value) {
    const score = matchScore(item, content)
    if (best === null || score > best.score) {
      best = { item, score }
    }
  }
  return best !== null && best.score >= 4 ? best : null
})

function applySuggestion(): void {
  if (suggestionApplied.value) {
    return
  }
  suggestionApplied.value = true
  const match = bestMatch.value
  if (match === null) {
    return
  }
  mode.value = "existing"
  selectedItemId.value = match.item.id
  applySelectedValue(match.item)
}

/* ---------------------------------------------------------------------------
 * 表单
 * ------------------------------------------------------------------------- */

function resetForm(): void {
  const claim = props.claim
  const content = props.draftContent?.trim() || claimText(claim)
  const name = inferItemName(content, claim)
  mode.value = "new"
  selectedItemId.value = ""
  suggestionApplied.value = false
  form.name = shortText(claim?.target_item_name?.trim() || name, 120)
  form.category = inferCategory(form.name)
  form.nature = inferNature(form.name, claim)
  const numeric =
    isNumericContent(content) ||
    (inferUnit(form.name) !== "" && extractNumber(content) !== "")
  form.valueType = numeric ? "number" : "text"
  form.conditionLabel = claim?.condition_label ?? ""
  form.unit = inferUnit(form.name)
  form.text = numeric ? "" : content
  form.number = numeric ? extractNumber(content) : ""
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
    applySuggestion()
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
  } else {
    applySuggestion()
  }
}

function onModeChange(): void {
  submitError.value = null
  if (mode.value === "existing") {
    if (selectedItemId.value === "" && bestMatch.value !== null) {
      onSelectedItemChange(bestMatch.value.item.id)
    } else if (selectedItem.value !== null) {
      applySelectedValue(selectedItem.value)
    }
  }
}

function applySelectedValue(item: Item): void {
  form.unit = item.value_unit ?? ""
  form.text = item.value_text ?? ""
  form.number =
    item.value_number === null || item.value_number === undefined ? "" : String(item.value_number)
  form.bool = item.value_bool ?? null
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
    const raw = form.number.trim().replace(/,/g, "")
    if (raw === "" || !Number.isFinite(Number(raw))) {
      submitError.value = "请填写有效数字"
      return null
    }
    return { value_number: Number(raw), value_unit: unit }
  }
  if (valueType === "boolean") {
    if (form.bool === null) {
      submitError.value = "请选择“是”或“否”"
      return null
    }
    return { value_bool: form.bool, value_unit: unit }
  }
  const text = form.text.trim()
  if (text === "") {
    submitError.value = "请填写要保存的内容"
    return null
  }
  return { value_text: text, value_unit: unit }
}

function buildNewItem(): ArchiveNewItemInput | null {
  const name = form.name.trim()
  const category = form.category.trim()
  const nature = form.nature.trim()
  if (name === "" || category === "" || nature === "") {
    submitError.value = "请填写名称；类别和性质可以在高级设置里补充"
    return null
  }
  return {
    item_code: null,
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
      submitError.value = "请选择要保存到哪条档案信息"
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
      submitError.value = "保存响应为空，请重试"
      return
    }
    ElMessage.success("已保存到房源档案，原始摘录仍保留")
    itemsLoaded.value = false
    emit("archived", response.body)
    emit("update:modelValue", false)
  } catch (error) {
    const details = readConfirmReplaceDetails(error)
    if (details !== null && !confirmReplace) {
      const confirmed = await confirmAction({
        title: "这条档案信息已经有确认值",
        message:
          `当前值：${valueText(details.current_value)}\n` +
          `拟保存值：${valueText(details.proposed_value)}\n` +
          "确认后会用新值替换当前已确认值，原值会进入历史记录。",
        confirmText: "确认替换",
        cancelText: "取消",
      })
      if (confirmed) {
        submitting.value = false
        await submitArchive(true, details.item_version)
        return
      }
      submitError.value = "已取消替换，本次没有写入档案。"
    } else if (isNotFoundError(error)) {
      submitError.value = "这条候选或目标档案信息不存在，请刷新后重试。"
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
      if (itemsLoaded.value) {
        applySuggestion()
      }
    }
  },
)
</script>

<template>
  <el-dialog
    :model-value="props.modelValue"
    title="保存到房源档案"
    :width="'min(94vw, 620px)'"
    :top="'5vh'"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="archive-dialog">
      <section class="step-block">
        <p class="step-label">第 1 步 · AI 整理出的内容</p>
        <p v-if="props.claim !== null" class="claim-preview">{{ claimText(props.claim) }}</p>
        <p class="step-hint">
          这段内容目前只是候选，确认保存后才会成为房源档案里的已确认信息；原始观察/沟通摘录会一直保留。
        </p>
      </section>

      <section class="step-block">
        <p class="step-label">第 2 步 · 决定保存方式</p>
        <el-radio-group v-model="mode" :disabled="submitting" @change="onModeChange">
          <el-radio-button value="new">新建一条档案信息</el-radio-button>
          <el-radio-button value="existing">关联已有档案信息</el-radio-button>
        </el-radio-group>
        <p class="step-hint">
          {{
            mode === "existing"
              ? "如果这条内容和档案里已有信息是同一件事，优先关联已有信息，避免重复。"
              : "如果档案里还没有对应信息，就新建一条；名称和值都可以按你的说法填写。"
          }}
        </p>
      </section>

      <section class="step-block">
        <p class="step-label">第 3 步 · 填写要保存的值</p>

        <template v-if="mode === 'existing'">
          <p v-if="itemsLoading" class="state-loading">正在读取档案信息…</p>
          <el-alert
            v-else-if="itemsError !== null"
            type="error"
            :title="itemsError"
            :closable="false"
            show-icon
          />
          <template v-else>
            <p v-if="bestMatch !== null && selectedItemId === bestMatch.item.id" class="match-hint">
              已为你找到可能对应的档案信息：{{ bestMatch.item.name }}。如果不合适，可以在下面改选。
            </p>
            <label class="form-label">要保存到哪条档案信息</label>
            <el-select
              :model-value="selectedItemId"
              filterable
              class="full-select"
              placeholder="选择一条已有的档案信息"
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
              当前档案值：{{ valueSummary }}
            </p>
            <el-alert
              v-if="selectedItem !== null"
              type="info"
              :closable="false"
              show-icon
              title="如果新值和当前值不同，系统会先请你确认替换；不会静默覆盖。"
            />
          </template>
        </template>

        <template v-else>
          <label class="form-label">名称</label>
          <el-input
            v-model="form.name"
            maxlength="120"
            show-word-limit
            placeholder="例如：采光、养宠约定、通勤时间"
          />
          <p class="step-hint">用你以后能看懂的名称，不必使用系统字段。</p>
        </template>

        <div class="value-block">
          <label class="form-label">要保存的内容</label>
          <div v-if="effectiveValueType === 'number'" class="value-row">
            <el-input
              v-model="form.number"
              class="value-input"
              inputmode="decimal"
              placeholder="例如 22"
            />
            <el-input v-model="form.unit" class="unit-input" maxlength="16" placeholder="单位，如 分钟" />
          </div>
          <el-input
            v-else-if="effectiveValueType === 'text' || effectiveValueType === 'enum'"
            v-model="form.text"
            type="textarea"
            :rows="3"
            maxlength="20000"
            show-word-limit
            placeholder="填写要保存进档案的内容"
          />
          <el-radio-group v-else v-model="form.bool">
            <el-radio :value="true">是</el-radio>
            <el-radio :value="false">否</el-radio>
          </el-radio-group>
          <p class="step-hint">
            保存的是这条观察/沟通里明确写出来的内容；不确定的信息建议先“仅保留”或“转为问题”。
          </p>
        </div>

        <el-input
          v-model="form.conditionLabel"
          maxlength="200"
          placeholder="补充说明（选填），例如：仅工作日适用"
        />

        <details v-if="mode === 'new'" class="advanced-settings">
          <summary>高级设置（一般不用改）</summary>
          <div class="advanced-body">
            <div class="form-grid">
              <label class="form-label">信息类别</label>
              <el-select v-model="form.category" class="full-select" filterable allow-create>
                <el-option
                  v-for="category in ['位置与交通', '房屋基本情况', '租金与费用', '房屋设施', '居住环境', '租赁条件', '其他']"
                  :key="category"
                  :label="category"
                  :value="category"
                />
              </el-select>
              <label class="form-label">信息性质</label>
              <el-select v-model="form.nature" class="full-select" filterable allow-create>
                <el-option
                  v-for="nature in ['客观属性', '费用信息', '条件约定', '用户观察', '用户评价']"
                  :key="nature"
                  :label="nature"
                  :value="nature"
                />
              </el-select>
              <label class="form-label">内容形式</label>
              <el-select v-model="form.valueType" class="full-select">
                <el-option value="text" label="文字说明" />
                <el-option value="number" label="数值" />
                <el-option value="boolean" label="是 / 否" />
                <el-option value="enum" label="选项文字" />
              </el-select>
            </div>
            <p class="step-hint">
              这些设置只影响档案里的归类和比较展示，不会改变你填写的内容。
            </p>
          </div>
        </details>
      </section>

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
        保存到档案
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.archive-dialog {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.step-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.step-label {
  margin: 0;
  font-size: 12px;
  font-weight: 700;
  color: var(--rm-primary-strong);
  letter-spacing: 0.02em;
}

.step-hint {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.claim-preview {
  margin: 0;
  padding: 10px 12px;
  border-left: 3px solid var(--rm-primary);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.match-hint {
  margin: 0;
  padding: 8px 10px;
  border-radius: var(--rm-radius);
  background: var(--rm-success-soft, #ecfdf5);
  color: var(--rm-success-strong, #047857);
  font-size: 12px;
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
  padding-top: 10px;
  border-top: 1px dashed var(--rm-border);
}

.current-value {
  margin: 0;
  font-size: 12.5px;
  color: var(--rm-text);
}

.value-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.value-input {
  flex: 1;
  min-width: 140px;
}

.unit-input {
  width: 130px;
  flex-shrink: 0;
}

.state-loading {
  margin: 0;
  font-size: 12.5px;
  color: var(--rm-text-secondary);
}

.field-error {
  margin: 0;
  font-size: 12.5px;
  color: var(--rm-danger);
  line-height: 1.6;
}

.advanced-settings {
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
  display: flex;
  flex-direction: column;
  gap: 8px;
}

@media (max-width: 480px) {
  .form-grid {
    grid-template-columns: 1fr;
  }

  .value-row {
    flex-wrap: wrap;
  }

  .unit-input {
    width: 100%;
  }
}
</style>
