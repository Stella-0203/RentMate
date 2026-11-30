<script setup lang="ts">
/**
 * 计划列表页（D2-B2）
 *
 * 职责边界：
 *   - 只做列表呈现与新建入口：数据经 apiRequest 直取 GET /plans（页内状态，不建 Store）；
 *   - 自有/演示分区仅对当前页 items 按 is_demo 前端分类，不新增后端筛选参数；
 *   - 卡片整张可点击进入计划工作台（D3-B2-2-1；卡片内无其他操作按钮，无需冒泡处理）；
 *   - 新建弹窗提交 POST /plans：成功后按 newPage = ceil((total+1)/size) 切页重新请求列表
 *    （Mock 为尾部追加，切到最后一页保证新计划可见），不自动跳转计划详情；
 *   - 422 details 映射为对应表单项错误，其余错误整体提示，不吞错；
 *   - 时间显示用页内轻量格式化（ISO 文本截断），不引入新的时间处理工具；
 *   - 空状态与演示徽标用页面自身 CSS，不为本批次额外引入展示组件。
 */
import { computed, onMounted, reactive, ref } from "vue"
import { useRouter } from "vue-router"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest, ApiClientError } from "../../api/client"
import AppShell from "../../components/AppShell.vue"
import type { PageMeta, Plan } from "../../types/api"

/** GET /plans 响应（yaml:637-644：PageMeta allOf {items: Plan[]}） */
type PlanPage = PageMeta & { items: Plan[] }

const router = useRouter()

/** 整卡点击进入计划工作台（路由参数带计划标识，工作台不提供计划切换） */
function openPlan(targetPlanId: string): void {
  void router.push(`/plans/${targetPlanId}`)
}

/* ---------------------------------------------------------------------------
 * 列表请求与分页
 * ------------------------------------------------------------------------- */

const plans = ref<Plan[]>([])
const page = ref(1)
const size = ref(20)
const total = ref(0)
const loading = ref(false)
const loadError = ref<string | null>(null)

/** 分区：仅对当前页 items 按 is_demo 分类 */
const ownPlans = computed(() => plans.value.filter((plan) => !plan.is_demo))
const demoPlans = computed(() => plans.value.filter((plan) => plan.is_demo))
const showOverallEmpty = computed(
  () => !loading.value && loadError.value === null && total.value === 0,
)

async function fetchPlans(): Promise<void> {
  loading.value = true
  loadError.value = null
  try {
    const response = await apiRequest<PlanPage>({
      path: "/plans",
      query: { page: String(page.value), size: String(size.value) },
    })
    if (response.body === null) {
      loadError.value = "响应数据为空，请重试"
      return
    }
    plans.value = response.body.items
    // 以响应回填分页状态，避免分页器与数据不同步
    page.value = response.body.page
    size.value = response.body.size
    total.value = response.body.total
  } catch (error) {
    loadError.value = describeError(error)
  } finally {
    loading.value = false
  }
}

function handlePageChange(next: number): void {
  page.value = next
  void fetchPlans()
}

function describeError(error: unknown): string {
  if (error instanceof ApiClientError) {
    if (error.kind === "network") {
      return "服务暂时不可用，请稍后重试"
    }
    return error.payload.message
  }
  return "操作失败，请稍后重试"
}

/** 页内轻量时间显示：契约输出形如 2026-11-29T10:00:00+08:00，截取到分钟 */
function formatDateTime(iso: string): string {
  return iso.replace("T", " ").slice(0, 16)
}

onMounted(() => {
  void fetchPlans()
})

/* ---------------------------------------------------------------------------
 * 新建计划弹窗
 * ------------------------------------------------------------------------- */

const dialogVisible = ref(false)
const createFormRef = ref<FormInstance>()
const createForm = reactive({ name: "", city: "", area: "", note: "" })
const submitting = ref(false)
const submitError = ref<string | null>(null)
/** 服务端 422 字段级错误（键 = 表单 prop；由 el-form-item 的 error 展示） */
const serverErrors = reactive<Record<string, string>>({})

const createRules: FormRules = {
  name: [
    { required: true, message: "请输入计划名称" },
    { max: 80, message: "计划名称不能超过 80 个字符" },
  ],
}

/** 服务端字段名/问题码 → 表单提示（与 Mock POST /plans 的 422 details 对齐） */
const FIELD_LABELS: Record<string, string> = { name: "计划名称", city: "城市", area: "区域", note: "备注" }
const ISSUE_TEXTS: Record<string, string> = {
  required: "为必填项",
  type: "类型不正确",
  min_length: "长度不足",
  max_length: "长度超出限制",
}

function applyServerFieldErrors(details: unknown): void {
  if (!Array.isArray(details)) {
    return
  }
  for (const item of details) {
    if (item === null || typeof item !== "object") {
      continue
    }
    const record = item as Record<string, unknown>
    const field = typeof record.field === "string" ? record.field : ""
    const issue = typeof record.issue === "string" ? record.issue : ""
    if (field === "" || issue === "") {
      continue
    }
    const issueText = ISSUE_TEXTS[issue] ?? "校验未通过"
    serverErrors[field] = `${FIELD_LABELS[field] ?? field}${issueText}`
  }
}

function clearServerErrors(): void {
  for (const key of Object.keys(serverErrors)) {
    delete serverErrors[key]
  }
}

function openCreateDialog(): void {
  createForm.name = ""
  createForm.city = ""
  createForm.area = ""
  createForm.note = ""
  submitError.value = null
  clearServerErrors()
  dialogVisible.value = true
}

async function handleCreate(): Promise<void> {
  clearServerErrors()
  const form = createFormRef.value
  if (form === undefined) {
    return
  }
  try {
    await form.validate()
  } catch {
    return
  }
  submitError.value = null
  submitting.value = true
  try {
    await apiRequest<Plan>({
      method: "POST",
      path: "/plans",
      body: {
        name: createForm.name,
        city: createForm.city === "" ? null : createForm.city,
        area: createForm.area === "" ? null : createForm.area,
        note: createForm.note === "" ? null : createForm.note,
      },
    })
    dialogVisible.value = false
    // Mock 为尾部追加：按创建前 total 计算新计划所在最后一页并切换，保证新计划可见；
    // 数据不足一页时结果仍为第一页（ceil((total+1)/size) = 1）
    page.value = Math.ceil((total.value + 1) / size.value)
    await fetchPlans()
  } catch (error) {
    if (error instanceof ApiClientError && error.kind === "http" && error.status === 422) {
      applyServerFieldErrors(error.payload.details)
      submitError.value = error.payload.message
    } else {
      submitError.value = describeError(error)
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <AppShell title="我的租房计划">
    <template #context>
      <p class="page-subtitle">整理每个租房目标的需求与候选房源；由你确认后的信息才会进入计划档案。</p>
    </template>

    <template #actions>
      <el-button type="primary" class="create-plan-btn" @click="openCreateDialog">新建计划</el-button>
    </template>

    <el-alert
      v-if="loadError"
      type="error"
      :title="loadError"
      :closable="false"
      show-icon
      class="state-alert"
    >
      <div class="state-actions">
        <span>计划列表加载失败，可点击重试。</span>
        <el-button size="small" :loading="loading" @click="fetchPlans">重试</el-button>
      </div>
    </el-alert>

    <p v-else-if="loading" class="loading-hint">正在加载计划…</p>

    <template v-else>
      <div v-if="showOverallEmpty" class="overall-empty">
        <p class="empty-title">还没有租房计划</p>
        <p class="empty-hint">创建第一个计划，开始整理你的租房需求与候选房源。</p>
        <el-button type="primary" @click="openCreateDialog">新建计划</el-button>
      </div>

      <template v-else>
        <section class="plan-section">
          <h2>自有计划</h2>
          <div v-if="ownPlans.length === 0" class="section-empty">当前页暂无自有计划</div>
          <div v-else class="plan-grid">
            <el-card
              v-for="plan in ownPlans"
              :key="plan.id"
              class="plan-card plan-card-clickable"
              @click="openPlan(plan.id)"
            >
              <h3 class="plan-name">{{ plan.name }}</h3>
              <p v-if="plan.city !== null || plan.area !== null" class="plan-place">
                {{ [plan.city, plan.area].filter(Boolean).join(" · ") }}
              </p>
              <p v-if="plan.note !== null" class="plan-note">{{ plan.note }}</p>
              <p class="plan-meta">需求 {{ plan.requirement_count }} · 房源 {{ plan.property_count }}</p>
              <p class="plan-time">创建于 {{ formatDateTime(plan.created_at) }}</p>
            </el-card>
          </div>
        </section>

        <section class="plan-section">
          <h2>演示计划</h2>
          <p class="section-hint">以下为系统内置的演示数据，仅供预览。</p>
          <div v-if="demoPlans.length === 0" class="section-empty">当前页暂无演示计划</div>
          <div v-else class="plan-grid">
            <el-card
              v-for="plan in demoPlans"
              :key="plan.id"
              class="plan-card plan-card-clickable"
              @click="openPlan(plan.id)"
            >
              <div class="plan-card-head">
                <h3 class="plan-name">{{ plan.name }}</h3>
                <span class="demo-badge">演示</span>
              </div>
              <p v-if="plan.city !== null || plan.area !== null" class="plan-place">
                {{ [plan.city, plan.area].filter(Boolean).join(" · ") }}
              </p>
              <p v-if="plan.note !== null" class="plan-note">{{ plan.note }}</p>
              <p class="plan-meta">需求 {{ plan.requirement_count }} · 房源 {{ plan.property_count }}</p>
              <p class="plan-time">创建于 {{ formatDateTime(plan.created_at) }}</p>
            </el-card>
          </div>
        </section>

        <div class="pagination-bar">
          <el-pagination
            :current-page="page"
            :page-size="size"
            :total="total"
            layout="prev, pager, next"
            hide-on-single-page
            @current-change="handlePageChange"
          />
        </div>
      </template>
    </template>

    <el-dialog v-model="dialogVisible" title="新建租房计划" :width="'min(92vw, 480px)'">
      <el-alert v-if="submitError" type="error" :title="submitError" show-icon class="form-alert" />
      <el-form ref="createFormRef" :model="createForm" :rules="createRules" label-position="top">
        <el-form-item label="计划名称" prop="name" :error="serverErrors.name">
          <el-input v-model.trim="createForm.name" maxlength="80" show-word-limit placeholder="1-80 个字符" />
        </el-form-item>
        <el-form-item label="城市" prop="city" :error="serverErrors.city">
          <el-input v-model.trim="createForm.city" placeholder="可选" />
        </el-form-item>
        <el-form-item label="区域" prop="area" :error="serverErrors.area">
          <el-input v-model.trim="createForm.area" placeholder="可选" />
        </el-form-item>
        <el-form-item label="备注" prop="note" :error="serverErrors.note">
          <el-input v-model.trim="createForm.note" placeholder="可选" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>
  </AppShell>
</template>

<style scoped>
/* 页面骨架（限宽/padding/页头）由 AppShell 提供，页面自身不再包容器，避免双重限宽 */
.page-subtitle {
  margin: 0;
}

/* 标题区创建按钮：仅覆盖标题区这一个按钮的品牌色与状态，
   经 EP 按钮 CSS 变量注入，不影响弹窗内"创建"按钮与全局 primary */
.create-plan-btn {
  --el-button-bg-color: #3987f6;
  --el-button-border-color: #3987f6;
  --el-button-text-color: #ffffff;
  --el-button-hover-bg-color: #74abf9;
  --el-button-hover-border-color: #74abf9;
  --el-button-hover-text-color: #ffffff;
  --el-button-active-bg-color: #2e6cc5;
  --el-button-active-border-color: #2e6cc5;
  --el-button-active-text-color: #ffffff;
  --el-button-disabled-bg-color: #9cc3fb;
  --el-button-disabled-border-color: #9cc3fb;
  --el-button-disabled-text-color: #ffffff;
}

.plan-card {
  /* el-card 根元素继承 scoped 属性；可点击态只加轻量反馈，不改 D2 已验收视觉 */
  transition: box-shadow 0.15s ease;
}

.plan-card-clickable {
  cursor: pointer;
}

.plan-card-clickable:hover {
  box-shadow: 0 2px 10px rgba(57, 135, 246, 0.16);
}

.state-alert {
  margin-bottom: 16px;
}

.state-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.loading-hint {
  color: #6b7280;
  font-size: 14px;
}

.overall-empty {
  text-align: center;
  padding: 64px 16px;
}

.empty-title {
  font-size: 18px;
  font-weight: 600;
  margin: 0 0 8px;
}

.empty-hint {
  color: #6b7280;
  font-size: 13px;
  margin: 0 0 16px;
}

.plan-section h2 {
  font-size: 16px;
  margin: 24px 0 12px;
}

.section-hint {
  color: #9ca3af;
  font-size: 12px;
  margin: -6px 0 12px;
}

.section-empty {
  color: #9ca3af;
  font-size: 13px;
  padding: 12px 0;
}

.plan-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 12px;
}

.plan-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.plan-name {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  word-break: break-all;
}

.plan-card-head .plan-name {
  flex: 1;
  min-width: 0;
}

.demo-badge {
  flex-shrink: 0;
  font-size: 11px;
  color: #6b7280;
  border: 1px solid #9ca3af;
  border-radius: 3px;
  padding: 0 5px;
  line-height: 18px;
}

.plan-place {
  margin: 8px 0 0;
  font-size: 13px;
  color: #374151;
}

.plan-note {
  margin: 6px 0 0;
  font-size: 13px;
  color: #6b7280;
  line-height: 1.6;
  word-break: break-all;
}

.plan-meta {
  margin: 10px 0 0;
  font-size: 13px;
  color: #374151;
}

.plan-time {
  margin: 4px 0 0;
  font-size: 12px;
  color: #9ca3af;
}

.pagination-bar {
  display: flex;
  justify-content: center;
  padding: 20px 0 4px;
}

.form-alert {
  margin-bottom: 16px;
}

/* 统一断点（阶段六 §4.3）：≤768px 单列；769–1200px 两列；>1200px 自适应桌面网格 */
@media (max-width: 768px) {
  .plan-grid {
    grid-template-columns: 1fr;
  }
}

@media (min-width: 769px) and (max-width: 1200px) {
  .plan-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
