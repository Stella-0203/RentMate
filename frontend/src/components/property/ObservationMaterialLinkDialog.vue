<script setup lang="ts">
/**
 * F03 观察级材料关联（M05）
 *
 * 契约：POST /materials/{mid}/links
 *   body {target_type: "viewing_observation", target_id: 观察 id}。
 * 边界：
 *   - 只关联到单条观察，不能退化为房源级或看房记录级关联；
 *   - 只列出当前房源的有效材料；墓碑材料不能成为新来源；
 *   - 重复关联按 409 处理，不重复写入；
 *   - 历史轮次只读，不提供本入口。
 */
import { computed, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import {
  describeApiError,
  isConflictError,
  isNotFoundError,
} from "../../utils/errors"
import { formatMaterialSize } from "../../utils/materials"
import EmptyState from "../EmptyState.vue"
import type { Material, ViewingObservation } from "../../types/api"

const props = defineProps<{
  open: boolean
  pid: string
  viewingId: string
  observation: ViewingObservation | null
  readOnly?: boolean
}>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "linked"): void
}>()

const materials = ref<Material[]>([])
const loading = ref(false)
const loadError = ref<string | null>(null)
const selectedIds = ref<string[]>([])
const submitting = ref(false)
const submitError = ref<string | null>(null)

let loadSeq = 0

const selectableMaterials = computed(() =>
  materials.value.filter((material) => !material.is_deleted),
)

function observationText(): string {
  const content = props.observation?.content.trim() ?? ""
  return content.length > 60 ? `${content.slice(0, 60)}…` : content
}

function resetState(): void {
  selectedIds.value = []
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

async function submit(): Promise<void> {
  const observation = props.observation
  if (
    observation === null ||
    props.readOnly === true ||
    submitting.value ||
    selectedIds.value.length === 0
  ) {
    return
  }
  submitting.value = true
  submitError.value = null
  let linkedCount = 0
  let conflictCount = 0
  const failures: string[] = []
  try {
    for (const materialId of selectedIds.value) {
      try {
        const response = await apiRequest<null>({
          method: "POST",
          path: `/materials/${materialId}/links`,
          body: {
            target_type: "viewing_observation",
            target_id: observation.id,
          },
        })
        if (response.status === 201) {
          linkedCount += 1
        }
      } catch (error) {
        if (isConflictError(error)) {
          conflictCount += 1
        } else if (isNotFoundError(error)) {
          failures.push("目标材料或观察不存在/不属于当前计划")
        } else {
          failures.push(describeApiError(error))
        }
      }
    }
    if (failures.length > 0) {
      submitError.value = `部分关联失败：${failures[0]}`
      return
    }
    const parts: string[] = []
    if (linkedCount > 0) {
      parts.push(`已关联 ${linkedCount} 个材料`)
    }
    if (conflictCount > 0) {
      parts.push(`${conflictCount} 个材料此前已关联，未重复写入`)
    }
    ElMessage.success(parts.join("；") || "没有需要新增的关联")
    emit("linked")
    emit("close")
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
  () => [props.open, props.observation?.id] as const,
  ([open]) => {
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
    title="关联材料到观察"
    :width="'min(92vw, 560px)'"
    :top="'6vh'"
    @update:model-value="onVisibleChange"
  >
    <div class="observation-link">
      <p class="dialog-desc">
        把已有材料关联到这条观察，用于证明现场观察的来源；不会把观察内容自动当作已确认事实，
        也不会关联到整套房源或其他观察。
      </p>
      <p v-if="props.observation !== null" class="observation-context">
        观察：{{ observationText() }}
      </p>

      <el-alert
        v-if="props.readOnly === true"
        type="warning"
        title="历史轮次只读，不能新增观察级材料关联。"
        show-icon
        :closable="false"
      />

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
        title="暂无可关联材料"
        description="请先在材料页签上传文件或粘贴文本，再回到观察记录关联。"
        compact
      />
      <template v-else>
        <p class="field-label">选择材料（可多选）</p>
        <el-select
          v-model="selectedIds"
          multiple
          filterable
          class="material-select"
          placeholder="选择要关联到该观察的材料"
          :disabled="props.readOnly === true"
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
        <p class="section-note">
          若材料此前已关联到该观察，提交时会提示“已关联”，不会重复写入。
        </p>
      </template>

      <p v-if="submitError !== null" class="field-error">{{ submitError }}</p>
    </div>

    <template #footer>
      <el-button :disabled="submitting" @click="emit('close')">取消</el-button>
      <el-button
        type="primary"
        class="rm-brand-btn"
        :loading="submitting"
        :disabled="
          props.readOnly === true ||
          loading ||
          loadError !== null ||
          selectedIds.length === 0
        "
        @click="submit"
      >
        关联到该观察
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.observation-link {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.dialog-desc {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.observation-context {
  margin: 0;
  padding: 8px 10px;
  border-left: 2px solid var(--rm-primary-border);
  background: var(--rm-primary-soft);
  font-size: 12px;
  color: var(--rm-text);
  line-height: 1.6;
}

.state-loading {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.field-label {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.material-select {
  width: 100%;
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

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}
</style>
