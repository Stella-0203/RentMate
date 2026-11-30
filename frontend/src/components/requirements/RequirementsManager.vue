<script setup lang="ts">
/**
 * F08 需求管理（Day 1；承载于 F06 计划工作台内部，不新增路由）
 *
 * 职责：
 *   - 独立拉取当前计划全部需求（size=100 循环，不假设首页含全部）；
 *   - 新增 / 编辑 / 暂搁 / 删除四条写路径，全部经契约接口：
 *       POST /plans/{planId}/requirements
 *       PATCH /requirements/{rid}（编辑仅开放 name/content/kind/importance；
 *         暂搁仅提交 status=shelved；本期不提供恢复）
 *       DELETE /requirements/{rid}（软删除，列表不再展示）
 *   - 422 details 映射到表单项；409/网络错误整体提示，不吞错；
 *   - 成功后重新拉取列表，计数与分组以服务端数据为准；
 *   - 返回父级计划工作台由 back 事件触发（父级负责刷新摘要与计划计数）。
 *
 * 边界：
 *   - 不修改 dimension/unit/operator/value_*（编辑表单中维度只读）；
 *   - 不展示"恢复暂搁"操作（契约 shelved→active 返回 409）；
 *   - 不计算"符合/不符合"，不调用比较接口。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from "vue"
import { ElMessage } from "element-plus"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isValidationError } from "../../utils/errors"
import { applyServerFieldErrors, clearFieldErrors } from "../../utils/form-errors"
import { confirmAction } from "../../utils/confirm"
import { fetchAllPages } from "../../utils/paging"
import EmptyState from "../EmptyState.vue"
import EntryCard from "../EntryCard.vue"
import StatusBadge from "../StatusBadge.vue"
import {
  REQUIREMENT_IMPORTANCE_TEXT,
  REQUIREMENT_KIND_TEXT,
  REQUIREMENT_STATUS_TEXT,
} from "../../types/enums"
import type { Requirement, RequirementImportance, RequirementKind } from "../../types/api"

const props = defineProps<{
  planId: string
  planName: string
}>()

const emit = defineEmits<{ back: [] }>()

/* ---------------------------------------------------------------------------
 * 列表加载（独立请求序号 + 卸载标记）
 * ------------------------------------------------------------------------- */

const requirements = ref<Requirement[]>([])
const loading = ref(false)
const loadError = ref<string | null>(null)

let requestSeq = 0
let disposed = false

async function loadRequirements(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  loading.value = true
  loadError.value = null
  try {
    const items = await fetchAllPages<Requirement>(
      `/plans/${props.planId}/requirements`,
      () => !disposed && seq === requestSeq,
    )
    if (items === null || disposed || seq !== requestSeq) {
      return
    }
    // 元素浅拷贝：与 Mock 内存库活引用解耦
    requirements.value = items.map((item) => ({ ...item }))
  } catch (error) {
    if (disposed || seq !== requestSeq) {
      return
    }
    requirements.value = []
    loadError.value = describeApiError(error)
  } finally {
    if (!disposed && seq === requestSeq) {
      loading.value = false
    }
  }
}

onMounted(() => {
  void loadRequirements()
})

onBeforeUnmount(() => {
  disposed = true
  requestSeq += 1
})

/* ---------------------------------------------------------------------------
 * 派生分组与计数
 * ------------------------------------------------------------------------- */

const activeRequirements = computed(() =>
  requirements.value.filter((requirement) => requirement.status === "active"),
)
const shelvedRequirements = computed(() =>
  requirements.value.filter((requirement) => requirement.status === "shelved"),
)
const activeHardRequirements = computed(() =>
  activeRequirements.value.filter((requirement) => requirement.kind === "hard"),
)
const activePreferenceRequirements = computed(() =>
  activeRequirements.value.filter((requirement) => requirement.kind === "preference"),
)
const summary = computed(() => ({
  active: activeRequirements.value.length,
  hard: activeHardRequirements.value.length,
  preference: activePreferenceRequirements.value.length,
  shelved: shelvedRequirements.value.length,
}))

function kindTone(kind: RequirementKind): "brand" | "neutral" {
  return kind === "hard" ? "brand" : "neutral"
}

function importanceText(requirement: Requirement): string {
  if (requirement.importance === null || requirement.importance === undefined) {
    return "未填写"
  }
  return REQUIREMENT_IMPORTANCE_TEXT[requirement.importance]
}

/* ---------------------------------------------------------------------------
 * 新增 / 编辑表单
 * ------------------------------------------------------------------------- */

type DialogMode = "create" | "edit"

const dialogVisible = ref(false)
const dialogMode = ref<DialogMode>("create")
const editingRequirement = ref<Requirement | null>(null)
const formRef = ref<FormInstance>()
const form = reactive<{
  name: string
  kind: RequirementKind | ""
  dimension: string
  content: string
  importance: RequirementImportance | null
}>({
  name: "",
  kind: "",
  dimension: "",
  content: "",
  importance: null,
})
const formBaseline = ref("")
const submitting = ref(false)
const formError = ref<string | null>(null)
const serverErrors = reactive<Record<string, string>>({})

const formRules: FormRules = {
  name: [
    { required: true, message: "请输入需求名称", trigger: "blur" },
    { max: 80, message: "需求名称不能超过 80 个字符", trigger: "blur" },
  ],
  kind: [{ required: true, message: "请选择需求类型", trigger: "change" }],
  dimension: [
    { required: true, message: "请填写需求维度", trigger: "blur" },
    { max: 32, message: "维度不能超过 32 个字符", trigger: "blur" },
  ],
  content: [{ max: 2000, message: "补充说明不能超过 2000 个字符", trigger: "blur" }],
}

/** 422 details 的字段名 → 中文标签 */
const FIELD_LABELS: Record<string, string> = {
  name: "需求名称",
  content: "补充说明",
  kind: "需求类型",
  dimension: "维度",
  importance: "重要程度",
  status: "需求状态",
}

const importanceOptions: { value: RequirementImportance; label: string }[] = [
  { value: 1, label: REQUIREMENT_IMPORTANCE_TEXT[1] },
  { value: 2, label: REQUIREMENT_IMPORTANCE_TEXT[2] },
  { value: 3, label: REQUIREMENT_IMPORTANCE_TEXT[3] },
]

function resetForm(): void {
  form.name = ""
  form.kind = ""
  form.dimension = ""
  form.content = ""
  form.importance = null
  formBaseline.value = JSON.stringify(form)
  formError.value = null
  clearFieldErrors(serverErrors)
  void nextTick(() => {
    formRef.value?.clearValidate()
  })
}

function openCreateDialog(): void {
  dialogMode.value = "create"
  editingRequirement.value = null
  resetForm()
  dialogVisible.value = true
}

function openEditDialog(requirement: Requirement): void {
  dialogMode.value = "edit"
  editingRequirement.value = requirement
  form.name = requirement.name
  form.kind = requirement.kind
  form.dimension = requirement.dimension
  form.content = requirement.content ?? ""
  form.importance = requirement.importance ?? null
  formBaseline.value = JSON.stringify(form)
  formError.value = null
  clearFieldErrors(serverErrors)
  dialogVisible.value = true
  void nextTick(() => {
    formRef.value?.clearValidate()
  })
}

function formDirty(): boolean {
  return JSON.stringify(form) !== formBaseline.value
}

/** 关闭（X / 遮罩 / ESC）与取消共用：有未保存修改先确认 */
function closeDialogIfAllowed(done: () => void): void {
  if (submitting.value) {
    return
  }
  if (!formDirty()) {
    done()
    return
  }
  void confirmAction({
    title: "放弃填写",
    message: "放弃本次填写？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      done()
    }
  })
}

function cancelDialog(): void {
  closeDialogIfAllowed(() => {
    dialogVisible.value = false
  })
}

async function submitForm(): Promise<void> {
  if (submitting.value) {
    return
  }
  const formInstance = formRef.value
  if (formInstance === undefined) {
    return
  }
  try {
    await formInstance.validate()
  } catch {
    return
  }
  const kind: RequirementKind | null =
    form.kind === "hard" || form.kind === "preference" ? form.kind : null
  if (kind === null) {
    return
  }
  clearFieldErrors(serverErrors)
  formError.value = null
  submitting.value = true
  try {
    if (dialogMode.value === "create") {
      await apiRequest<Requirement>({
        method: "POST",
        path: `/plans/${props.planId}/requirements`,
        body: {
          name: form.name,
          content: form.content === "" ? null : form.content,
          kind,
          dimension: form.dimension,
          importance: form.importance ?? null,
        },
      })
      if (disposed) {
        return
      }
      ElMessage.success("需求已新增")
    } else {
      const target = editingRequirement.value
      if (target === null) {
        return
      }
      await apiRequest<Requirement>({
        method: "PATCH",
        path: `/requirements/${target.id}`,
        // 只提交契约开放字段：dimension/unit/operator/value_* 不可改
        body: {
          name: form.name,
          content: form.content === "" ? null : form.content,
          kind,
          importance: form.importance ?? null,
        },
      })
      if (disposed) {
        return
      }
      ElMessage.success("需求已更新")
    }
    dialogVisible.value = false
    await loadRequirements()
  } catch (error) {
    if (disposed) {
      return
    }
    if (isValidationError(error)) {
      applyServerFieldErrors(error.payload.details, serverErrors, FIELD_LABELS)
      formError.value = error.payload.message
    } else {
      formError.value = describeApiError(error)
    }
  } finally {
    if (!disposed) {
      submitting.value = false
    }
  }
}

/* ---------------------------------------------------------------------------
 * 行操作：暂搁 / 删除（互斥，防止重复提交）
 * ------------------------------------------------------------------------- */

const actionBusy = ref(false)

async function shelveRequirement(requirement: Requirement): Promise<void> {
  if (actionBusy.value) {
    return
  }
  const confirmed = await confirmAction({
    title: "暂搁需求",
    message: "暂搁后该需求仍留在本页，但不参与新的比较和新的看房清单。本期不支持恢复。",
    confirmText: "暂搁",
    cancelText: "取消",
  })
  if (!confirmed || disposed) {
    return
  }
  actionBusy.value = true
  try {
    await apiRequest<Requirement>({
      method: "PATCH",
      path: `/requirements/${requirement.id}`,
      body: { status: "shelved" },
    })
    if (disposed) {
      return
    }
    ElMessage.success("需求已暂搁")
    await loadRequirements()
  } catch (error) {
    if (disposed) {
      return
    }
    ElMessage.error(describeApiError(error))
  } finally {
    if (!disposed) {
      actionBusy.value = false
    }
  }
}

async function deleteRequirement(requirement: Requirement): Promise<void> {
  if (actionBusy.value) {
    return
  }
  const confirmed = await confirmAction({
    title: "删除需求",
    message: "删除后不再使用这条需求。已经生成的比较结果保持原样。",
    confirmText: "删除",
    cancelText: "取消",
  })
  if (!confirmed || disposed) {
    return
  }
  actionBusy.value = true
  try {
    await apiRequest({
      method: "DELETE",
      path: `/requirements/${requirement.id}`,
    })
    if (disposed) {
      return
    }
    ElMessage.success("需求已删除")
    await loadRequirements()
  } catch (error) {
    if (disposed) {
      return
    }
    ElMessage.error(describeApiError(error))
  } finally {
    if (!disposed) {
      actionBusy.value = false
    }
  }
}
</script>

<template>
  <div class="req-manager">
    <div class="req-toolbar">
      <button type="button" class="req-back" @click="emit('back')">← 返回计划工作台</button>
      <el-button type="primary" class="rm-brand-btn" @click="openCreateDialog">新增需求</el-button>
    </div>

    <p class="req-note">
      硬性条件不因偏好更合适而被抵消；暂搁的需求留在本页，但不参与新的比较和新的看房清单。
    </p>

    <section class="rm-panel req-overview" aria-label="需求总览">
      <h2 class="overview-title">需求总览</h2>
      <div class="overview-grid">
        <div class="overview-item">
          <strong>{{ summary.active }}</strong>
          <span>正在使用</span>
        </div>
        <div class="overview-item">
          <strong>{{ summary.hard }}</strong>
          <span>硬性条件</span>
        </div>
        <div class="overview-item">
          <strong>{{ summary.preference }}</strong>
          <span>偏好</span>
        </div>
        <div class="overview-item">
          <strong>{{ summary.shelved }}</strong>
          <span>暂搁</span>
        </div>
      </div>
    </section>

    <p v-if="loading" class="hint">正在加载需求…</p>

    <ErrorState
      v-else-if="loadError !== null"
      :message="loadError"
      hint="需求列表加载失败，可点击重试。"
      :loading="loading"
      @retry="loadRequirements"
    />

    <template v-else>
      <section class="req-group" aria-label="正在使用的需求">
        <h2 class="group-title">正在使用（{{ activeRequirements.length }}）</h2>
        <EmptyState
          v-if="activeRequirements.length === 0"
          compact
          title="还没有正在使用的需求"
          description="没有需求也可以继续添加房源；比较时只展示房源信息，不做是否符合的判断。"
        />
        <template v-else>
          <div v-if="activeHardRequirements.length > 0" class="req-subgroup">
            <h3 class="subgroup-title">硬性条件（{{ activeHardRequirements.length }}）</h3>
            <div class="req-list">
              <EntryCard
                v-for="requirement in activeHardRequirements"
                :key="requirement.id"
                class="req-card"
              >
                <template #title>
                  <span class="req-name">{{ requirement.name }}</span>
                </template>
                <template #actions>
                  <el-button size="small" @click="openEditDialog(requirement)">编辑</el-button>
                  <el-button
                    size="small"
                    :disabled="actionBusy"
                    @click="shelveRequirement(requirement)"
                  >
                    暂搁
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    plain
                    :disabled="actionBusy"
                    @click="deleteRequirement(requirement)"
                  >
                    删除
                  </el-button>
                </template>
                <template #meta>
                  <StatusBadge :text="REQUIREMENT_KIND_TEXT[requirement.kind]" :tone="kindTone(requirement.kind)" />
                  <StatusBadge :text="`重要程度：${importanceText(requirement)}`" />
                  <StatusBadge :text="REQUIREMENT_STATUS_TEXT[requirement.status]" tone="success" />
                  <span class="req-dimension">维度：{{ requirement.dimension }}</span>
                </template>
                <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
              </EntryCard>
            </div>
          </div>

          <div v-if="activePreferenceRequirements.length > 0" class="req-subgroup">
            <h3 class="subgroup-title">偏好（{{ activePreferenceRequirements.length }}）</h3>
            <div class="req-list">
              <EntryCard
                v-for="requirement in activePreferenceRequirements"
                :key="requirement.id"
                class="req-card"
              >
                <template #title>
                  <span class="req-name">{{ requirement.name }}</span>
                </template>
                <template #actions>
                  <el-button size="small" @click="openEditDialog(requirement)">编辑</el-button>
                  <el-button
                    size="small"
                    :disabled="actionBusy"
                    @click="shelveRequirement(requirement)"
                  >
                    暂搁
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    plain
                    :disabled="actionBusy"
                    @click="deleteRequirement(requirement)"
                  >
                    删除
                  </el-button>
                </template>
                <template #meta>
                  <StatusBadge :text="REQUIREMENT_KIND_TEXT[requirement.kind]" :tone="kindTone(requirement.kind)" />
                  <StatusBadge :text="`重要程度：${importanceText(requirement)}`" />
                  <StatusBadge :text="REQUIREMENT_STATUS_TEXT[requirement.status]" tone="success" />
                  <span class="req-dimension">维度：{{ requirement.dimension }}</span>
                </template>
                <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
              </EntryCard>
            </div>
          </div>
        </template>
      </section>

      <section class="req-group req-group-shelved" aria-label="暂搁的需求">
        <h2 class="group-title">暂搁（{{ shelvedRequirements.length }}）</h2>
        <p class="group-hint">
          暂搁的需求不参与新的比较和看房清单；本期不支持恢复。
        </p>
        <EmptyState
          v-if="shelvedRequirements.length === 0"
          compact
          title="没有暂搁的需求"
        />
        <div v-else class="req-list">
          <EntryCard
            v-for="requirement in shelvedRequirements"
            :key="requirement.id"
            class="req-card"
          >
            <template #title>
              <span class="req-name">{{ requirement.name }}</span>
            </template>
            <template #actions>
              <el-button size="small" @click="openEditDialog(requirement)">编辑</el-button>
              <el-button
                size="small"
                type="danger"
                plain
                :disabled="actionBusy"
                @click="deleteRequirement(requirement)"
              >
                删除
              </el-button>
            </template>
            <template #meta>
              <StatusBadge :text="REQUIREMENT_KIND_TEXT[requirement.kind]" :tone="kindTone(requirement.kind)" />
              <StatusBadge
                :text="`重要程度：${importanceText(requirement)}`"
                :tone="requirement.importance === 3 ? 'danger' : 'neutral'"
              />
              <StatusBadge :text="REQUIREMENT_STATUS_TEXT[requirement.status]" tone="warning" />
              <span class="req-dimension">维度：{{ requirement.dimension }}</span>
            </template>
            <p v-if="requirement.content" class="req-content">{{ requirement.content }}</p>
          </EntryCard>
        </div>
      </section>
    </template>

    <!-- 新增 / 编辑共用表单：编辑时维度只读（PATCH 契约不开放 dimension） -->
    <el-dialog
      v-model="dialogVisible"
      :title="dialogMode === 'create' ? '新增需求' : '编辑需求'"
      :width="'min(92vw, 520px)'"
      :top="'6vh'"
      :before-close="closeDialogIfAllowed"
    >
      <el-alert v-if="formError" type="error" :title="formError" show-icon class="form-alert" />
      <p class="form-context">所属计划：{{ planName }}</p>
      <el-form ref="formRef" :model="form" :rules="formRules" label-position="top">
        <el-form-item label="需求名称" prop="name" :error="serverErrors.name">
          <el-input
            v-model.trim="form.name"
            maxlength="80"
            show-word-limit
            placeholder="1-80 个字符"
          />
        </el-form-item>

        <el-form-item label="需求类型" prop="kind" :error="serverErrors.kind">
          <el-radio-group v-model="form.kind">
            <el-radio value="hard">硬性条件</el-radio>
            <el-radio value="preference">偏好</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="维度" prop="dimension" :error="serverErrors.dimension">
          <el-input
            v-if="dialogMode === 'create'"
            v-model.trim="form.dimension"
            maxlength="32"
            show-word-limit
            placeholder="例如预算、位置"
          />
          <template v-else>
            <p class="readonly-value">{{ editingRequirement?.dimension ?? "" }}</p>
            <p class="field-note">维度创建后不可修改。</p>
          </template>
        </el-form-item>

        <el-form-item label="补充说明" prop="content" :error="serverErrors.content">
          <el-input
            v-model="form.content"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            placeholder="可选，记录判断依据或补充条件"
          />
        </el-form-item>

        <el-form-item label="重要程度（可选）" prop="importance" :error="serverErrors.importance">
          <el-select v-model="form.importance" placeholder="可不填" clearable class="importance-select">
            <el-option
              v-for="option in importanceOptions"
              :key="option.value"
              :value="option.value"
              :label="option.label"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="submitting" @click="cancelDialog">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitForm">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.hint {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
  line-height: 1.6;
}

.req-manager {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.req-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.req-back {
  border: none;
  background: transparent;
  padding: 4px 0;
  font-size: 13px;
  color: #6b7280;
  cursor: pointer;
}

.req-back:hover,
.req-back:focus-visible {
  color: #3987f6;
}

.req-note {
  margin: 0;
  padding: 10px 12px;
  background: #eaf2ff;
  border-radius: 4px;
  font-size: 13px;
  color: #374151;
  line-height: 1.6;
}

.req-overview {
  padding: 16px;
}

.overview-title {
  margin: 0 0 12px;
  font-size: 16px;
  font-weight: 600;
  color: #111827;
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.overview-item {
  background: #f9fafb;
  border: 1px solid #e5e7eb;
  border-radius: 4px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.overview-item strong {
  font-size: 20px;
  font-weight: 700;
  color: #111827;
}

.overview-item span {
  font-size: 12px;
  color: #6b7280;
}

.req-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.group-title {
  margin: 4px 0 0;
  font-size: 16px;
  font-weight: 600;
  color: #111827;
}

.subgroup-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: #4b5563;
}

.req-subgroup + .req-subgroup {
  margin-top: 14px;
}

.req-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.req-name {
  font-size: 14px;
  font-weight: 600;
  color: #374151;
  word-break: break-all;
}

.req-dimension {
  font-size: 12px;
  color: #6b7280;
}

.req-content {
  margin: 0;
  font-size: 13px;
  color: #4b5563;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.req-group-shelved .group-hint {
  margin: 0;
  font-size: 12px;
  color: #9ca3af;
}

.form-alert {
  margin-bottom: 16px;
}

.form-context {
  margin: 0 0 12px;
  font-size: 12px;
  color: #6b7280;
  overflow-wrap: anywhere;
}

.readonly-value {
  margin: 0;
  font-size: 14px;
  color: #374151;
}

.field-note {
  margin: 2px 0 0;
  font-size: 12px;
  color: #9ca3af;
}

.importance-select {
  width: 160px;
}

@media (max-width: 768px) {
  .overview-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .req-toolbar :deep(.el-button) {
    min-height: 32px;
  }
}
</style>
