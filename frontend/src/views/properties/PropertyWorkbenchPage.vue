<script setup lang="ts">
/**
 * F11 房源工作台（Day 1：容器 + 六页签 + 页头四态编辑）
 *
 * 职责：
 *   - 按路由参数 planId + pid 读取计划与房源；计划先加载，计划 404 不再请求房源；
 *   - 归属校验：房源资源的契约路径不含 plan_id，页面以 property.plan_id 与路由
 *     planId 比对，不一致按"房源不存在或不可访问"处理（防止跨计划串数据）；
 *   - 页头：房源名称、所属计划、四态徽标、来源渠道/链接、编辑入口（PATCH 契约内字段）；
 *   - 六页签（档案/材料/看房/沟通/问题/核对）用 ?tab= 同步；非法值回退档案；
 *     刷新与直达均恢复当前页签；页签条在窄屏横向滚动，不挤出视口；
 *   - 六个页签本期只建立结构、说明、空状态与预留入口，不加载 Day 2–3 业务数据；
 *   - 编辑房源弹窗：name/status/source_channel/source_url，脏检查 + 422 字段映射。
 *
 * 边界：
 *   - 不实现材料上传、Agent 提取、看房/沟通/问题/核对业务；
 *   - 不提供"加入比较"（Day 1 范围外）；
 *   - 页面数据保持在组件内，不引入 Store。
 */
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError, isValidationError } from "../../utils/errors"
import { applyServerFieldErrors, clearFieldErrors } from "../../utils/form-errors"
import { confirmAction } from "../../utils/confirm"
import AppShell from "../../components/AppShell.vue"
import EmptyState from "../../components/EmptyState.vue"
import PageError from "../../components/PageError.vue"
import SourceInfo from "../../components/SourceInfo.vue"
import StatusBadge from "../../components/StatusBadge.vue"
import ArchiveTab from "../../components/property/ArchiveTab.vue"
import CommunicationsTab from "../../components/property/CommunicationsTab.vue"
import IssuesTab from "../../components/property/IssuesTab.vue"
import JobCenterDrawer from "../../components/property/JobCenterDrawer.vue"
import MaterialsTab from "../../components/property/MaterialsTab.vue"
import VerificationsTab from "../../components/property/VerificationsTab.vue"
import ViewingsTab from "../../components/property/ViewingsTab.vue"
import { PROPERTY_STATUS_TEXT } from "../../types/enums"
import type { Plan, Property, PropertyStatus } from "../../types/api"

/* ---------------------------------------------------------------------------
 * 路由参数
 * ------------------------------------------------------------------------- */

const route = useRoute()
const router = useRouter()

const planId = computed(() => {
  const raw = route.params.planId
  return typeof raw === "string" ? raw : ""
})

const pid = computed(() => {
  const raw = route.params.pid
  return typeof raw === "string" ? raw : ""
})

/* ---------------------------------------------------------------------------
 * 页签定义（?tab= 取值与 02 方案 §4 一致）
 * ------------------------------------------------------------------------- */

type TabKey = "archive" | "materials" | "viewings" | "communications" | "issues" | "verifications"

interface TabBlock {
  title: string
  hint: string
}

interface TabDef {
  key: TabKey
  label: string
  title: string
  description: string
  emptyTitle: string
  emptyDescription: string
  blocks: TabBlock[]
  reserved: string
}

const TABS: readonly TabDef[] = [
  {
    key: "archive",
    label: "档案",
    title: "房源档案",
    description: "按确认状态查看信息，处理待确认候选、待复核项与来源差异；来源断言、变更历史与原文可在来源抽屉查看。",
    emptyTitle: "档案数据尚未接入",
    emptyDescription: "当前页签为结构预览。后续版本将在此展示已确认、待确认、待复核和已排除的信息。",
    blocks: [
      { title: "待确认", hint: "候选信息确认后才进入有效档案。" },
      { title: "已确认", hint: "用户确认后的有效档案信息。" },
      { title: "待复核", hint: "来源更新后需要重新判断的信息。" },
      { title: "已排除", hint: "被用户排除、不参与比较的信息。" },
    ],
    reserved: "候选确认、差异处理、来源与历史查看",
  },
  {
    key: "materials",
    label: "材料",
    title: "材料列表与上传",
    description: "收纳这套房引用的原始材料，查看处理状态并上传新材料。",
    emptyTitle: "材料数据尚未接入",
    emptyDescription: "当前页签为结构预览。后续版本将在此展示材料列表、处理状态与上传入口。",
    blocks: [
      { title: "材料列表", hint: "这套房引用的原始材料及解析/提取状态。" },
      { title: "上传入口", hint: "上传或粘贴文本、PDF、Word、图片，交由 Agent 提取。" },
    ],
    reserved: "上传材料、查看原文、重新提取、发起删除",
  },
  {
    key: "viewings",
    label: "看房",
    title: "看房记录",
    description: "查看这套房的各次看房记录，记录现场清单与观察，并整理候选条目。",
    emptyTitle: "看房数据尚未接入",
    emptyDescription: "当前页签为结构预览。后续版本将在此展示看房历史与单次记录。",
    blocks: [
      { title: "看房记录", hint: "多次看房按时间排列，历史记录不被覆盖。" },
      { title: "新建入口", hint: "开始一次看房并生成现场清单。" },
    ],
    reserved: "开始看房、清单编辑、观察处置",
  },
  {
    key: "communications",
    label: "沟通",
    title: "沟通记录",
    description: "查看与这套房有关的沟通原文、版本与附件，审核 Agent 提取的候选承诺与事项。",
    emptyTitle: "沟通数据尚未接入",
    emptyDescription: "当前页签为结构预览。后续版本将在此展示沟通列表、详情与条目处置。",
    blocks: [
      { title: "沟通记录", hint: "按沟通时间排列，支持查看多个版本。" },
      { title: "新增入口", hint: "记录新的沟通原文与附件。" },
    ],
    reserved: "新增沟通、版本切换、条目处置",
  },
  {
    key: "issues",
    label: "问题",
    title: "问题列表",
    description: "按状态查看这套房尚未处理完的事项。",
    emptyTitle: "问题数据尚未接入",
    emptyDescription: "当前页签为结构预览。后续版本将在此展示问题列表与状态切换。",
    blocks: [
      { title: "状态筛选", hint: "跟踪中、已解决、已关闭但未解决。" },
      { title: "问题列表", hint: "问题可来自看房观察、沟通条目或手动创建。" },
    ],
    reserved: "查看问题详情、切换状态、手动创建问题",
  },
  {
    key: "verifications",
    label: "核对",
    title: "合同十项核对",
    description: "查看已有核对任务与十项内容；可从已有合同材料发起核对，并逐项处置，不判断合同法律效力。",
    emptyTitle: "核对数据尚未接入",
    emptyDescription: "当前页签为结构预览。后续版本将在此展示核对任务与十项逐项处置。",
    blocks: [
      { title: "核对任务", hint: "已有任务可继续处理，逐项展示匹配结果。" },
      { title: "发起入口", hint: "选择合同材料或上传后发起十项核对。" },
    ],
    reserved: "发起核对、逐项处置、查看证据",
  },
]

const TAB_KEYS: readonly string[] = TABS.map((tab) => tab.key)

function normalizeTab(raw: unknown): TabKey {
  if (typeof raw === "string" && TAB_KEYS.includes(raw)) {
    return raw as TabKey
  }
  return "archive"
}

const activeTab = computed<TabKey>(() => normalizeTab(route.query.tab))
const activeTabDef = computed<TabDef>(
  () => TABS.find((tab) => tab.key === activeTab.value) ?? TABS[0],
)

function selectTab(tab: TabKey): void {
  if (tab === activeTab.value) {
    return
  }
  void router.replace({ path: route.path, query: { ...route.query, tab } })
}

/* ---------------------------------------------------------------------------
 * 页面加载（单代次竞态保护）
 * ------------------------------------------------------------------------- */

const plan = ref<Plan | null>(null)
const property = ref<Property | null>(null)
const loading = ref(false)
/** F04 任务查询抽屉（普通用户；只查当前房源下所选目标） */
const jobCenterOpen = ref(false)
const pageError = ref<string | null>(null)
const notFoundKind = ref<"plan" | "property" | null>(null)

let generation = 0

async function loadPage(): Promise<void> {
  generation += 1
  const gen = generation
  plan.value = null
  property.value = null
  pageError.value = null
  notFoundKind.value = null
  loading.value = true

  if (planId.value === "" || pid.value === "") {
    notFoundKind.value = "property"
    loading.value = false
    return
  }

  try {
    const planResponse = await apiRequest<Plan>({ path: `/plans/${planId.value}` })
    if (gen !== generation) {
      return
    }
    if (planResponse.body === null) {
      pageError.value = "响应数据为空，请重试"
      return
    }
    plan.value = { ...planResponse.body }

    const propertyResponse = await apiRequest<Property>({ path: `/properties/${pid.value}` })
    if (gen !== generation) {
      return
    }
    if (propertyResponse.body === null) {
      pageError.value = "响应数据为空，请重试"
      return
    }
    // 跨计划防护：契约房源路径不含 plan_id，归属由页面校验
    if (propertyResponse.body.plan_id !== planId.value) {
      notFoundKind.value = "property"
      return
    }
    property.value = { ...propertyResponse.body }
  } catch (error) {
    if (gen !== generation) {
      return
    }
    if (isNotFoundError(error)) {
      notFoundKind.value = plan.value === null ? "plan" : "property"
      return
    }
    pageError.value = describeApiError(error)
  } finally {
    if (gen === generation) {
      loading.value = false
    }
  }
}

function retryPage(): void {
  void loadPage()
}

/* ---------------------------------------------------------------------------
 * 派生展示
 * ------------------------------------------------------------------------- */

const pageTitle = computed(() => property.value?.name ?? "房源工作台")

const backTo = computed(() => (planId.value === "" ? "/plans" : `/plans/${planId.value}`))

const notFoundTitle = computed(() =>
  notFoundKind.value === "plan" ? "计划不存在或已删除" : "房源不存在或不可访问",
)

const notFoundHint = computed(() =>
  notFoundKind.value === "plan"
    ? "该计划可能已被删除，或链接地址有误。"
    : "该房源可能已被删除，或不属于当前计划。请返回计划工作台重新选择。",
)

const statusTone = computed<"neutral" | "brand" | "success" | "warning">(() => {
  switch (property.value?.status) {
    case "considering":
      return "brand"
    case "signed":
      return "success"
    case "abandoned":
      return "warning"
    default:
      return "neutral"
  }
})

function goBackToPlan(): void {
  void router.push(backTo.value)
}

function goPlans(): void {
  void router.push("/plans")
}

/* ---------------------------------------------------------------------------
 * 编辑房源（PATCH /properties/{pid}；契约开放四字段）
 * ------------------------------------------------------------------------- */

const PROPERTY_STATUS_OPTIONS: { value: PropertyStatus; label: string }[] = (
  Object.keys(PROPERTY_STATUS_TEXT) as PropertyStatus[]
).map((value) => ({ value, label: PROPERTY_STATUS_TEXT[value] }))

const editDialogVisible = ref(false)
const editFormRef = ref<FormInstance>()
const editForm = reactive<{
  name: string
  status: PropertyStatus
  source_channel: string
  source_url: string
}>({
  name: "",
  status: "to_learn",
  source_channel: "",
  source_url: "",
})
const editBaseline = ref("")
const editSubmitting = ref(false)
const editError = ref<string | null>(null)
const editServerErrors = reactive<Record<string, string>>({})

const editRules: FormRules = {
  name: [
    { required: true, message: "请填写房源名称", trigger: "blur" },
    { max: 120, message: "房源名称不能超过 120 个字符", trigger: "blur" },
  ],
  status: [{ required: true, message: "请选择房源状态", trigger: "change" }],
}

/** 422 details 的字段名 → 中文标签 */
const FIELD_LABELS: Record<string, string> = {
  name: "房源名称",
  status: "房源状态",
  source_channel: "来源渠道",
  source_url: "来源链接",
}

function openEditDialog(): void {
  const current = property.value
  if (current === null) {
    return
  }
  editForm.name = current.name
  editForm.status = current.status
  editForm.source_channel = current.source_channel ?? ""
  editForm.source_url = current.source_url ?? ""
  editBaseline.value = JSON.stringify(editForm)
  editError.value = null
  clearFieldErrors(editServerErrors)
  editDialogVisible.value = true
  void nextTick(() => {
    editFormRef.value?.clearValidate()
  })
}

function editDirty(): boolean {
  return JSON.stringify(editForm) !== editBaseline.value
}

function closeEditDialogIfAllowed(done: () => void): void {
  if (editSubmitting.value) {
    return
  }
  if (!editDirty()) {
    done()
    return
  }
  void confirmAction({
    title: "放弃修改",
    message: "放弃本次修改？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      done()
    }
  })
}

function cancelEditDialog(): void {
  closeEditDialogIfAllowed(() => {
    editDialogVisible.value = false
  })
}

async function submitEdit(): Promise<void> {
  if (editSubmitting.value) {
    return
  }
  const formInstance = editFormRef.value
  if (formInstance === undefined) {
    return
  }
  try {
    await formInstance.validate()
  } catch {
    return
  }
  clearFieldErrors(editServerErrors)
  editError.value = null
  editSubmitting.value = true
  const requestGeneration = generation
  try {
    const response = await apiRequest<Property>({
      method: "PATCH",
      path: `/properties/${pid.value}`,
      body: {
        name: editForm.name,
        status: editForm.status,
        source_channel: editForm.source_channel === "" ? null : editForm.source_channel,
        source_url: editForm.source_url === "" ? null : editForm.source_url,
      },
    })
    if (requestGeneration !== generation) {
      return
    }
    if (response.body !== null) {
      // 浅拷贝：Mock PATCH 返回内存库同一对象引用，避免 ref 判等不重算标题
      property.value = { ...response.body }
    }
    editDialogVisible.value = false
    ElMessage.success("房源信息已更新")
  } catch (error) {
    if (requestGeneration !== generation) {
      return
    }
    if (isValidationError(error)) {
      applyServerFieldErrors(error.payload.details, editServerErrors, FIELD_LABELS)
      editError.value = error.payload.message
    } else {
      editError.value = describeApiError(error)
    }
  } finally {
    if (requestGeneration === generation) {
      editSubmitting.value = false
    }
  }
}

/* ---------------------------------------------------------------------------
 * 监听：必须置于所有状态声明之后（immediate 回调同步执行）
 * ------------------------------------------------------------------------- */

watch(
  [planId, pid],
  () => {
    // 换房源：关闭弹窗，旧房源未保存内容不带入新页面
    editDialogVisible.value = false
    editSubmitting.value = false
    jobCenterOpen.value = false
    void loadPage()
  },
  { immediate: true },
)

// URL 同步：非法 tab 值回退档案页签；缺省 tab 保持干净地址（默认档案）
watch(
  activeTab,
  (tab) => {
    const raw = route.query.tab
    if (raw === undefined || raw === tab) {
      return
    }
    void router.replace({ path: route.path, query: { ...route.query, tab } })
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  generation += 1
})
</script>

<template>
  <AppShell :title="pageTitle" :back-to="backTo">
    <template #context>
      <p v-if="plan !== null" class="page-subtitle">所属计划：{{ plan.name }}</p>
    </template>

    <p v-if="loading" class="hint">正在加载房源…</p>

    <PageError v-else-if="notFoundKind !== null" :title="notFoundTitle" :hint="notFoundHint">
      <el-button type="primary" class="rm-brand-btn" @click="goBackToPlan">
        返回计划工作台
      </el-button>
      <el-button @click="goPlans">返回计划列表</el-button>
    </PageError>

    <PageError v-else-if="pageError !== null" title="房源加载失败" :hint="pageError">
      <el-button type="primary" class="rm-brand-btn" :loading="loading" @click="retryPage">
        重试
      </el-button>
      <el-button @click="goBackToPlan">返回计划工作台</el-button>
    </PageError>

    <template v-else-if="property !== null">
      <!-- 房源概况：状态 / 来源 / 操作（房源名称已由页头标题展示，不重复） -->
      <section class="rm-panel property-head" aria-label="房源信息">
        <div class="property-head-main">
          <StatusBadge
            :text="PROPERTY_STATUS_TEXT[property.status]"
            :tone="statusTone"
          />
          <SourceInfo :channel="property.source_channel" :url="property.source_url" />
        </div>
        <div class="head-actions">
          <el-button @click="jobCenterOpen = true">任务进度</el-button>
          <el-button type="primary" class="edit-property-btn" @click="openEditDialog">编辑房源</el-button>
        </div>
      </section>

      <!-- 六页签容器 -->
      <section class="rm-panel property-tabs" aria-label="房源工作台页签">
        <nav class="tab-bar" role="tablist" aria-label="房源工作台页签">
          <button
            v-for="tab in TABS"
            :key="tab.key"
            type="button"
            role="tab"
            class="tab-btn"
            :class="{ 'tab-btn-active': activeTab === tab.key }"
            :aria-selected="activeTab === tab.key"
            @click="selectTab(tab.key)"
          >
            {{ tab.label }}
          </button>
        </nav>

        <div class="tab-panel" role="tabpanel" :aria-label="activeTabDef.label">
          <ArchiveTab v-if="activeTab === 'archive'" :pid="pid" />

          <MaterialsTab
            v-else-if="activeTab === 'materials'"
            :pid="pid"
            :property-name="property.name"
          />

          <ViewingsTab v-else-if="activeTab === 'viewings'" :pid="pid" :plan-id="planId" />

          <CommunicationsTab v-else-if="activeTab === 'communications'" :pid="pid" />

          <IssuesTab v-else-if="activeTab === 'issues'" :pid="pid" :property-name="property.name" />

          <VerificationsTab v-else-if="activeTab === 'verifications'" :pid="pid" />

          <template v-else>
            <EmptyState
              :title="activeTabDef.emptyTitle"
              :description="activeTabDef.emptyDescription"
              compact
            />

            <div class="tab-blocks">
              <div v-for="block in activeTabDef.blocks" :key="block.title" class="tab-block">
                <h4 class="tab-block-title">{{ block.title }}</h4>
                <p class="tab-block-hint">{{ block.hint }}</p>
              </div>
            </div>

            <p class="tab-reserved">预留操作入口：{{ activeTabDef.reserved }}</p>
          </template>
        </div>
      </section>
    </template>

    <!-- 编辑房源：PATCH 契约开放 name/status/source_channel/source_url -->
    <el-dialog
      v-model="editDialogVisible"
      title="编辑房源"
      :width="'min(92vw, 520px)'"
      :top="'6vh'"
      :before-close="closeEditDialogIfAllowed"
    >
      <el-alert v-if="editError" type="error" :title="editError" show-icon class="form-alert" />
      <p v-if="plan !== null" class="form-context">所属计划：{{ plan.name }}</p>
      <p class="form-context">状态会影响房源卡片提示；已放弃或已签约的房源默认不进入新的比较。</p>
      <el-form ref="editFormRef" :model="editForm" :rules="editRules" label-position="top">
        <el-form-item label="房源名称（必填）" prop="name" :error="editServerErrors.name" required>
          <el-input
            v-model.trim="editForm.name"
            maxlength="120"
            show-word-limit
            placeholder="例如：海岸城·天利中央广场 两房"
          />
        </el-form-item>
        <el-form-item label="房源状态" prop="status" :error="editServerErrors.status">
          <el-select v-model="editForm.status" class="status-select">
            <el-option
              v-for="option in PROPERTY_STATUS_OPTIONS"
              :key="option.value"
              :value="option.value"
              :label="option.label"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="来源渠道（选填）" prop="source_channel" :error="editServerErrors.source_channel">
          <el-select
            v-model="editForm.source_channel"
            class="full-select"
            filterable
            allow-create
            clearable
            placeholder="选择或输入来源，例如贝壳找房、链家"
          >
            <el-option
              v-for="channel in ['贝壳找房', '链家', '安居客', '58 同城', '小红书', '朋友推荐', '其他']"
              :key="channel"
              :label="channel"
              :value="channel"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="来源链接（选填）" prop="source_url" :error="editServerErrors.source_url">
          <el-input v-model.trim="editForm.source_url" placeholder="例如：房源详情页链接" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="editSubmitting" @click="cancelEditDialog">取消</el-button>
        <el-button type="primary" :loading="editSubmitting" @click="submitEdit">保存</el-button>
      </template>
    </el-dialog>

    <JobCenterDrawer
      :open="jobCenterOpen"
      :pid="pid"
      @close="jobCenterOpen = false"
    />
  </AppShell>
</template>

<style scoped>
.hint {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
}

.page-subtitle {
  margin: 0;
}

/* 页头 */
.property-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.property-head-main {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.edit-property-btn {
  flex-shrink: 0;
}

/* 页签容器 */
.property-tabs {
  margin-top: 18px;
  padding: 0;
  overflow: hidden;
}

.tab-bar {
  display: flex;
  gap: 2px;
  overflow-x: auto;
  border-bottom: 1px solid var(--rm-border);
  padding: 0 20px;
  scrollbar-width: thin;
}

.tab-btn {
  flex: 0 0 auto;
  border: none;
  border-bottom: 2px solid transparent;
  background: transparent;
  padding: 13px 14px;
  color: var(--rm-text-secondary);
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.15s ease, background-color 0.15s ease;
}

.tab-btn:hover {
  background: var(--rm-surface-subtle);
  color: var(--rm-primary-strong);
}

.tab-btn:focus-visible {
  outline: 2px solid var(--rm-primary-soft-strong);
  outline-offset: -2px;
}

.tab-btn-active {
  border-bottom-color: var(--rm-primary);
  color: var(--rm-primary-strong);
  font-weight: 700;
}

.tab-panel {
  padding: 20px;
}

.tab-blocks {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
  margin-top: 4px;
}

.tab-block {
  background: var(--rm-surface-subtle);
  border: 1px dashed #d1d5db;
  border-radius: var(--rm-radius);
  padding: 12px;
}

.tab-block-title {
  margin: 0 0 4px;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text);
}

.tab-block-hint {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.tab-reserved {
  margin: 12px 0 0;
  padding-top: 10px;
  border-top: 1px dashed var(--rm-border);
  font-size: 12px;
  color: var(--rm-text-muted);
}

/* 弹窗 */
.form-alert {
  margin-bottom: 16px;
}

.form-context {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.full-select {
  width: 100%;
}

.status-select {
  width: 180px;
}

@media (max-width: 768px) {
  .property-head {
    gap: 12px;
    padding: 16px;
  }

  .property-name {
    font-size: 19px;
  }

  .edit-property-btn {
    min-height: 36px;
  }

  .head-actions :deep(.el-button) {
    min-height: 36px;
  }

  .tab-bar {
    padding: 0 12px;
    -webkit-overflow-scrolling: touch;
    scroll-snap-type: x proximity;
  }

  .tab-btn {
    padding: 11px 12px;
    scroll-snap-align: start;
  }

  .tab-panel {
    padding: 14px;
  }

  .status-select {
    width: 100%;
  }
}

@media (max-width: 480px) {
  .property-head-main {
    gap: 8px;
  }

  .head-actions {
    width: 100%;
  }

  .head-actions :deep(.el-button) {
    flex: 1;
  }

  .tab-btn {
    padding: 11px 10px;
    font-size: 12.5px;
  }

  .tab-panel {
    padding: 12px;
  }
}
</style>
