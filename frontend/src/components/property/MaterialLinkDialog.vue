<script setup lang="ts">
/**
 * F17 材料关联弹窗 + F02 解除引用
 *
 * 当前引用：GET /materials/{mid}/impact（契约唯一暴露 links 的接口；无独立 GET links）。
 * 建立引用：POST /materials/{mid}/links（property 已由上传自动关联，不在本弹窗重复调用）。
 *   公开关联目标不含 verification_task：该类型仅由 M08 内部 trusted link 建立，
 *   公开 link API 对该类型 fail-closed（404）；已有 trusted link 只展示、不提供公开解除入口。
 * 解除引用：DELETE /materials/{mid}/links/{target_type}/{target_id}（MAT-10）。
 *   - 解除只断开引用，不删除材料、不删除目标对象；与墓碑删除严格区分；
 *   - 房源引用由上传自动建立，解除后该材料不再出现在本房源材料列表，需谨慎确认。
 *
 * 墓碑材料不能重新建立引用（B-02）：本弹窗对已删除材料只展示提示并关闭关联表单；
 * Mock 同步以 409 拒绝，避免旧材料墓碑重新成为有效来源。
 * 历史看房轮次只读（B-05-2）：可关联目标只列出当前轮，历史轮不出现在选项中。
 */
import { computed, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isConflictError, isNotFoundError, isValidationError } from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { MATERIAL_LINK_TARGET_TYPE_TEXT, ISSUE_STATUS_TEXT } from "../../types/enums"
import StatusBadge from "../StatusBadge.vue"
import type {
  Communication,
  Issue,
  Material,
  MaterialImpact,
  MaterialLink,
  MaterialLinkTargetType,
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

/**
 * 公开材料关联可选目标：不含 property（上传自动关联）与 verification_task
 * （仅 M08 trusted link 内部建立，公开 API fail-closed）。
 */
const TARGET_TYPE_OPTIONS = (
  Object.entries(MATERIAL_LINK_TARGET_TYPE_TEXT) as [MaterialLinkTargetType, string][]
)
  .filter(([value]) => value !== "property" && value !== "verification_task")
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
const unlinkingKey = ref<string | null>(null)
const unlinkError = ref<string | null>(null)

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

/** 当前轮 = 最新一次看房；时间相同或无法解析时，以数组中更晚创建的一条为准 */
function latestViewing(list: Viewing[]): Viewing | null {
  let latest: Viewing | null = null
  let latestTime = Number.NEGATIVE_INFINITY
  for (const viewing of list) {
    const time = Date.parse(viewing.viewed_at)
    if (latest === null || (Number.isFinite(time) && time >= latestTime)) {
      latest = viewing
      latestTime = Number.isFinite(time) ? time : latestTime
    }
  }
  return latest
}

function linkLabel(link: MaterialLink): string {
  const label = link.label?.trim() ?? ""
  if (label !== "") {
    return label
  }
  return `${MATERIAL_LINK_TARGET_TYPE_TEXT[link.target_type]} #${link.target_id.slice(0, 8)}`
}

function linkKey(link: MaterialLink): string {
  return `${link.target_type}:${link.target_id}`
}

/**
 * verification_task 引用由 M08 内部 trusted link 建立，公开用户没有解除权限；
 * 仅展示关联，不渲染公开解除入口。
 */
function isTrustedLink(link: MaterialLink): boolean {
  return link.target_type === "verification_task"
}

function unlinkImpactText(link: MaterialLink): string {
  const target = MATERIAL_LINK_TARGET_TYPE_TEXT[link.target_type]
  if (link.target_type === "property") {
    return (
      `将解除本材料与房源「${linkLabel(link)}」的引用。解除后该材料不再出现在本房源材料列表，` +
      "但材料本身不会被删除。当前契约没有按计划查询未关联材料的能力，解除后无法在本页自动找回该材料；" +
      "如需继续使用，只能从其他仍引用该材料的入口打开，或重新上传文件。"
    )
  }
  return (
    `将解除本材料与${target}「${linkLabel(link)}」的引用。` +
    `材料本身和${target}都不会被删除。`
  )
}

/** 解除引用：只断开 material_link，不删除材料、不清档案值、不碰墓碑 */
async function unlinkLink(link: MaterialLink): Promise<void> {
  const material = props.material
  if (
    material === null ||
    material.is_deleted ||
    isTrustedLink(link) ||
    unlinkingKey.value !== null ||
    adding.value
  ) {
    return
  }
  const confirmed = await confirmAction({
    title: "解除材料引用",
    message:
      `${unlinkImpactText(link)}\n\n` +
      "解除引用不是删除材料，也不会清除已确认的档案值；如需彻底移除材料，请使用材料删除入口。",
    confirmText: "解除引用",
    cancelText: "取消",
  })
  if (!confirmed) {
    return
  }
  const key = linkKey(link)
  unlinkingKey.value = key
  unlinkError.value = null
  try {
    const response = await apiRequest<null>({
      method: "DELETE",
      path: `/materials/${material.id}/links/${link.target_type}/${link.target_id}`,
    })
    if (response.status !== 204) {
      unlinkError.value = "解除引用响应异常，请刷新后确认。"
      return
    }
    ElMessage.success("已解除材料引用（材料本身未删除）")
    await loadImpact()
    emit("changed")
  } catch (error) {
    if (isNotFoundError(error)) {
      ElMessage.warning("该引用已不存在，已刷新当前引用")
      await loadImpact()
    } else {
      unlinkError.value = describeApiError(error)
    }
  } finally {
    unlinkingKey.value = null
  }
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
  unlinkingKey.value = null
  unlinkError.value = null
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
    const current = latestViewing(response.body.items)
    if (current === null) {
      return []
    }
    // 历史轮次只读：只允许把材料关联到当前轮，历史轮不出现在可选目标中。
    if (type === "viewing_record") {
      return [
        {
          id: current.id,
          label: `看房 ${formatDateTime(current.viewed_at)}`,
          description: current.remark?.trim() ?? "",
        },
      ]
    }
    return (current.observations ?? []).map((observation) => ({
      id: observation.id,
      label: snippet(observation.content),
      description: `看房 ${formatDateTime(current.viewed_at)}`,
    }))
  }

  if (type === "verification_task") {
    // 公开关联不开放该类型；仅在类型被外部注入时安全返回空列表。
    return []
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
    material.is_deleted ||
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
        title="该材料已删除，不能重新建立引用。"
        show-icon
        :closable="false"
      >
        <p class="deleted-hint">
          旧材料只保留墓碑记录，不能恢复为有效来源。如需重新提供，请重新上传同一文件；
          上传会创建新的材料记录，新材料的信息重新进入候选确认流程。
        </p>
      </el-alert>

      <section class="link-section" aria-label="当前引用">
        <h4 class="section-title">当前引用</h4>
        <p class="section-desc">
          解除引用只断开材料与目标的关联，不删除材料，也不清除已确认档案值；
          与“删除材料（墓碑）”不是同一操作。
        </p>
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
              <StatusBadge
                v-if="isTrustedLink(link)"
                text="核对任务自动关联"
                tone="brand"
              />
              <el-button
                v-if="!isTrustedLink(link)"
                size="small"
                text
                type="danger"
                :loading="unlinkingKey === linkKey(link)"
                :disabled="unlinkingKey !== null || isDeleted"
                @click="unlinkLink(link)"
              >
                解除引用
              </el-button>
            </li>
          </ul>
          <p v-if="unlinkError !== null" class="field-error">{{ unlinkError }}</p>
        </template>
      </section>

      <section v-if="!isDeleted" class="link-section" aria-label="建立关联">
        <h4 class="section-title">建立关联</h4>
        <p class="section-desc">
          房源关联由上传自动建立，无需重复提交；可显式关联到沟通、看房或问题。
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
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.link-section {
  padding-top: 10px;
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

.section-loading,
.section-empty {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.deleted-hint {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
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
  color: var(--rm-text-strong);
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

.field-error {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-danger);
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
