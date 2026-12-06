<script setup lang="ts">
/**
 * F08 比较方案入口（创建 / 打开已有方案）
 *
 * 契约：GET /plans/{planId}/comparisons；POST /plans/{planId}/comparisons {name, property_ids}。
 * 比较方案创建后进入 ComparisonPage 编辑维度、增删房源并生成快照。
 * 不在这里生成比较结论，也不增加评分权重或推荐。
 */
import { ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError, isNotFoundError, isValidationError } from "../../utils/errors"
import { PROPERTY_STATUS_TEXT } from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import StatusBadge from "../StatusBadge.vue"
import type { ComparisonPlan, Property } from "../../types/api"

const props = defineProps<{ open: boolean; planId: string }>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "open", comparisonId: string): void
}>()

const comparisons = ref<ComparisonPlan[]>([])
const properties = ref<Property[]>([])
const loading = ref(false)
const loadError = ref<string | null>(null)

const name = ref("")
const selectedPropertyIds = ref<string[]>([])
const creating = ref(false)
const createError = ref<string | null>(null)

let loadSeq = 0

function resetForm(): void {
  name.value = ""
  selectedPropertyIds.value = []
  createError.value = null
  creating.value = false
}

function propertyName(id: string): string {
  return properties.value.find((property) => property.id === id)?.name ?? `房源 ${id.slice(0, 8)}`
}

function propertyStatus(id: string): Property["status"] | null {
  return properties.value.find((property) => property.id === id)?.status ?? null
}

async function loadData(): Promise<void> {
  loadSeq += 1
  const seq = loadSeq
  loading.value = true
  loadError.value = null
  comparisons.value = []
  properties.value = []
  try {
    const [comparisonResponse, propertyList] = await Promise.all([
      apiRequest<{ items: ComparisonPlan[] }>({
        path: `/plans/${props.planId}/comparisons`,
      }),
      fetchAllPages<Property>(
        `/plans/${props.planId}/properties`,
        () => seq === loadSeq,
      ),
    ])
    if (seq !== loadSeq) {
      return
    }
    if (comparisonResponse.body === null) {
      throw new Error("比较方案列表响应为空，请重试")
    }
    comparisons.value = comparisonResponse.body.items
    properties.value = propertyList ?? []
  } catch (error) {
    if (seq === loadSeq) {
      loadError.value = isNotFoundError(error)
        ? "计划不存在或不可访问"
        : describeApiError(error)
    }
  } finally {
    if (seq === loadSeq) {
      loading.value = false
    }
  }
}

async function createComparison(): Promise<void> {
  const trimmed = name.value.trim()
  if (trimmed === "" || creating.value) {
    createError.value = "请填写比较方案名称"
    return
  }
  creating.value = true
  createError.value = null
  try {
    const response = await apiRequest<ComparisonPlan>({
      method: "POST",
      path: `/plans/${props.planId}/comparisons`,
      body: {
        name: trimmed,
        property_ids: selectedPropertyIds.value,
      },
    })
    if (response.body === null) {
      createError.value = "创建比较方案响应为空，请重试"
      return
    }
    ElMessage.success("比较方案已创建")
    resetForm()
    emit("open", response.body.id)
    emit("close")
  } catch (error) {
    if (isValidationError(error)) {
      createError.value = describeApiError(error)
    } else if (isNotFoundError(error)) {
      createError.value = "计划不存在或不可访问"
    } else {
      createError.value = describeApiError(error)
    }
  } finally {
    creating.value = false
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
      resetForm()
      void loadData()
    }
  },
  { immediate: true },
)
</script>

<template>
  <el-dialog
    :model-value="props.open"
    title="比较方案"
    :width="'min(92vw, 620px)'"
    :top="'6vh'"
    @update:model-value="onVisibleChange"
  >
    <div class="comparison-start">
      <p class="dialog-desc">
        比较只展示已确认、待确认、差异与暂无信息等正式状态；不增加评分权重，不自动判定哪套更好。
      </p>

      <section class="existing-section" aria-label="已有比较方案">
        <h4 class="section-title">已有方案（{{ comparisons.length }}）</h4>
        <p v-if="loading" class="state-loading">正在加载比较方案…</p>
        <el-alert
          v-else-if="loadError !== null"
          type="error"
          :title="loadError"
          show-icon
          :closable="false"
        >
          <el-button size="small" @click="loadData">重试</el-button>
        </el-alert>
        <EmptyState
          v-else-if="comparisons.length === 0"
          title="暂无比较方案"
          description="可在下方创建第一个方案。"
          compact
        />
        <ul v-else class="comparison-list">
          <li v-for="comparison in comparisons" :key="comparison.id" class="comparison-item">
            <div class="comparison-main">
              <span class="comparison-name">{{ comparison.name }}</span>
              <span class="comparison-meta">
                {{ comparison.property_ids.length }} 套房源 · {{ comparison.dimensions.length }} 个比较项目
              </span>
            </div>
            <el-button size="small" type="primary" plain @click="emit('open', comparison.id)">
              打开
            </el-button>
          </li>
        </ul>
      </section>

      <section class="create-section" aria-label="创建比较方案">
        <h4 class="section-title">新建比较方案</h4>
        <div class="form-row">
          <label class="form-label" for="comparison-name">方案名称</label>
          <el-input
            id="comparison-name"
            v-model="name"
            maxlength="80"
            show-word-limit
            placeholder="例如：徐汇两套对比"
          />
        </div>
        <p class="field-label">参与房源（可稍后在方案页增删）</p>
        <p v-if="properties.length === 0 && !loading" class="section-empty">
          当前计划暂无房源，无法创建参与房源。
        </p>
        <el-checkbox-group v-else v-model="selectedPropertyIds" class="property-options">
          <el-checkbox
            v-for="property in properties"
            :key="property.id"
            :value="property.id"
            class="property-option"
          >
            <span>{{ property.name }}</span>
            <StatusBadge :text="PROPERTY_STATUS_TEXT[property.status]" />
            <span
              v-if="property.status === 'abandoned' || property.status === 'signed'"
              class="property-note"
            >
              默认不进入新的比较
            </span>
          </el-checkbox>
        </el-checkbox-group>
        <p class="section-note">少于两套房源时仍可创建方案，但生成快照会被拒绝。</p>
        <p v-if="createError !== null" class="field-error">{{ createError }}</p>
      </section>
    </div>

    <template #footer>
      <el-button :disabled="creating" @click="emit('close')">取消</el-button>
      <el-button
        type="primary"
        class="rm-brand-btn"
        :loading="creating"
        :disabled="loading || loadError !== null || name.trim() === ''"
        @click="createComparison"
      >
        创建并打开
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.comparison-start {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.dialog-desc {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.existing-section,
.create-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--rm-border-soft);
}

.section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.state-loading,
.section-empty,
.section-note {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.comparison-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.comparison-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.comparison-main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.comparison-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.comparison-meta {
  font-size: 11px;
  color: var(--rm-text-muted);
}

.form-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.form-label {
  flex-shrink: 0;
  width: 68px;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.field-label {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.property-options {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.property-option {
  display: flex;
  align-items: center;
  gap: 6px;
  height: auto;
  padding: 4px 0;
}

.property-note {
  font-size: 11px;
  color: var(--rm-warning);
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
