<script setup lang="ts">
/**
 * F19 材料删除影响确认弹窗
 *
 * 删除前必须实时读取 GET /materials/{mid}/impact：
 *   - links 为空显示空数组，计数 0 显示 0；
 *   - 请求失败/404 不显示“无影响”，并禁止删除；
 *   - 用户确认后才 DELETE；删除成功才由父组件刷新列表。
 * 不自行推断删除会清除哪些数据，不提前把材料标记为已删除。
 */
import { computed, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import { MATERIAL_LINK_TARGET_TYPE_TEXT } from "../../types/enums"
import StatusBadge from "../StatusBadge.vue"
import type { Material, MaterialImpact, MaterialLink } from "../../types/api"

const props = defineProps<{ material: Material | null }>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "deleted", materialId: string): void
  (event: "refresh"): void
}>()

const impact = ref<MaterialImpact | null>(null)
const loading = ref(false)
const error = ref<string | null>(null)
const deleting = ref(false)
const deleteError = ref<string | null>(null)

const isDeleted = computed(() => props.material?.is_deleted === true)
const canDelete = computed(
  () =>
    props.material !== null &&
    !props.material.is_deleted &&
    impact.value !== null &&
    !loading.value &&
    error.value === null,
)

let impactSeq = 0

function linkLabel(link: MaterialLink): string {
  const label = link.label?.trim() ?? ""
  if (label !== "") {
    return label
  }
  return `${MATERIAL_LINK_TARGET_TYPE_TEXT[link.target_type]} #${link.target_id.slice(0, 8)}`
}

function resetState(): void {
  impact.value = null
  loading.value = false
  error.value = null
  deleting.value = false
  deleteError.value = null
}

async function loadImpact(): Promise<void> {
  const material = props.material
  if (material === null) {
    return
  }
  impactSeq += 1
  const seq = impactSeq
  loading.value = true
  error.value = null
  try {
    const response = await apiRequest<MaterialImpact>({
      path: `/materials/${material.id}/impact`,
    })
    if (seq !== impactSeq) {
      return
    }
    if (response.body === null) {
      error.value = "删除影响预查响应为空，请重试"
      return
    }
    impact.value = response.body
  } catch (err) {
    if (seq !== impactSeq) {
      return
    }
    error.value = isNotFoundError(err)
      ? "材料不存在或不可访问（可能已被删除）。"
      : describeApiError(err)
  } finally {
    if (seq === impactSeq) {
      loading.value = false
    }
  }
}

async function confirmDelete(): Promise<void> {
  const material = props.material
  if (material === null || deleting.value || loading.value || error.value !== null) {
    return
  }
  deleting.value = true
  deleteError.value = null
  try {
    await apiRequest<null>({
      method: "DELETE",
      path: `/materials/${material.id}`,
    })
    ElMessage.success("材料已删除；原文不可再查看")
    emit("deleted", material.id)
    emit("close")
  } catch (err) {
    if (isNotFoundError(err)) {
      deleteError.value = "材料不存在或不可访问（可能已被删除）。"
      emit("refresh")
    } else {
      deleteError.value = describeApiError(err)
    }
  } finally {
    deleting.value = false
  }
}

function onVisibleChange(visible: boolean): void {
  if (!visible && !deleting.value) {
    emit("close")
  }
}

watch(
  () => props.material?.id,
  (id) => {
    if (id === undefined) {
      resetState()
      return
    }
    resetState()
    void loadImpact()
  },
  { immediate: true },
)
</script>

<template>
  <el-dialog
    :model-value="props.material !== null"
    title="删除材料"
    :width="'min(92vw, 560px)'"
    :top="'6vh'"
    @update:model-value="onVisibleChange"
  >
    <div v-if="props.material !== null" class="delete-dialog">
      <p class="dialog-context">材料：{{ props.material.original_filename }}</p>
      <p class="dialog-hint">
        删除前会读取真实删除影响；确认后材料进入墓碑状态，原文不可再查看，已确认的档案值保持不变。
      </p>

      <p v-if="loading" class="section-loading">正在读取删除影响…</p>

      <template v-else-if="error !== null">
        <el-alert type="error" :title="error" show-icon :closable="false">
          <el-button size="small" @click="loadImpact">重试</el-button>
        </el-alert>
        <p class="section-empty">影响未知，未执行删除。</p>
      </template>

      <template v-else-if="impact !== null">
        <section class="impact-section" aria-label="关联到哪里">
          <h4 class="section-title">关联到哪里</h4>
          <p v-if="impact.links.length === 0" class="section-empty">当前没有有效关联到哪里。</p>
          <ul v-else class="link-list">
            <li v-for="link in impact.links" :key="`${link.target_type}-${link.target_id}`" class="link-row">
              <StatusBadge :text="MATERIAL_LINK_TARGET_TYPE_TEXT[link.target_type]" />
              <span class="link-label">{{ linkLabel(link) }}</span>
            </li>
          </ul>
        </section>

        <section class="impact-section" aria-label="删除后的影响">
          <h4 class="section-title">删除后的影响</h4>
          <ul class="count-list">
            <li>删除后需要清空内容的待确认信息（只有这份材料支撑）：{{ impact.affected_items.will_clear }} 项</li>
            <li>删除后仍保留的信息（有其他来源，或已经确认/待复核）：{{ impact.affected_items.will_keep }} 项</li>
            <li>受影响的来源记录：{{ impact.will_clear_assertions }} 条</li>
          </ul>
          <el-alert
            v-if="impact.affected_items.will_clear > 0"
            type="warning"
            title="删除后未确认候选值将被清除；已确认值保持不变。"
            show-icon
            :closable="false"
          />
        </section>
      </template>

      <p v-if="deleteError !== null" class="field-error">{{ deleteError }}</p>

      <div v-if="isDeleted" class="deleted-note">
        该材料已经删除，无需再次删除。
      </div>
    </div>

    <template #footer>
      <el-button :disabled="deleting" @click="emit('close')">取消</el-button>
      <el-button
        type="danger"
        :loading="deleting"
        :disabled="!canDelete"
        @click="confirmDelete"
      >
        删除材料
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.delete-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.dialog-context {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.dialog-hint {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.section-loading,
.section-empty {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.impact-section {
  padding-top: 10px;
  border-top: 1px solid var(--rm-border-soft);
}

.section-title {
  margin: 0 0 6px;
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.link-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.link-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.link-label {
  font-size: 13px;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.count-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.8;
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.deleted-note {
  padding: 8px 10px;
  border: 1px solid #fca5a5;
  border-radius: var(--rm-radius);
  background: var(--rm-danger-soft);
  color: var(--rm-danger);
  font-size: 12px;
}
</style>
