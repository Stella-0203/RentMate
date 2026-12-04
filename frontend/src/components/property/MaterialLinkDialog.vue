<script setup lang="ts">
/**
 * F17 材料关联弹窗
 *
 * 当前引用：GET /materials/{mid}/impact（契约唯一暴露 links 的接口；无独立 GET links）。
 * 建立引用：POST /materials/{mid}/links（property 已由上传自动关联，不在本弹窗重复调用）。
 * 不提供解除引用按钮（本期方案）。
 *
 * 删除材料能否重新关联仍待业务确认：本弹窗不增加禁止性守卫，
 * 对已删除材料给出提示，实际结果以接口响应为准。
 */
import { computed, reactive, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isConflictError, isNotFoundError, isValidationError } from "../../utils/errors"
import { MATERIAL_LINK_TARGET_TYPE_TEXT, ISSUE_STATUS_TEXT } from "../../types/enums"
import StatusBadge from "../StatusBadge.vue"
import type {
  Communication,
  Issue,
  Material,
  MaterialImpact,
  MaterialLink,
  MaterialLinkTargetType,
  VerificationTaskSummary,
  Viewing,
} from "../../types/api"

const props = defineProps<{
  material: Material | null
  pid: string
}>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "changed"): void
}>()

interface LinkTargetOption {
  id: string
  label: string
  description: string
}

const TARGET_TYPE_OPTIONS = (
  Object.entries(MATERIAL_LINK_TARGET_TYPE_TEXT) as [MaterialLinkTargetType, string][]
)
  .filter(([value]) => value !== "property")
  .map(([value, label]) => ({ value, label }))

const impact = ref<MaterialImpact | null>(null)
const impactLoading = ref(false)
const impactError = ref<string | null>(null)

const targetType = ref<MaterialLinkTargetType | "">("")
const targetId = ref("")
const options = ref<LinkTargetOption[]>([])
const optionsLoading = ref(false)
const optionsError = ref<string | null>(null)

const adding = ref(false)
const addError = ref<string | null>(null)

const optionCache = new Map<MaterialLinkTargetType, LinkTargetOption[]>()

let impactSeq = 0
let optionsSeq = 0

const isDeleted = computed(() => props.material?.is_deleted === true)
const targetTypeLabel = computed(() =>
  targetType.value === "" ? "" : MATERIAL_LINK_TARGET_TYPE_TEXT[targetType.value],
)

function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

function snippet(text: string, length = 24): string {
  const trimmed = text.trim()
  return trimmed.length > length ? `${trimmed.slice(0, length)}…` : trimmed
}

function linkLabel(link: MaterialLink): string {
  const label = link.label?.trim() ?? ""
  if (label !== "") {
    return label
  }
  return `${MATERIAL_LINK_TARGET_TYPE_TEXT[link.target_type]} #${link.target_id.slice(0, 8)}`
}

function resetState(): void {
  impact.value = null
  impactError.value = null
  impactLoading.value = false
  targetType.value = ""
  targetId.value = ""
  options.value = []
  optionsError.value = null
  optionsLoading.value = false
  addError.value = null
  adding.value = false
  optionCache.clear()
}

async function loadImpact(): Promise<void> {
  const material = props.material
  if (material === null) {
    return
  }
  impactSeq += 1
  const seq = impactSeq
  impactLoading.value = true
  impactError.value = null
  try {
    const response = await apiRequest<MaterialImpact>({
      path: `/materials/${material.id}/impact`,
    })
    if (seq !== impactSeq) {
      return
    }
    if (response.body === null) {
      impactError.value = "删除影响预查响应为空，请重试"
      return
    }
    impact.value = response.body
  } catch (error) {
    if (seq !== impactSeq) {
      return
    }
    impactError.value = isNotFoundError(error)
      ? "材料不存在或不可访问。"
      : describeApiError(error)
  } finally {
    if (seq === impactSeq) {
      impactLoading.value = false
    }
  }
}

async function fetchTargetOptions(type: MaterialLinkTargetType): Promise<LinkTargetOption[]> {
  if (type === "communication") {
    const response = await apiRequest<{ items: Communication[] }>({
      path: `/properties/${props.pid}/communications`,
    })
    if (response.body === null) {
      throw new Error("沟通列表响应为空，请重试")
    }
    return response.body.items.map((communication) => ({
      id: communication.id,
      label: communication.counterparty?.trim() || "沟通记录",
      description: formatDateTime(communication.occurred_at),
    }))
  }

  if (type === "viewing_record" || type === "viewing_observation") {
    const response = await apiRequest<{ items: Viewing[] }>({
      path: `/properties/${props.pid}/viewings`,
    })
    if (response.body === null) {
      throw new Error("看房列表响应为空，请重试")
    }
    if (type === "viewing_record") {
      return response.body.items.map((viewing) => ({
        id: viewing.id,
        label: `看房 ${formatDateTime(viewing.viewed_at)}`,
        description: viewing.remark?.trim() ?? "",
      }))
    }
    const observations: LinkTargetOption[] = []
    for (const viewing of response.body.items) {
      for (const observation of viewing.observations ?? []) {
        observations.push({
          id: observation.id,
          label: snippet(observation.content),
          description: `看房 ${formatDateTime(viewing.viewed_at)}`,
        })
      }
    }
    return observations
  }

  if (type === "verification_task") {
    const response = await apiRequest<{ items: VerificationTaskSummary[] }>({
      path: `/properties/${props.pid}/verifications`,
    })
    if (response.body === null) {
      throw new Error("核对任务列表响应为空，请重试")
    }
    return response.body.items.map((task) => ({
      id: task.id,
      label: `核对任务 #${task.id.slice(0, 8)}`,
      description: `状态：${task.status}`,
    }))
  }

  const response = await apiRequest<{ items: Issue[] }>({
    path: `/properties/${props.pid}/issues`,
  })
  if (response.body === null) {
    throw new Error("问题列表响应为空，请重试")
  }
  return response.body.items.map((issue) => ({
    id: issue.id,
    label: issue.title,
    description: ISSUE_STATUS_TEXT[issue.status],
  }))
}

async function loadTargetOptions(): Promise<void> {
  const type = targetType.value
  if (type === "") {
    options.value = []
    return
  }
  const cached = optionCache.get(type)
  if (cached !== undefined) {
    options.value = cached
    optionsError.value = null
    return
  }
  optionsSeq += 1
  const seq = optionsSeq
  optionsLoading.value = true
  optionsError.value = null
  options.value = []
  try {
    const items = await fetchTargetOptions(type)
    if (seq !== optionsSeq) {
      return
    }
    optionCache.set(type, items)
    options.value = items
  } catch (error) {
    if (seq !== optionsSeq) {
      return
    }
    optionsError.value = describeApiError(error)
  } finally {
    if (seq === optionsSeq) {
      optionsLoading.value = false
    }
  }
}

function onTargetTypeChange(): void {
  targetId.value = ""
  addError.value = null
  void loadTargetOptions()
}

async function addLink(): Promise<void> {
  const material = props.material
  if (
    material === null ||
    targetType.value === "" ||
    targetId.value === "" ||
    adding.value ||
    impactLoading.value
  ) {
    return
  }
  adding.value = true
  addError.value = null
  try {
    await apiRequest<null>({
      method: "POST",
      path: `/materials/${material.id}/links`,
      body: {
        target_type: targetType.value,
        target_id: targetId.value,
      },
    })
    ElMessage.success("已建立材料关联")
    targetId.value = ""
    await loadImpact()
    emit("changed")
  } catch (error) {
    if (isConflictError(error)) {
      ElMessage.warning("该关联已存在，未重复建立")
      await loadImpact()
    } else if (isNotFoundError(error)) {
      addError.value = "目标不存在或不属于当前计划，无法关联。"
    } else if (isValidationError(error)) {
      addError.value = describeApiError(error)
    } else {
      addError.value = describeApiError(error)
    }
  } finally {
    adding.value = false
  }
}

function onVisibleChange(visible: boolean): void {
  if (!visible) {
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
    title="材料关联"
    :width="'min(92vw, 580px)'"
    :top="'6vh'"
    @update:model-value="onVisibleChange"
  >
    <div v-if="props.material !== null" class="link-dialog">
      <p class="dialog-context">材料：{{ props.material.original_filename }}</p>

      <el-alert
        v-if="isDeleted"
        type="warning"
        title="该材料已删除；正式契约未明确禁止重新关联，提交结果以接口为准。"
        show-icon
        :closable="false"
      />

      <section class="link-section" aria-label="当前引用">
        <h4 class="section-title">当前引用</h4>
        <p v-if="impactLoading" class="section-loading">正在读取当前引用…</p>
        <el-alert
          v-else-if="impactError !== null"
          type="error"
          :title="impactError"
          show-icon
          :closable="false"
        >
          <el-button size="small" @click="loadImpact">重试</el-button>
        </el-alert>
        <template v-else-if="impact !== null">
          <p v-if="impact.links.length === 0" class="section-empty">当前没有有效引用。</p>
          <ul v-else class="link-list">
            <li v-for="link in impact.links" :key="`${link.target_type}-${link.target_id}`" class="link-row">
              <StatusBadge :text="MATERIAL_LINK_TARGET_TYPE_TEXT[link.target_type]" />
              <span class="link-label">{{ linkLabel(link) }}</span>
              <StatusBadge v-if="link.target_type === 'property'" text="上传自动关联" tone="brand" />
            </li>
          </ul>
        </template>
      </section>

      <section class="link-section" aria-label="建立关联">
        <h4 class="section-title">建立关联</h4>
        <p class="section-desc">
          房源关联由上传自动建立，无需重复提交；可显式关联到沟通、看房、核对任务或问题。
        </p>
        <div class="form-row">
          <label class="form-label" for="material-link-type">目标类型</label>
          <el-select
            id="material-link-type"
            v-model="targetType"
            placeholder="选择目标类型"
            class="full-select"
            @change="onTargetTypeChange"
          >
            <el-option
              v-for="option in TARGET_TYPE_OPTIONS"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </div>
        <div class="form-row target-row">
          <label class="form-label" for="material-link-target">目标</label>
          <el-select
            id="material-link-target"
            v-model="targetId"
            class="full-select"
            filterable
            :loading="optionsLoading"
            :disabled="targetType === '' || optionsLoading || optionsError !== null"
            placeholder="选择要关联的目标"
          >
            <el-option
              v-for="option in options"
              :key="option.id"
              :label="option.label"
              :value="option.id"
            >
              <span>{{ option.label }}</span>
              <span v-if="option.description !== ''" class="option-desc">{{ option.description }}</span>
            </el-option>
          </el-select>
        </div>
        <p v-if="optionsError !== null" class="field-error">{{ optionsError }}</p>
        <p
          v-else-if="targetType !== '' && !optionsLoading && options.length === 0 && optionsError === null"
          class="section-empty"
        >
          暂无可关联的{{ targetTypeLabel }}。
        </p>
        <p v-if="addError !== null" class="field-error">{{ addError }}</p>
        <div class="dialog-actions">
          <el-button
            type="primary"
            class="rm-brand-btn"
            :loading="adding"
            :disabled="
              targetType === '' ||
              targetId === '' ||
              optionsLoading ||
              impactLoading ||
              impactError !== null
            "
            @click="addLink"
          >
            建立关联
          </el-button>
        </div>
      </section>
    </div>

    <template #footer>
      <el-button @click="emit('close')">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.link-dialog {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.dialog-context {
  margin: 0;
  font-size: 13px;
  color: #4b5563;
  overflow-wrap: anywhere;
}

.link-section {
  padding-top: 10px;
  border-top: 1px solid #eef1f5;
}

.section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}

.section-desc {
  margin: 4px 0 10px;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.section-loading,
.section-empty {
  margin: 6px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.link-list {
  margin: 8px 0 0;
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
  color: #1f2937;
  overflow-wrap: anywhere;
}

.form-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.form-label {
  flex-shrink: 0;
  width: 64px;
  font-size: 12px;
  color: #4b5563;
}

.full-select {
  flex: 1;
  min-width: 0;
}

.option-desc {
  margin-left: 8px;
  font-size: 11px;
  color: #9ca3af;
}

.field-error {
  margin: 6px 0 0;
  font-size: 12px;
  color: #b91c1c;
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 10px;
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
