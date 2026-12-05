<script setup lang="ts">
/**
 * F18 材料原文预览面板（复用于材料详情抽屉与 F15 来源抽屉）
 *
 * 请求：GET /materials/{mid}（元数据）+ GET /materials/{mid}/content（apiBlob）。
 * 预览：text/* 内嵌文本；image/* 图片；PDF 内嵌 + 下载；其他二进制下载。
 * Mock 通过 x-mock-placeholder 标记示例文件，界面显示“非真实原文”徽标；
 * 声明类型与响应类型不一致时只展示限制，不把占位文本当作原文。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { apiBlob, apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import { formatMaterialSize } from "../../utils/materials"
import {
  classifyMaterialContent,
  isMockPlaceholder,
  isMockPlaceholderText,
  type MaterialPreviewKind,
} from "../../utils/material-content"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import type { Material } from "../../types/api"

const props = withDefaults(
  defineProps<{
    mid: string
    material?: Material
    compact?: boolean
  }>(),
  { material: undefined, compact: false },
)

const detail = ref<Material | null>(null)
const loading = ref(false)
const error = ref<string | null>(null)
const kind = ref<MaterialPreviewKind>("empty")
const reason = ref<string | null>(null)
const text = ref("")
const objectUrl = ref<string | null>(null)
const filename = ref<string | null>(null)
const contentType = ref<string | null>(null)
const mockPlaceholder = ref(false)
const textPlaceholder = ref(false)

let requestSeq = 0

function releaseObjectUrl(): void {
  if (objectUrl.value !== null) {
    URL.revokeObjectURL(objectUrl.value)
    objectUrl.value = null
  }
}

function resetContent(): void {
  releaseObjectUrl()
  kind.value = "empty"
  reason.value = null
  text.value = ""
  filename.value = null
  contentType.value = null
  mockPlaceholder.value = false
  textPlaceholder.value = false
}

const sizeText = computed(() => (detail.value === null ? "" : formatMaterialSize(detail.value.byte_size)))

const mockBadgeText = computed(() =>
  kind.value === "text" ? "Mock 占位文本（非真实原文）" : "Mock 示例文件（非真实原文）",
)

async function load(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  resetContent()
  loading.value = true
  error.value = null
  detail.value = null

  if (props.mid === "") {
    error.value = "缺少材料标识，无法读取原文"
    loading.value = false
    return
  }

  try {
    let material: Material | null =
      props.material !== undefined && props.material.id === props.mid ? props.material : null
    if (material === null) {
      const response = await apiRequest<Material>({ path: `/materials/${props.mid}` })
      if (seq !== requestSeq) {
        return
      }
      if (response.body === null) {
        error.value = "材料详情为空，请重试"
        return
      }
      material = { ...response.body }
    }
    detail.value = material
    if (material.is_deleted) {
      kind.value = "empty"
      reason.value = "材料已删除，不再提供原文预览。"
      return
    }

    const response = await apiBlob({ path: `/materials/${props.mid}/content` })
    if (seq !== requestSeq) {
      return
    }
    if (response.status === 204) {
      kind.value = "empty"
      reason.value = "原文为空。"
      return
    }

    mockPlaceholder.value = isMockPlaceholder(response.headers)
    filename.value = response.filename ?? material.original_filename
    contentType.value =
      response.contentType ?? response.blob.type ?? material.mime_type ?? null

    const shape = classifyMaterialContent(
      material.mime_type,
      response.contentType,
      response.blob.type,
      mockPlaceholder.value,
    )
    kind.value = shape.kind
    reason.value = shape.reason
    if (shape.kind === "text") {
      const content = await response.blob.text()
      if (seq !== requestSeq) {
        return
      }
      text.value = content
      textPlaceholder.value = mockPlaceholder.value || isMockPlaceholderText(content)
      return
    }
    if (shape.kind === "image" || shape.kind === "pdf" || shape.kind === "download") {
      const blob =
        shape.kind === "pdf" && response.blob.type !== "application/pdf"
          ? new Blob([response.blob], { type: "application/pdf" })
          : response.blob
      objectUrl.value = URL.createObjectURL(blob)
    }
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    error.value = isNotFoundError(err)
      ? "材料不存在或原文不可用（可能已删除）。"
      : describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

function retry(): void {
  void load()
}

watch(
  () => props.mid,
  () => {
    void load()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  requestSeq += 1
  releaseObjectUrl()
})
</script>

<template>
  <div class="material-content" :class="{ 'material-content-compact': props.compact }">
    <p v-if="loading" class="content-loading">正在读取原文…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="原文读取失败，请重试。"
      @retry="retry"
    />

    <EmptyState
      v-else-if="kind === 'empty'"
      :title="reason ?? '暂无可预览内容'"
      compact
    />

    <template v-else>
      <div class="content-head">
        <span class="content-name">{{ filename ?? "原文" }}</span>
        <StatusBadge v-if="textPlaceholder" :text="mockBadgeText" tone="warning" />
        <StatusBadge v-else-if="mockPlaceholder" :text="mockBadgeText" tone="warning" />
      </div>
      <p class="content-meta">
        {{ contentType }}<span v-if="sizeText !== ''"> · {{ sizeText }}</span>
      </p>

      <p v-if="kind === 'unavailable'" class="content-limitation">{{ reason }}</p>

      <template v-else-if="kind === 'text'">
        <pre class="content-text">{{ text }}</pre>
      </template>

      <template v-else-if="kind === 'image'">
        <img :src="objectUrl ?? ''" alt="材料图片预览" class="content-image" />
        <a
          v-if="objectUrl !== null"
          :href="objectUrl"
          :download="filename ?? '原文'"
          class="download-link"
        >
          下载图片
        </a>
      </template>

      <template v-else-if="kind === 'pdf'">
        <iframe :src="objectUrl ?? ''" class="content-pdf" title="PDF 原文预览"></iframe>
        <a
          v-if="objectUrl !== null"
          :href="objectUrl"
          :download="filename ?? '原文.pdf'"
          class="download-link"
        >
          下载 PDF 原文
        </a>
      </template>

      <template v-else-if="kind === 'download'">
        <p class="content-limitation">该格式不支持内嵌预览，请下载后查看。</p>
        <a
          v-if="objectUrl !== null"
          :href="objectUrl"
          :download="filename ?? '原文'"
          class="download-link"
        >
          下载原文
        </a>
      </template>
    </template>
  </div>
</template>

<style scoped>
.material-content {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.material-content-compact {
  gap: 6px;
}

.content-loading {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.content-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.content-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.content-meta {
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.content-limitation {
  margin: 0;
  padding: 8px 10px;
  border: 1px solid #fcd34d;
  border-radius: var(--rm-radius);
  background: var(--rm-warning-soft);
  color: var(--rm-warning);
  font-size: 12px;
  line-height: 1.6;
}

.content-text {
  margin: 0;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
  font-size: 13px;
  line-height: 1.7;
  color: var(--rm-text-strong);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 360px;
  overflow-y: auto;
}

.content-image {
  display: block;
  max-width: 100%;
  max-height: 360px;
  object-fit: contain;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.content-pdf {
  width: 100%;
  height: 420px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.download-link {
  display: inline-block;
  font-size: 13px;
  color: var(--rm-primary-strong);
}

@media (max-width: 768px) {
  .content-pdf {
    height: 320px;
  }
}
</style>
