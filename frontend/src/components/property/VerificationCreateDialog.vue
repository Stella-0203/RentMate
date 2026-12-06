<script setup lang="ts">
/**
 * F07 发起合同核对（M08）
 *
 * 契约：POST /properties/{pid}/verifications（application/json {material_id}）。
 * 最新契约不再接受 multipart 直传：上传文件时先 POST /properties/{pid}/materials
 * 建立材料，再用返回 material.id 发起核对。响应 {verification_id, job_id, replayed}。
 * 文件大小/空文件校验复用 utils/upload；格式是否受理由服务端 415 判定。
 *
 * 产品边界：固定十项合同核对辅助，不判断合同法律效力或签约安全。
 */
import { computed, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import {
  describeApiError,
  isConflictError,
  isHttpStatus,
  isNotFoundError,
  isValidationError,
} from "../../utils/errors"
import {
  MAX_UPLOAD_BYTES,
  buildMaterialFileFormData,
  validateMaterialFile,
} from "../../utils/upload"
import { formatMaterialSize, isImageMaterial } from "../../utils/materials"
import EmptyState from "../EmptyState.vue"
import type { Material, MaterialUploadResult, VerificationCreateResult } from "../../types/api"

const props = defineProps<{ open: boolean; pid: string }>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "created", verificationId: string, jobId: string): void
}>()

type CreateMode = "existing" | "upload"

const mode = ref<CreateMode>("existing")
const materials = ref<Material[]>([])
const loading = ref(false)
const loadError = ref<string | null>(null)
const selectedId = ref("")

const fileInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const fileError = ref<string | null>(null)
const dragging = ref(false)

const submitting = ref(false)
const submitError = ref<string | null>(null)

let loadSeq = 0

const selectableMaterials = computed(() =>
  materials.value.filter((material) => !material.is_deleted && !isImageMaterial(material)),
)

const canSubmit = computed(() => {
  if (submitting.value) {
    return false
  }
  if (mode.value === "existing") {
    return selectedId.value !== "" && !loading.value && loadError.value === null
  }
  return selectedFile.value !== null && fileError.value === null
})

function resetState(): void {
  mode.value = "existing"
  selectedId.value = ""
  selectedFile.value = null
  fileError.value = null
  dragging.value = false
  submitError.value = null
  submitting.value = false
}

async function loadMaterials(): Promise<void> {
  loadSeq += 1
  const seq = loadSeq
  loading.value = true
  loadError.value = null
  materials.value = []
  try {
    const list = await fetchAllPages<Material>(
      `/properties/${props.pid}/materials`,
      () => seq === loadSeq,
    )
    if (list === null || seq !== loadSeq) {
      return
    }
    materials.value = list
  } catch (error) {
    if (seq === loadSeq) {
      loadError.value = describeApiError(error)
    }
  } finally {
    if (seq === loadSeq) {
      loading.value = false
    }
  }
}

function errorText(error: unknown): string {
  if (isHttpStatus(error, 413)) {
    return "文件超过 20MB，请压缩后重试。"
  }
  if (isHttpStatus(error, 415)) {
    return "服务端不支持该文件格式。"
  }
  return describeApiError(error)
}

function acceptFile(candidate: File): void {
  if (submitting.value) {
    return
  }
  const problem = validateMaterialFile(candidate)
  if (problem !== null) {
    selectedFile.value = null
    fileError.value = problem
    return
  }
  selectedFile.value = candidate
  fileError.value = null
  submitError.value = null
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const candidate = input.files?.[0]
  if (candidate !== undefined) {
    acceptFile(candidate)
  }
  // 允许再次选择同一文件
  input.value = ""
}

function onDrop(event: DragEvent): void {
  dragging.value = false
  if (submitting.value) {
    return
  }
  const files = event.dataTransfer?.files
  if (files === undefined || files.length === 0) {
    return
  }
  if (files.length > 1) {
    fileError.value = "一次只能上传一个合同文件"
    selectedFile.value = null
    return
  }
  const candidate = files[0]
  if (candidate !== undefined) {
    acceptFile(candidate)
  }
}

function openPicker(): void {
  if (!submitting.value) {
    fileInput.value?.click()
  }
}

function clearFile(): void {
  if (submitting.value) {
    return
  }
  selectedFile.value = null
  fileError.value = null
}

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    return
  }
  let materialId = selectedId.value
  submitting.value = true
  submitError.value = null
  try {
    if (mode.value === "upload") {
      const candidate = selectedFile.value
      if (candidate === null) {
        return
      }
      const problem = validateMaterialFile(candidate)
      if (problem !== null) {
        fileError.value = problem
        return
      }
      // 最新契约：核对只接收已有材料；先上传材料，再以 material_id 发起任务。
      const upload = await apiRequest<MaterialUploadResult>({
        method: "POST",
        path: `/properties/${props.pid}/materials`,
        body: buildMaterialFileFormData(candidate),
      })
      if (upload.body === null) {
        submitError.value = "合同材料上传响应为空，请重试。"
        return
      }
      materialId = upload.body.material.id
    }
    if (materialId === "") {
      submitError.value = "请选择合同材料。"
      return
    }
    const response = await apiRequest<VerificationCreateResult>({
      method: "POST",
      path: `/properties/${props.pid}/verifications`,
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: { material_id: materialId },
    })
    if (response.body === null) {
      submitError.value = "核对任务响应为空，请重试。"
      return
    }
    ElMessage.success(
      response.body.replayed
        ? "该核对任务已存在，已为你打开"
        : "核对任务已受理，正在打开十项核对",
    )
    const verificationId = response.body.verification_id
    const jobId = response.body.job_id
    resetState()
    emit("created", verificationId, jobId)
    emit("close")
  } catch (error) {
    if (isConflictError(error)) {
      submitError.value = "该材料已存在进行中的核对任务，请刷新任务列表。"
    } else if (isNotFoundError(error)) {
      submitError.value = "合同材料不存在或不属于当前计划。"
    } else if (isValidationError(error)) {
      submitError.value = describeApiError(error)
    } else {
      submitError.value = errorText(error)
    }
  } finally {
    submitting.value = false
  }
}

function onVisibleChange(visible: boolean): void {
  if (!visible) {
    emit("close")
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      resetState()
      void loadMaterials()
    }
  },
  { immediate: true },
)
</script>

<template>
  <el-dialog
    :model-value="props.open"
    title="发起合同核对"
    :width="'min(92vw, 560px)'"
    :top="'6vh'"
    @update:model-value="onVisibleChange"
  >
    <div class="verification-create">
      <p class="dialog-desc">
        从当前房源已有材料发起，或直接上传合同文件发起。任务固定为十项辅助核对，
        仅展示合同摘录与档案值对照，不判断合同法律效力，也不给出“签约安全”结论。
      </p>

      <el-radio-group v-model="mode" :disabled="submitting">
        <el-radio-button value="existing">已有材料</el-radio-button>
        <el-radio-button value="upload">上传文件</el-radio-button>
      </el-radio-group>

      <template v-if="mode === 'existing'">
        <p v-if="loading" class="state-loading">正在加载房源材料…</p>
        <el-alert
          v-else-if="loadError !== null"
          type="error"
          :title="loadError"
          show-icon
          :closable="false"
        >
          <el-button size="small" @click="loadMaterials">重试</el-button>
        </el-alert>
        <EmptyState
          v-else-if="selectableMaterials.length === 0"
          title="暂无可用的合同材料"
          description="可切换到“上传文件”，或先在材料页签上传合同文件。"
          compact
        />
        <div v-else class="form-row">
          <label class="form-label" for="verification-material">合同材料</label>
          <el-select
            id="verification-material"
            v-model="selectedId"
            class="full-select"
            filterable
            placeholder="选择发起核对的材料"
          >
            <el-option
              v-for="material in selectableMaterials"
              :key="material.id"
              :label="material.original_filename"
              :value="material.id"
            >
              <span>{{ material.original_filename }}</span>
              <span class="option-desc">
                {{ material.mime_type }} · {{ formatMaterialSize(material.byte_size) }}
              </span>
            </el-option>
          </el-select>
        </div>
      </template>

      <template v-else>
        <div
          class="drop-zone"
          :class="{ 'drop-zone-active': dragging }"
          role="button"
          tabindex="0"
          @click="openPicker"
          @keydown.enter="openPicker"
          @keydown.space.prevent="openPicker"
          @dragover.prevent="dragging = true"
          @dragleave.prevent="dragging = false"
          @drop.prevent="onDrop"
        >
          <p class="drop-title">点击选择合同文件，或拖拽到这里</p>
          <p class="drop-hint">
            单个文件不超过 {{ formatMaterialSize(MAX_UPLOAD_BYTES) }}；
            格式是否受理由服务端校验（415）决定。
          </p>
          <input ref="fileInput" type="file" class="file-input" @change="onFileChange" />
        </div>

        <p v-if="fileError !== null" class="field-error">{{ fileError }}</p>

        <div v-if="selectedFile !== null" class="selected-file">
          <span class="selected-name">{{ selectedFile.name }}</span>
          <span class="selected-size">{{ formatMaterialSize(selectedFile.size) }}</span>
          <el-button size="small" text :disabled="submitting" @click="clearFile">
            移除
          </el-button>
        </div>
        <p class="section-note">
          上传的文件将作为本次核对的合同材料；创建成功后会出现在材料页签。
          与“选择已有材料”是两种互斥的提交方式。
        </p>
      </template>

      <p v-if="submitError !== null" class="field-error">{{ submitError }}</p>
      <p class="section-note">
        发起后固定生成十项核对；已有核对结果不会被覆盖，也不会自动写入档案。
      </p>
    </div>

    <template #footer>
      <el-button :disabled="submitting" @click="emit('close')">取消</el-button>
      <el-button
        type="primary"
        class="rm-brand-btn"
        :loading="submitting"
        :disabled="!canSubmit"
        @click="submit"
      >
        发起核对
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.verification-create {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.dialog-desc {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.state-loading {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.form-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.form-label {
  flex-shrink: 0;
  width: 72px;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.full-select {
  flex: 1;
  min-width: 0;
}

.option-desc {
  margin-left: 8px;
  font-size: 11px;
  color: var(--rm-text-muted);
}

.section-note {
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-muted);
  line-height: 1.6;
}

.drop-zone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 18px 12px;
  border: 1px dashed #cbd5e1;
  border-radius: var(--rm-radius);
  background: var(--rm-primary-soft);
  cursor: pointer;
  text-align: center;
}

.drop-zone:hover,
.drop-zone-active {
  border-color: var(--rm-primary);
  background: var(--rm-primary-soft);
}

.drop-title {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text);
}

.drop-hint {
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-muted);
  line-height: 1.6;
}

.file-input {
  display: none;
}

.selected-file {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.selected-name {
  font-size: 13px;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.selected-size {
  font-size: 11px;
  color: var(--rm-text-muted);
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

@media (max-width: 768px) {
  .form-row {
    align-items: flex-start;
    flex-direction: column;
  }

  .form-label {
    width: auto;
  }
}
</style>
