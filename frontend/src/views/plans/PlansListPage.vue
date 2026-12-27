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
import { ElMessage } from "element-plus"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest, ApiClientError } from "../../api/client"
import AppShell from "../../components/AppShell.vue"
import StatusBadge from "../../components/StatusBadge.vue"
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
/** 仅当当前页存在真实演示计划时渲染演示分区；生产环境普通用户无演示数据时不显示空分区 */
const showDemoSection = computed(() => demoPlans.value.length > 0)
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
    ElMessage.success("计划已创建，可以继续添加需求和候选房源")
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
    <template #actions>
      <el-button type="primary" class="rm-brand-btn" @click="openCreateDialog">新建计划</el-button>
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
        <section class="plan-section" data-testid="own-plans-section">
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
              <p class="plan-meta">{{ plan.requirement_count }} 条需求 · {{ plan.property_count }} 套房源</p>
              <p class="plan-time">创建于 {{ formatDateTime(plan.created_at) }}</p>
            </el-card>
          </div>
        </section>

        <section v-if="showDemoSection" class="plan-section" data-testid="demo-plans-section">
          <h2>演示计划</h2>
          <p class="section-hint">这些是系统内置的示例数据，可以点开查看完整流程。</p>
          <div class="plan-grid">
            <el-card
              v-for="plan in demoPlans"
              :key="plan.id"
              class="plan-card plan-card-clickable"
              @click="openPlan(plan.id)"
            >
              <div class="plan-card-head">
                <h3 class="plan-name">{{ plan.name }}</h3>
                <StatusBadge text="演示" tone="neutral" />
              </div>
              <p v-if="plan.city !== null || plan.area !== null" class="plan-place">
                {{ [plan.city, plan.area].filter(Boolean).join(" · ") }}
              </p>
              <p v-if="plan.note !== null" class="plan-note">{{ plan.note }}</p>
              <p class="plan-meta">{{ plan.requirement_count }} 条需求 · {{ plan.property_count }} 套房源</p>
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
        <p class="form-hint">带「必填」的是必须填写的内容；城市、区域和补充说明可以之后再补。</p>
        <el-form-item label="计划名称" prop="name" :error="serverErrors.name" required>
          <el-input v-model.trim="createForm.name" maxlength="80" show-word-limit placeholder="例如：深圳南山租房 2026" />
        </el-form-item>
        <el-form-item label="城市（选填）" prop="city" :error="serverErrors.city">
          <el-input v-model.trim="createForm.city" placeholder="例如：深圳" />
        </el-form-item>
        <el-form-item label="目标区域（选填）" prop="area" :error="serverErrors.area">
          <el-input v-model.trim="createForm.area" placeholder="例如：南山区" />
        </el-form-item>
        <el-form-item label="补充说明（选填）" prop="note" :error="serverErrors.note">
          <el-input
            v-model.trim="createForm.note"
            type="textarea"
            :rows="2"
            placeholder="例如：预算 8000/月，科技园通勤 30 分钟内，12 月入住"
          />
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

/* el-card 根元素继承 scoped 属性；悬停反馈保持轻量 */
.plan-card {
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.plan-card-clickable {
  cursor: pointer;
}

.plan-card-clickable:hover {
  border-color: var(--rm-primary-border);
  box-shadow: var(--rm-shadow-hover);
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
  color: var(--rm-text-secondary);
  font-size: 14px;
}

.overall-empty {
  padding: 64px 24px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface);
  box-shadow: var(--rm-shadow-card);
  text-align: center;
}

.empty-title {
  margin: 0 0 8px;
  color: var(--rm-text-strong);
  font-size: 18px;
  font-weight: 700;
}

.empty-hint {
  margin: 0 0 18px;
  color: var(--rm-text-secondary);
  font-size: 13px;
}

.plan-section h2 {
  margin: 24px 0 12px;
  font-size: 15px;
  font-weight: 700;
}

.section-hint {
  margin: -6px 0 12px;
  color: var(--rm-text-muted);
  font-size: 12px;
}

.section-empty {
  padding: 14px 0;
  color: var(--rm-text-muted);
  font-size: 12.5px;
}

.plan-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 14px;
}

.plan-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.plan-name {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 15px;
  font-weight: 650;
  word-break: break-all;
}

.plan-card-head .plan-name {
  flex: 1;
  min-width: 0;
}

.plan-place {
  margin: 8px 0 0;
  color: var(--rm-text);
  font-size: 12.5px;
}

.plan-note {
  margin: 6px 0 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
  line-height: 1.6;
  word-break: break-all;
}

.plan-meta {
  margin: 12px 0 0;
  color: var(--rm-text);
  font-size: 12.5px;
}

.plan-time {
  margin: 4px 0 0;
  color: var(--rm-text-muted);
  font-size: 11.5px;
}

.pagination-bar {
  display: flex;
  justify-content: center;
  padding: 20px 0 4px;
}

.form-alert {
  margin-bottom: 16px;
}

.form-hint {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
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
