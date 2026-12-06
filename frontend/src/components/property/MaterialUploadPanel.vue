<script setup lang="ts">
/**
 * F17 材料上传面板（文件 / 粘贴文本）
 *
 * 契约：POST /properties/{pid}/materials
 *   - multipart `file` 或 JSON `content_text`（≤ 20000 字）；
 *   - 粘贴文本可选 original_filename（≤ 200 字符，仅展示名；留空由后端回落 paste.txt）；
 *   - 202 返回 { material, job }；上传成功只表示已受理/已入队，
 *     不表示 Agent 已完成解析或提取；
 *   - 上传成功后由服务端自动建立 property 关联，前端不再调用 MAT-09 重复关联。
 */
import { ref } from "vue"
import { apiRequest } from "../../api/client"
import { describeApiError, isHttpStatus } from "../../utils/errors"
import {
  MAX_PASTED_FILENAME_LENGTH,
  MAX_PASTED_TEXT_LENGTH,
  MAX_UPLOAD_BYTES,
  buildMaterialFileFormData,
  buildPastedMaterialBody,
  validateMaterialFile,
  validatePastedMaterialFilename,
  validatePastedMaterialText,
} from "../../utils/upload"
import { formatMaterialSize } from "../../utils/materials"
import type { Material, MaterialUploadResult } from "../../types/api"

const props = defineProps<{ pid: string }>()

const emit = defineEmits<{ (event: "uploaded", material: Material): void }>()

type UploadMode = "file" | "text"

const mode = ref<UploadMode>("file")
const fileInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const fileError = ref<string | null>(null)
const dragging = ref(false)

const text = ref("")
const textFilename = ref("")
const textError = ref<string | null>(null)
const textFilenameError = ref<string | null>(null)

const uploading = ref(false)
const uploadError = ref<string | null>(null)

function errorText(error: unknown): string {
  if (isHttpStatus(error, 413)) {
    return "文件超过 20MB，请压缩后重试"
  }
  if (isHttpStatus(error, 415)) {
    return "服务端不支持该文件格式"
  }
  return describeApiError(error)
}

function acceptFile(candidate: File): void {
  if (uploading.value) {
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
  uploadError.value = null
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
  if (uploading.value) {
    return
  }
  const files = event.dataTransfer?.files
  if (files === undefined || files.length === 0) {
    return
  }
  if (files.length > 1) {
    fileError.value = "一次只能上传一个文件"
    selectedFile.value = null
    return
  }
  const candidate = files[0]
  if (candidate !== undefined) {
    acceptFile(candidate)
  }
}

function openPicker(): void {
  if (!uploading.value) {
    fileInput.value?.click()
  }
}

function clearFile(): void {
  if (uploading.value) {
    return
  }
  selectedFile.value = null
  fileError.value = null
}

function resetFileState(): void {
  selectedFile.value = null
  fileError.value = null
  uploadError.value = null
}

function resetTextState(): void {
  text.value = ""
  textFilename.value = ""
  textError.value = null
  textFilenameError.value = null
  uploadError.value = null
}

async function uploadFile(): Promise<void> {
  const candidate = selectedFile.value
  if (candidate === null || uploading.value) {
    return
  }
  const problem = validateMaterialFile(candidate)
  if (problem !== null) {
    fileError.value = problem
    return
  }
  uploading.value = true
  uploadError.value = null
  try {
    const response = await apiRequest<MaterialUploadResult>({
      method: "POST",
      path: `/properties/${props.pid}/materials`,
      body: buildMaterialFileFormData(candidate),
    })
    if (response.body === null) {
      uploadError.value = "上传响应为空，请稍后重试"
      return
    }
    emit("uploaded", response.body.material)
    resetFileState()
  } catch (error) {
    uploadError.value = errorText(error)
  } finally {
    uploading.value = false
  }
}

async function uploadText(): Promise<void> {
  if (uploading.value) {
    return
  }
  const problem = validatePastedMaterialText(text.value)
  if (problem !== null) {
    textError.value = problem
    return
  }
  const filenameProblem = validatePastedMaterialFilename(textFilename.value)
  if (filenameProblem !== null) {
    textFilenameError.value = filenameProblem
    return
  }
  textError.value = null
  textFilenameError.value = null
  uploading.value = true
  uploadError.value = null
  try {
    const response = await apiRequest<MaterialUploadResult>({
      method: "POST",
      path: `/properties/${props.pid}/materials`,
      body: buildPastedMaterialBody(text.value, textFilename.value),
    })
    if (response.body === null) {
      uploadError.value = "上传响应为空，请稍后重试"
      return
    }
    emit("uploaded", response.body.material)
    resetTextState()
  } catch (error) {
    uploadError.value = errorText(error)
  } finally {
    uploading.value = false
  }
}
</script>

<template>
  <section class="upload-panel" aria-label="上传材料">
    <header class="upload-head">
      <h4 class="upload-title">上传材料</h4>
      <el-radio-group v-model="mode" :disabled="uploading">
        <el-radio-button value="file">文件上传</el-radio-button>
        <el-radio-button value="text">粘贴文本</el-radio-button>
      </el-radio-group>
    </header>

    <el-alert
      v-if="uploadError !== null"
      type="error"
      :title="uploadError"
      show-icon
      :closable="false"
    />

    <template v-if="mode === 'file'">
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
        <p class="drop-title">点击选择文件，或拖拽到这里</p>
        <p class="drop-hint">
          单个文件不超过 {{ formatMaterialSize(MAX_UPLOAD_BYTES) }}；支持文本、PDF、Word、图片。
        </p>
        <input ref="fileInput" type="file" class="file-input" @change="onFileChange" />
      </div>

      <p v-if="fileError !== null" class="field-error">{{ fileError }}</p>

      <div v-if="selectedFile !== null" class="selected-file">
        <span class="selected-name">{{ selectedFile.name }}</span>
        <span class="selected-size">{{ formatMaterialSize(selectedFile.size) }}</span>
        <el-button size="small" text :disabled="uploading" @click="clearFile">移除</el-button>
      </div>

      <div class="upload-actions">
        <el-button
          type="primary"
          class="rm-brand-btn"
          :loading="uploading"
          :disabled="selectedFile === null"
          @click="uploadFile"
        >
          上传文件
        </el-button>
      </div>
    </template>

    <template v-else>
      <el-input
        v-model="text"
        type="textarea"
        :rows="5"
        :maxlength="MAX_PASTED_TEXT_LENGTH"
        show-word-limit
        placeholder="粘贴聊天记录、房源描述等文本内容"
      />
      <p v-if="textError !== null" class="field-error">{{ textError }}</p>
      <el-input
        v-model="textFilename"
        class="filename-input"
        :maxlength="MAX_PASTED_FILENAME_LENGTH"
        show-word-limit
        aria-label="材料名称（可选）"
        placeholder="可选：材料名称；留空则为 paste.txt"
        @input="textFilenameError = null"
      />
      <p v-if="textFilenameError !== null" class="field-error">{{ textFilenameError }}</p>
      <div class="upload-actions">
        <el-button
          type="primary"
          class="rm-brand-btn"
          :loading="uploading"
          :disabled="text.trim() === ''"
          @click="uploadText"
        >
          保存文本
        </el-button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.upload-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface-subtle);
}

.upload-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.upload-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 14px;
  font-weight: 700;
}

.drop-zone {
  padding: 22px 16px;
  border: 1.5px dashed var(--rm-border-strong);
  border-radius: var(--rm-radius);
  background: var(--rm-surface);
  text-align: center;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.drop-zone:hover,
.drop-zone:focus-visible {
  border-color: var(--rm-primary);
  background: var(--rm-primary-soft);
  outline: none;
}

.drop-zone-active {
  border-color: var(--rm-primary);
  background: var(--rm-primary-soft);
}

.drop-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 13px;
  font-weight: 700;
}

.drop-hint {
  margin: 6px 0 0;
  color: var(--rm-text-secondary);
  font-size: 12px;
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
  background: var(--rm-surface-subtle);
}

.selected-name {
  font-size: 13px;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.selected-size {
  font-size: 11px;
  color: var(--rm-text-secondary);
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.filename-input {
  margin-top: 2px;
}

.upload-actions {
  display: flex;
  justify-content: flex-end;
}

@media (max-width: 768px) {
  .upload-head {
    align-items: stretch;
    flex-direction: column;
  }

  .upload-actions {
    justify-content: stretch;
  }

  .upload-actions :deep(.el-button) {
    width: 100%;
  }
}
</style>
