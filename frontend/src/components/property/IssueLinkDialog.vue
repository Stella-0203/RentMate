<script setup lang="ts">
/**
 * F01 问题依据新增（M09）
 *
 * 契约：POST /issues/{iid}/links
 *   body {target_type, target_id}；target_type 五值：
 *   information_item / material / viewing_record / extracted_claim / verification_item。
 *
 * 业务边界：
 *   - 只列出当前房源/计划内真实可读取的来源对象；
 *   - 已存在的依据不重复提交（服务端 409 仍兜底）；
 *   - 不提供契约外的依据类型，不伪造 label（label 由服务端写入）。
 */
import { computed, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError, isConflictError, isNotFoundError } from "../../utils/errors"
import {
  CLAIM_DISPOSITION_TEXT,
  CLAIM_TYPE_TEXT,
  ISSUE_LINK_TARGET_TYPE_TEXT,
  ITEM_CONFIRM_STATUS_TEXT,
  MATERIAL_PARSE_STATUS_TEXT,
  VERIFICATION_ITEM_CODE_TEXT,
} from "../../types/enums"
import type {
  Claim,
  Communication,
  Issue,
  IssueLink,
  IssueLinkTargetType,
  Item,
  Material,
  VerificationItem,
  VerificationTask,
  VerificationTaskSummary,
  Viewing,
} from "../../types/api"

const props = defineProps<{
  open: boolean
  issueId: string
  pid: string
  existingLinks: readonly IssueLink[]
  /** 从详情页的具体入口打开时，直接定位到该依据类型 */
  initialTargetType?: IssueLinkTargetType | null
}>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "linked"): void
}>()

interface LinkTargetOption {
  id: string
  label: string
  description: string
}

const TARGET_TYPE_LABELS: Record<IssueLinkTargetType, string> = {
  information_item: "房源档案信息",
  material: "相关材料",
  viewing_record: "看房记录",
  extracted_claim: "观察 / 沟通条目",
  verification_item: "合同核对项",
}

const TARGET_TYPE_OPTIONS = (
  Object.keys(ISSUE_LINK_TARGET_TYPE_TEXT) as IssueLinkTargetType[]
).map((value) => ({ value, label: TARGET_TYPE_LABELS[value] }))

const targetType = ref<IssueLinkTargetType | "">("")
const targetId = ref("")
const options = ref<LinkTargetOption[]>([])
const optionsLoading = ref(false)
const optionsError = ref<string | null>(null)
const submitting = ref(false)
const submitError = ref<string | null>(null)

const optionCache = new Map<IssueLinkTargetType, LinkTargetOption[]>()
let optionsSeq = 0

const targetTypeLabel = computed(() =>
  targetType.value === "" ? "" : TARGET_TYPE_LABELS[targetType.value],
)

const existingKeys = computed(
  () =>
    new Set(
      props.existingLinks
        .filter(
          (link): link is IssueLink & { target_type: IssueLinkTargetType; target_id: string } =>
            link.target_type !== undefined && link.target_id !== undefined,
        )
        .map((link) => `${link.target_type}:${link.target_id}`),
    ),
)

function formatDateTime(iso: string | undefined): string {
  if (iso === undefined || iso === "") {
    return ""
  }
  return iso.replace("T", " ").slice(0, 16)
}

function snippet(text: string, length = 32): string {
  const trimmed = text.trim()
  return trimmed.length > length ? `${trimmed.slice(0, length)}…` : trimmed
}

function isLinked(option: LinkTargetOption): boolean {
  return (
    targetType.value !== "" && existingKeys.value.has(`${targetType.value}:${option.id}`)
  )
}

function resetState(): void {
  targetType.value = ""
  targetId.value = ""
  options.value = []
  optionsLoading.value = false
  optionsError.value = null
  submitError.value = null
  submitting.value = false
  optionCache.clear()
  optionsSeq += 1
}

async function fetchViewingClaims(): Promise<LinkTargetOption[]> {
  const response = await apiRequest<{ items: Viewing[] }>({
    path: `/properties/${props.pid}/viewings`,
  })
  if (response.body === null) {
    throw new Error("看房记录响应为空，请重试")
  }
  const batches = await Promise.all(
    response.body.items.map(async (viewing) => {
      const claimsResponse = await apiRequest<{ items: Claim[] }>({
        path: `/viewings/${viewing.id}/claims`,
      })
      if (claimsResponse.body === null) {
        throw new Error("看房候选条目响应为空，请重试")
      }
      return claimsResponse.body.items.map((claim) => ({
        id: claim.id,
        label: snippet(claim.content ?? claim.excerpt ?? "看房候选条目"),
        description: `${CLAIM_TYPE_TEXT[claim.claim_type]} · ${
          CLAIM_DISPOSITION_TEXT[claim.disposition]
        } · 看房 ${formatDateTime(viewing.viewed_at)}`,
      }))
    }),
  )
  return batches.flat()
}

async function fetchCommunicationClaims(): Promise<LinkTargetOption[]> {
  const response = await apiRequest<{ items: Communication[] }>({
    path: `/properties/${props.pid}/communications`,
  })
  if (response.body === null) {
    throw new Error("沟通列表响应为空，请重试")
  }
  const batches = await Promise.all(
    response.body.items.map(async (communication) => {
      const claimsResponse = await apiRequest<{ items: Claim[] }>({
        path: `/communications/${communication.id}/claims`,
      })
      if (claimsResponse.body === null) {
        throw new Error("沟通候选条目响应为空，请重试")
      }
      return claimsResponse.body.items.map((claim) => ({
        id: claim.id,
        label: snippet(claim.content ?? claim.excerpt ?? "沟通候选条目"),
        description: `${CLAIM_TYPE_TEXT[claim.claim_type]} · ${
          CLAIM_DISPOSITION_TEXT[claim.disposition]
        } · 沟通 ${formatDateTime(communication.occurred_at)}`,
      }))
    }),
  )
  return batches.flat()
}

async function fetchVerificationItems(): Promise<LinkTargetOption[]> {
  const response = await apiRequest<{ items: VerificationTaskSummary[] }>({
    path: `/properties/${props.pid}/verifications`,
  })
  if (response.body === null) {
    throw new Error("核对任务列表响应为空，请重试")
  }
  const tasks = await Promise.all(
    response.body.items.map(async (summary) => {
      const taskResponse = await apiRequest<VerificationTask>({
        path: `/verifications/${summary.id}`,
      })
      if (taskResponse.body === null) {
        throw new Error("核对任务详情响应为空，请重试")
      }
      return taskResponse.body.items.map((item: VerificationItem) => ({
        id: item.id,
        label: `${VERIFICATION_ITEM_CODE_TEXT[item.item_code]} · ${
          item.excerpt?.trim() || item.display_hint?.trim() || "暂无摘录"
        }`,
        description: `任务 #${summary.id.slice(0, 8)}`,
      }))
    }),
  )
  return tasks.flat()
}

async function fetchTargetOptions(type: IssueLinkTargetType): Promise<LinkTargetOption[]> {
  if (type === "information_item") {
    const items = await fetchAllPages<Item>(`/properties/${props.pid}/items`, () => true)
    return (items ?? []).map((item) => ({
      id: item.id,
      label: item.name,
      description: `${item.category} · ${ITEM_CONFIRM_STATUS_TEXT[item.confirm_status]}`,
    }))
  }

  if (type === "material") {
    const materials = await fetchAllPages<Material>(
      `/properties/${props.pid}/materials`,
      () => true,
    )
    return (materials ?? [])
      .filter((material) => !material.is_deleted)
      .map((material) => ({
        id: material.id,
        label: material.original_filename,
        description: MATERIAL_PARSE_STATUS_TEXT[material.parse_status],
      }))
  }

  if (type === "viewing_record") {
    const response = await apiRequest<{ items: Viewing[] }>({
      path: `/properties/${props.pid}/viewings`,
    })
    if (response.body === null) {
      throw new Error("看房记录响应为空，请重试")
    }
    return response.body.items.map((viewing) => ({
      id: viewing.id,
      label: `看房 ${formatDateTime(viewing.viewed_at)}`,
      description: viewing.remark?.trim() ?? "",
    }))
  }

  if (type === "extracted_claim") {
    const [viewingClaims, communicationClaims] = await Promise.all([
      fetchViewingClaims(),
      fetchCommunicationClaims(),
    ])
    return [...viewingClaims, ...communicationClaims]
  }

  return fetchVerificationItems()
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
  submitError.value = null
  void loadTargetOptions()
}

async function submit(): Promise<void> {
  if (
    targetType.value === "" ||
    targetId.value === "" ||
    submitting.value ||
    optionsLoading.value
  ) {
    return
  }
  if (existingKeys.value.has(`${targetType.value}:${targetId.value}`)) {
    submitError.value = "该依据已关联，无需重复添加。"
    return
  }
  submitting.value = true
  submitError.value = null
  try {
    const response = await apiRequest<null>({
      method: "POST",
      path: `/issues/${props.issueId}/links`,
      body: {
        target_type: targetType.value,
        target_id: targetId.value,
      },
    })
    if (response.status !== 201) {
      submitError.value = "依据关联响应异常，请刷新问题详情确认。"
      return
    }
    ElMessage.success("已新增问题依据")
    emit("linked")
    emit("close")
  } catch (error) {
    if (isConflictError(error)) {
      submitError.value = "该依据已关联，未重复写入。"
    } else if (isNotFoundError(error)) {
      submitError.value = "目标不存在或不属于当前计划，无法关联。"
    } else {
      submitError.value = describeApiError(error)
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
      if (props.initialTargetType !== undefined && props.initialTargetType !== null) {
        targetType.value = props.initialTargetType
        onTargetTypeChange()
      }
    }
  },
  { immediate: true },
)
</script>

<template>
  <el-dialog
    :model-value="props.open"
    title="添加相关问题依据"
    :width="'min(92vw, 600px)'"
    :top="'6vh'"
    @update:model-value="onVisibleChange"
  >
    <div class="issue-link-dialog">
      <p class="dialog-desc">
        选择要关联到这个问题上的内容。只列出当前房源/计划里真实存在的材料、看房记录或档案信息。
      </p>

      <div class="form-row">
        <label class="form-label" for="issue-link-type">关联什么</label>
        <el-select
          id="issue-link-type"
          v-model="targetType"
          placeholder="选择要关联的内容类型"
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

      <div class="form-row">
        <label class="form-label" for="issue-link-target">来源对象</label>
        <el-select
          id="issue-link-target"
          v-model="targetId"
          class="full-select"
          filterable
          :loading="optionsLoading"
          :disabled="targetType === '' || optionsLoading || optionsError !== null"
          placeholder="选择要关联的具体内容"
        >
          <el-option
            v-for="option in options"
            :key="option.id"
            :label="option.label"
            :value="option.id"
            :disabled="isLinked(option)"
          >
            <span>{{ option.label }}</span>
            <span class="option-desc">
              {{ isLinked(option) ? "已关联" : option.description }}
            </span>
          </el-option>
        </el-select>
      </div>

      <p v-if="optionsError !== null" class="field-error">{{ optionsError }}</p>
      <p
        v-else-if="targetType !== '' && !optionsLoading && options.length === 0"
        class="section-empty"
      >
        暂无可关联的{{ targetTypeLabel }}。
      </p>
      <p v-if="submitError !== null" class="field-error">{{ submitError }}</p>
    </div>

    <template #footer>
      <el-button :disabled="submitting" @click="emit('close')">取消</el-button>
      <el-button
        type="primary"
        class="rm-brand-btn"
        :loading="submitting"
        :disabled="
          targetType === '' ||
          targetId === '' ||
          optionsLoading ||
          optionsError !== null
        "
        @click="submit"
      >
        新增依据
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.issue-link-dialog {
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

.section-empty {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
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
