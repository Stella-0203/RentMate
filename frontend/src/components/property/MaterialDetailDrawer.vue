<script setup lang="ts">
/**
 * F18 材料详情抽屉
 *
 * 展示材料真实元数据与原文预览；原文读取复用 MaterialContentPanel。
 * 不把上传成功表述为解析完成；图片固定文案由 MaterialStatusBadge 提供。
 */
import { computed } from "vue"
import EmptyState from "../EmptyState.vue"
import StatusBadge from "../StatusBadge.vue"
import MaterialStatusBadge from "./MaterialStatusBadge.vue"
import MaterialContentPanel from "./MaterialContentPanel.vue"
import MaterialClaimsPanel from "./MaterialClaimsPanel.vue"
import { formatMaterialSize, materialFormatLabel, materialStatusText } from "../../utils/materials"
import {
  materialRecognition,
  safeParseFailureText,
  type MaterialRecognitionView,
} from "../../utils/materialRecognition"
import { MATERIAL_ORIGIN_TEXT } from "../../types/enums"
import type { AiStatus, Material } from "../../types/api"

const props = defineProps<{
  material: Material | null
  /** 当前房源名称，用于在详情中说明归属 */
  propertyName?: string
  /** P3.2-A 共享智能识别状态（安全摘要；可选） */
  aiStatus?: AiStatus | null
}>()

const emit = defineEmits<{ (event: "close"): void }>()

function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

const statusText = computed(() =>
  props.material === null ? "" : materialStatusText(props.material),
)

const recognition = computed<MaterialRecognitionView | null>(() =>
  props.material === null ? null : materialRecognition(props.material, props.aiStatus ?? null),
)

const parseFailureText = computed(() => {
  if (props.material === null || props.material.parse_status !== "parse_failed") {
    return null
  }
  return safeParseFailureText(props.material.parse_error)
})
</script>

<template>
  <el-drawer
    :model-value="props.material !== null"
    :with-header="false"
    size="min(100vw, 640px)"
    class="material-detail-drawer"
    @close="emit('close')"
  >
    <div v-if="props.material !== null" class="material-detail">
      <header class="drawer-head">
        <div class="drawer-heading">
          <h3 class="drawer-title">材料详情</h3>
          <p class="drawer-subtitle">{{ props.material.original_filename }}</p>
        </div>
        <el-button size="small" text @click="emit('close')">关闭</el-button>
      </header>

      <section class="material-summary" aria-label="材料元数据">
        <div class="summary-line">
          <MaterialStatusBadge :material="props.material" />
          <StatusBadge :text="`来源：${MATERIAL_ORIGIN_TEXT[props.material.origin]}`" />
          <StatusBadge v-if="props.material.is_deleted" text="已删除（仅保留记录）" tone="danger" />
        </div>
        <dl class="meta-grid">
          <div v-if="props.propertyName" class="meta-item">
            <dt>所属房源</dt>
            <dd>{{ props.propertyName }}</dd>
          </div>
          <div class="meta-item">
            <dt>文件名</dt>
            <dd>{{ props.material.original_filename }}</dd>
          </div>
          <div class="meta-item">
            <dt>格式</dt>
            <dd>{{ materialFormatLabel(props.material) }}</dd>
          </div>
          <div class="meta-item">
            <dt>大小</dt>
            <dd>{{ formatMaterialSize(props.material.byte_size) }}</dd>
          </div>
          <div class="meta-item">
            <dt>上传时间</dt>
            <dd>{{ formatDateTime(props.material.created_at) }}</dd>
          </div>
          <div class="meta-item">
            <dt>文件解析状态</dt>
            <dd data-testid="detail-parse-status">{{ statusText }}</dd>
          </div>
          <div class="meta-item">
            <dt>智能识别</dt>
            <dd data-testid="detail-recognition-status">{{ recognition?.label ?? "—" }}</dd>
          </div>
        </dl>
        <p
          v-if="recognition?.hint"
          class="recognition-hint"
          data-testid="detail-recognition-hint"
        >
          {{ recognition.hint }}
        </p>
        <p v-if="parseFailureText !== null" class="job-error" data-testid="detail-parse-failure">
          {{ parseFailureText }}
        </p>
      </section>

      <section class="material-original" aria-label="原文">
        <h4 class="section-title">原文</h4>
        <p class="section-desc">
          文本内嵌查看、图片预览、PDF 内嵌或下载；已删除材料不再提供原文。
        </p>
        <EmptyState
          v-if="props.material.is_deleted"
          title="材料已删除"
          description="已删除材料不再提供原文预览；已确认的档案值不受影响。"
          compact
        />
        <MaterialContentPanel
          v-else
          :mid="props.material.id"
          :material="props.material"
        />
      </section>

      <MaterialClaimsPanel :material-id="props.material.id" />
    </div>
  </el-drawer>
</template>

<style scoped>
.material-detail {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.drawer-heading {
  min-width: 0;
}

.drawer-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 16px;
  font-weight: 700;
}

.drawer-subtitle {
  margin: 4px 0 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
  overflow-wrap: anywhere;
}

.material-summary {
  padding: 14px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface-subtle);
}

.summary-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.meta-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px 16px;
  margin: 10px 0 0;
}

.meta-item {
  min-width: 0;
}

.meta-item dt {
  font-size: 11px;
  color: var(--rm-text-secondary);
}

.meta-item dd {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.recognition-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.job-error {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--rm-danger);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.material-original {
  padding-top: 12px;
  border-top: 1px solid var(--rm-border-soft);
}

.section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.section-desc {
  margin: 4px 0 10px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

@media (max-width: 768px) {
  :global(.material-detail-drawer) {
    width: 100% !important;
  }
}
</style>
