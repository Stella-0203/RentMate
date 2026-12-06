<script setup lang="ts">
/**
 * F22 新建沟通弹窗
 *
 * 契约：POST /properties/{pid}/communications
 *   - 必填 occurred_at / content；counterparty/channel 可选 nullable；
 *   - attachment_material_ids 引用已上传材料（附件不是新的材料上传入口）。
 *
 * Mock 提取说明：Mock 会按换行生成待处置候选（open_question），仅用于演示 F23；
 * 真实后端由 Agent 提取承诺/条件/待确认内容，前端不把候选当作事实。
 */
import { computed, reactive, ref, watch } from "vue"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { formatMaterialSize } from "../../utils/materials"
import { COMMUNICATION_CHANNEL_TEXT } from "../../types/enums"
import type {
  Communication,
  CommunicationChannel,
  CommunicationCreateInput,
  Material,
} from "../../types/api"

const props = defineProps<{
  modelValue: boolean
  pid: string
}>()

const emit = defineEmits<{
  (event: "update:modelValue", value: boolean): void
  (event: "created", communication: Communication): void
}>()

const CHANNEL_OPTIONS = Object.entries(COMMUNICATION_CHANNEL_TEXT).map(([value, label]) => ({
  value: value as CommunicationChannel,
  label,
}))

const form = reactive({
  occurredAt: "",
  counterparty: "",
  channel: "" as CommunicationChannel | "",
  content: "",
  attachmentIds: [] as string[],
})

const materials = ref<Material[]>([])
const materialsLoading = ref(false)
const materialsError = ref<string | null>(null)
const submitting = ref(false)
const submitError = ref<string | null>(null)
const baseline = ref("")

let materialsSeq = 0

const channelValue = computed<CommunicationChannel | null>(() =>
  form.channel === "" ? null : form.channel,
)

function pad(value: number): string {
  return String(value).padStart(2, "0")
}

function toLocalInputValue(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function toOffsetIso(value: string): string | null {
  if (value === "") {
    return null
  }
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) {
    return null
  }
  const offsetMinutes = -date.getTimezoneOffset()
  const sign = offsetMinutes >= 0 ? "+" : "-"
  const absolute = Math.abs(offsetMinutes)
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}` +
    `${sign}${pad(Math.floor(absolute / 60))}:${pad(absolute % 60)}`
  )
}

function snapshot(): string {
  return JSON.stringify(form)
}

function resetForm(): void {
  form.occurredAt = toLocalInputValue(new Date())
  form.counterparty = ""
  form.channel = ""
  form.content = ""
  form.attachmentIds = []
  submitError.value = null
  submitting.value = false
  baseline.value = snapshot()
}

function isDirty(): boolean {
  return snapshot() !== baseline.value
}

async function loadMaterials(): Promise<void> {
  materialsSeq += 1
  const seq = materialsSeq
  materialsLoading.value = true
  materialsError.value = null
  try {
    const list = await fetchAllPages<Material>(
      `/properties/${props.pid}/materials`,
      () => seq === materialsSeq,
    )
    if (list === null || seq !== materialsSeq) {
      return
    }
    materials.value = list
  } catch (err) {
    if (seq === materialsSeq) {
      materials.value = []
      materialsError.value = describeApiError(err)
    }
  } finally {
    if (seq === materialsSeq) {
      materialsLoading.value = false
    }
  }
}

async function submit(): Promise<void> {
  if (submitting.value) {
    return
  }
  submitError.value = null
  const occurredAt = toOffsetIso(form.occurredAt)
  if (occurredAt === null) {
    submitError.value = "请选择沟通日期和时间"
    return
  }
  if (form.content.trim() === "") {
    submitError.value = "请填写沟通内容"
    return
  }
  if (form.content.length > 20000) {
    submitError.value = "沟通内容不能超过 20000 个字符"
    return
  }
  const body: CommunicationCreateInput = {
    occurred_at: occurredAt,
    content: form.content,
    counterparty: form.counterparty.trim() === "" ? null : form.counterparty.trim(),
    channel: channelValue.value,
    attachment_material_ids: form.attachmentIds,
  }
  submitting.value = true
  try {
    const response = await apiRequest<Communication>({
      method: "POST",
      path: `/properties/${props.pid}/communications`,
      body,
    })
    if (response.body === null) {
      submitError.value = "创建沟通响应为空，请重试"
      return
    }
    baseline.value = snapshot()
    emit("created", response.body)
    emit("update:modelValue", false)
  } catch (err) {
    submitError.value = describeApiError(err)
  } finally {
    submitting.value = false
  }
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
    title: "放弃新建沟通",
    message: "放弃本次沟通记录？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      closeDialog()
    }
  })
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
    title: "放弃新建沟通",
    message: "放弃本次沟通记录？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      done()
    }
  })
}

function materialLabel(material: Material): string {
  const suffix = material.is_deleted ? "（已删除）" : ""
  return `${material.original_filename}${suffix}`
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) {
      return
    }
    resetForm()
    materials.value = []
    void loadMaterials()
  },
)
</script>

<template>
  <el-dialog
    :model-value="props.modelValue"
    title="记录一次沟通"
    :width="'min(92vw, 620px)'"
    :top="'6vh'"
    :before-close="onBeforeClose"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-alert
      v-if="submitError !== null"
      type="error"
      :title="submitError"
      show-icon
      :closable="false"
      class="form-alert"
    />
    <p class="form-hint">
      保存沟通内容和相关材料。系统之后可能从内容里整理出候选事项，但未确认前不会当作事实。
    </p>

    <div class="form-row">
      <label class="form-label" for="communication-occurred-at">沟通日期和时间</label>
      <input
        id="communication-occurred-at"
        v-model="form.occurredAt"
        type="datetime-local"
        class="native-input"
      />
    </div>

    <div class="form-row">
      <label class="form-label" for="communication-counterparty">与谁沟通</label>
      <el-input
        id="communication-counterparty"
        v-model="form.counterparty"
        placeholder="可选，例如 房东 / 中介小李"
      />
    </div>

    <div class="form-row">
      <label class="form-label" for="communication-channel">沟通方式</label>
      <el-select
        id="communication-channel"
        v-model="form.channel"
        class="full-select"
        clearable
        placeholder="可选"
      >
        <el-option
          v-for="option in CHANNEL_OPTIONS"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
    </div>

    <div class="form-row form-row-top">
      <label class="form-label" for="communication-content">沟通内容</label>
      <div class="content-field">
        <el-input
          id="communication-content"
          v-model="form.content"
          type="textarea"
          :rows="6"
          :maxlength="20000"
          show-word-limit
          placeholder="粘贴或输入聊天记录、通话要点等原始内容"
        />
      </div>
    </div>

    <div class="form-row form-row-top">
      <label class="form-label">添加相关材料（选填）</label>
      <div class="content-field">
        <el-select
          v-model="form.attachmentIds"
          class="full-select"
          multiple
          filterable
          :loading="materialsLoading"
          placeholder="选择已经上传的聊天截图、文件等"
        >
          <el-option
            v-for="material in materials"
            :key="material.id"
            :label="materialLabel(material)"
            :value="material.id"
            :disabled="material.is_deleted"
          >
            <span>{{ materialLabel(material) }}</span>
            <span class="option-meta">{{ formatMaterialSize(material.byte_size) }}</span>
          </el-option>
        </el-select>
        <p class="field-hint">
          材料需要先在材料页上传；沟通日期时间和沟通内容是必填项。
        </p>
        <el-alert
          v-if="materialsError !== null"
          type="warning"
          :title="`材料列表加载失败：${materialsError}`"
          show-icon
          :closable="false"
        />
      </div>
    </div>

    <template #footer>
      <el-button :disabled="submitting" @click="requestCancel">取消</el-button>
      <el-button type="primary" class="rm-brand-btn" :loading="submitting" @click="submit">
        保存沟通
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.form-alert {
  margin-bottom: 10px;
}

.form-hint {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.form-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.form-row-top {
  align-items: flex-start;
}

.form-label {
  flex-shrink: 0;
  width: 72px;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.native-input {
  flex: 1;
  min-width: 0;
  height: 32px;
  padding: 0 10px;
  border: 1px solid #dcdfe6;
  border-radius: var(--rm-radius);
  font-size: 13px;
  color: var(--rm-text-strong);
  background: #ffffff;
  box-sizing: border-box;
}

.full-select {
  flex: 1;
  min-width: 0;
}

.content-field {
  flex: 1;
  min-width: 0;
}

.option-meta {
  margin-left: 8px;
  font-size: 11px;
  color: var(--rm-text-muted);
}

.field-hint {
  margin: 4px 0 0;
  font-size: 11px;
  color: var(--rm-text-muted);
  line-height: 1.6;
}

@media (max-width: 768px) {
  .form-row {
    align-items: flex-start;
    flex-direction: column;
    gap: 4px;
  }

  .form-label {
    width: auto;
  }

  .native-input {
    width: 100%;
  }
}
</style>
