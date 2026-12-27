<script setup lang="ts">
/**
 * A01 概览 / A03 演示数据 / A04 重置确认 / A05 Agent 任务
 *
 * 正式定义：
 *   - A01 GET /admin/overview：仅聚合计数与任务健康，不含材料/合同/沟通/档案正文；
 *   - A05 GET /admin/jobs：只看任务安全元数据（AdminJobSummary），失败不表示档案已被改写；
 *   - 演示数据重置（A03/A04）已从最新后端契约移除；仅在 Mock 开发环境保留为演示工具，
 *     真实 API 模式不显示该页签、不调用不存在的接口。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue"
import { useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError } from "../../utils/errors"
import { useMock } from "../../config"
import { useAuthStore } from "../../stores/auth"
import EmptyState from "../../components/EmptyState.vue"
import ErrorState from "../../components/ErrorState.vue"
import StatusBadge from "../../components/StatusBadge.vue"
import DemoResetDialog from "./DemoResetDialog.vue"
import { JOB_STATUS_TEXT, JOB_TASK_TYPE_TEXT } from "../../types/enums"
import type { AdminJobPage, AdminJobSummary, AdminOverview, JobStatus } from "../../types/api"

type AdminTab = "overview" | "demo" | "jobs"

const ADMIN_TABS = computed<readonly { key: AdminTab; label: string }[]>(() =>
  useMock
    ? [
        { key: "overview", label: "概览" },
        { key: "demo", label: "演示数据" },
        { key: "jobs", label: "任务监控" },
      ]
    : [
        { key: "overview", label: "概览" },
        { key: "jobs", label: "任务监控" },
      ],
)

const router = useRouter()
const auth = useAuthStore()

const activeTab = ref<AdminTab>("overview")

const overview = ref<AdminOverview | null>(null)
const overviewLoading = ref(false)
const overviewError = ref<string | null>(null)

const JOBS_PAGE_SIZE = 20
const JOB_STATUS_FILTERS: readonly JobStatus[] = [
  "queued",
  "running",
  "succeeded",
  "failed",
  "needs_manual",
  "cancelled",
]

const jobs = ref<AdminJobSummary[]>([])
const jobsLoading = ref(false)
const jobsError = ref<string | null>(null)
const jobsLoaded = ref(false)
const jobsPage = ref(1)
const jobsPageSize = ref(JOBS_PAGE_SIZE)
const jobsTotal = ref(0)
const jobsStatusFilter = ref<"" | JobStatus>("")
const loggingOut = ref(false)
const demoResetOpen = ref(false)
let jobsSeq = 0

const jobsTotalPages = computed(() => Math.max(1, Math.ceil(jobsTotal.value / jobsPageSize.value)))
const jobsFilterActive = computed(() => jobsStatusFilter.value !== "")

const displayName = computed(() => {
  const name = auth.user?.display_name.trim() ?? ""
  if (name !== "") {
    return name
  }
  return auth.user?.email ?? "管理员"
})

const materialPending = computed(() => overview.value?.materials.pending ?? 0)
const materialFailed = computed(() => overview.value?.materials.failed ?? 0)
const jobCounts = computed(() => overview.value?.jobs ?? {})

function jobStatusTone(status: JobStatus): "neutral" | "brand" | "success" | "warning" | "danger" {
  switch (status) {
    case "queued":
      return "neutral"
    case "running":
      return "brand"
    case "succeeded":
      return "success"
    case "failed":
      return "danger"
    case "needs_manual":
      return "warning"
    case "cancelled":
      return "neutral"
  }
}

function formatDateTime(iso: string | null | undefined): string {
  if (iso === undefined || iso === null || iso === "") {
    return "—"
  }
  return iso.replace("T", " ").slice(0, 16)
}

function resultSummaryText(job: AdminJobSummary): string {
  return job.error_summary?.trim() || "—"
}

async function loadOverview(): Promise<void> {
  overviewLoading.value = true
  overviewError.value = null
  try {
    const response = await apiRequest<AdminOverview>({ path: "/admin/overview" })
    if (response.body === null) {
      overviewError.value = "后台概览响应为空，请重试"
      return
    }
    overview.value = response.body
  } catch (err) {
    overviewError.value = describeApiError(err)
  } finally {
    overviewLoading.value = false
  }
}

async function loadJobs(targetPage = jobsPage.value): Promise<void> {
  jobsSeq += 1
  const seq = jobsSeq
  jobsLoading.value = true
  jobsError.value = null
  try {
    const query: Record<string, string> = {
      page: String(targetPage),
      size: String(JOBS_PAGE_SIZE),
    }
    if (jobsStatusFilter.value !== "") {
      query.status = jobsStatusFilter.value
    }
    const response = await apiRequest<AdminJobPage>({ path: "/admin/jobs", query })
    if (seq !== jobsSeq) {
      return
    }
    const body = response.body
    if (body === null) {
      jobsError.value = "任务列表响应为空，请重试"
      return
    }
    const pageSize = body.size > 0 ? body.size : JOBS_PAGE_SIZE
    const maxPage = Math.max(1, Math.ceil(body.total / pageSize))
    // 刷新后页码可能失效（记录减少/筛选收窄）：自动回到最后一个有效页
    if (body.total > 0 && body.items.length === 0 && targetPage > maxPage) {
      jobsPageSize.value = pageSize
      jobsTotal.value = body.total
      jobsPage.value = maxPage
      await loadJobs(maxPage)
      return
    }
    jobs.value = body.items
    jobsPageSize.value = pageSize
    jobsTotal.value = body.total
    jobsPage.value = body.total === 0 ? 1 : body.page
    jobsLoaded.value = true
  } catch (err) {
    if (seq !== jobsSeq) {
      return
    }
    jobsError.value = describeApiError(err)
  } finally {
    if (seq === jobsSeq) {
      jobsLoading.value = false
    }
  }
}

function refreshJobs(): void {
  if (jobsLoading.value) {
    return
  }
  void loadJobs(jobsPage.value)
}

function goJobsPage(next: number): void {
  if (jobsLoading.value) {
    return
  }
  const target = Math.min(Math.max(1, next), jobsTotalPages.value)
  if (target === jobsPage.value) {
    return
  }
  void loadJobs(target)
}

function onJobsFilterChange(): void {
  jobsPage.value = 1
  jobs.value = []
  jobsError.value = null
  void loadJobs(1)
}

function selectTab(tab: AdminTab): void {
  activeTab.value = tab
  if (tab === "jobs" && !jobsLoaded.value && !jobsLoading.value) {
    void loadJobs(1)
  }
}

/** 演示数据重置成功后刷新后台聚合计数与任务监控 */
function onDemoReset(): void {
  void loadOverview()
  if (jobsLoaded.value) {
    void loadJobs(jobsPage.value)
  }
}

async function handleLogout(): Promise<void> {
  if (loggingOut.value) {
    return
  }
  loggingOut.value = true
  try {
    await auth.logout()
    await router.replace("/auth")
  } catch {
    ElMessage.error("退出未完成，请再试一次")
  } finally {
    loggingOut.value = false
  }
}

onMounted(() => {
  void loadOverview()
})

onBeforeUnmount(() => {
  jobsSeq += 1
})
</script>

<template>
  <div class="admin-page">
    <header class="admin-header">
      <div class="admin-brand">
        <h1 class="admin-title">RentMate 管理后台</h1>
        <p class="admin-sub">{{ useMock ? "概览 / 演示数据 / Agent 任务" : "概览 / Agent 任务" }}</p>
      </div>
      <div class="admin-user">
        <span class="admin-user-name">{{ displayName }}</span>
        <el-button size="small" :loading="loggingOut" @click="handleLogout">退出登录</el-button>
      </div>
    </header>

    <nav class="admin-tabs" aria-label="后台页签">
      <button
        v-for="tab in ADMIN_TABS"
        :key="tab.key"
        type="button"
        class="admin-tab"
        :class="{ 'admin-tab-active': activeTab === tab.key }"
        :aria-selected="activeTab === tab.key"
        @click="selectTab(tab.key)"
      >
        {{ tab.label }}
      </button>
    </nav>

    <main class="admin-main">
      <!-- A01 -->
      <section v-if="activeTab === 'overview'" class="rm-panel" aria-label="后台概览">
        <header class="section-head">
          <div>
            <h2 class="section-title">概览</h2>
            <p class="section-desc">仅聚合计数与任务健康，不打开用户材料、合同、沟通或档案正文。</p>
          </div>
          <el-button size="small" :loading="overviewLoading" @click="loadOverview">刷新</el-button>
        </header>

        <p v-if="overviewLoading" class="state-loading">正在加载后台概览…</p>
        <ErrorState
          v-else-if="overviewError !== null"
          :message="overviewError"
          hint="后台概览加载失败，请重试。"
          @retry="loadOverview"
        />
        <template v-else-if="overview !== null">
          <div class="metric-grid">
            <article class="metric-card">
              <span class="metric-label">计划</span>
              <strong class="metric-value">{{ overview.plans }}</strong>
            </article>
            <article class="metric-card">
              <span class="metric-label">房源</span>
              <strong class="metric-value">{{ overview.properties }}</strong>
            </article>
            <article class="metric-card">
              <span class="metric-label">材料待处理</span>
              <strong class="metric-value">{{ materialPending }}</strong>
            </article>
            <article class="metric-card">
              <span class="metric-label">材料失败</span>
              <strong class="metric-value">{{ materialFailed }}</strong>
            </article>
          </div>

          <h3 class="sub-title">任务健康</h3>
          <ul class="job-count-list">
            <li><span>排队</span><strong>{{ jobCounts.queued ?? 0 }}</strong></li>
            <li><span>执行中</span><strong>{{ jobCounts.running ?? 0 }}</strong></li>
            <li><span>失败</span><strong>{{ jobCounts.failed ?? 0 }}</strong></li>
            <li><span>需人工</span><strong>{{ jobCounts.needs_manual ?? 0 }}</strong></li>
          </ul>
          <p class="section-note">失败只表示任务未完成，不代表档案已被改写。</p>
        </template>
      </section>

      <!-- A03/A04 -->
      <section v-else-if="activeTab === 'demo'" class="rm-panel" aria-label="演示数据重置">
        <header class="section-head">
          <div>
            <h2 class="section-title">演示数据重置</h2>
            <p class="section-desc">把虚构演示数据恢复到可演示状态；不影响非演示数据。</p>
          </div>
          <el-button type="danger" plain @click="demoResetOpen = true">重置演示数据</el-button>
        </header>

        <section class="demo-scope" aria-label="重置范围说明">
          <h3 class="sub-title">正式重置范围</h3>
          <ul class="scope-list">
            <li>只重置带 is_demo 标记的演示计划及其演示数据。</li>
            <li>真实计划、房源、材料、档案与问题不受影响。</li>
            <li>点击“重置演示数据”后需要在确认弹窗中勾选确认，服务端返回成功后才算完成。</li>
            <li>重置结果与涉及计划数来自 POST /admin/demo/reset 的正式响应，不使用前端本地清空冒充成功。</li>
          </ul>
        </section>
      </section>

      <!-- A05 -->
      <section v-else class="rm-panel" aria-label="Agent 任务监控">
        <header class="section-head">
          <div>
            <h2 class="section-title">Agent 任务</h2>
            <p class="section-desc">只看任务元数据、错误与需人工处理的记录；不在这里重试用户确认。</p>
          </div>
          <div class="jobs-controls">
            <el-select
              v-model="jobsStatusFilter"
              size="small"
              class="jobs-status-filter"
              aria-label="按任务状态筛选"
              data-testid="admin-jobs-status-filter"
              @change="onJobsFilterChange"
            >
              <el-option label="全部状态" value="" />
              <el-option
                v-for="status in JOB_STATUS_FILTERS"
                :key="status"
                :label="JOB_STATUS_TEXT[status]"
                :value="status"
              />
            </el-select>
            <el-button size="small" :loading="jobsLoading" @click="refreshJobs">刷新</el-button>
          </div>
        </header>

        <p v-if="jobsLoading && jobs.length === 0" class="state-loading">正在加载任务…</p>
        <ErrorState
          v-else-if="jobsError !== null"
          :message="jobsError"
          hint="任务列表加载失败，请重试。"
          @retry="refreshJobs"
        />
        <EmptyState
          v-else-if="jobs.length === 0"
          :title="jobsFilterActive ? '暂无符合条件的任务' : '暂无任务'"
          :description="
            jobsFilterActive
              ? '当前筛选条件下没有可展示的任务元数据，可切换其他状态。'
              : '当前没有可展示的 Agent 任务元数据。'
          "
          compact
        />
        <ul v-else class="job-list" :class="{ 'job-list-loading': jobsLoading }">
          <li v-for="job in jobs" :key="job.id" class="job-item">
            <div class="job-head">
              <span class="job-type">{{ JOB_TASK_TYPE_TEXT[job.task_type] }}</span>
              <StatusBadge :text="JOB_STATUS_TEXT[job.status]" :tone="jobStatusTone(job.status)" />
            </div>
            <p class="job-meta">
              目标：{{ job.target_type ?? "—" }} {{ job.target_id ? job.target_id.slice(0, 8) : "" }}
              · 尝试 {{ job.attempt }}/{{ job.max_attempts }}
            </p>
            <p v-if="job.error_code || job.error_summary" class="job-error">
              {{ job.error_code ?? "" }} {{ job.error_summary ?? "" }}
            </p>
            <p class="job-meta">
              排队 {{ formatDateTime(job.queued_at) }} · 开始 {{ formatDateTime(job.started_at) }}
              · 结束 {{ formatDateTime(job.finished_at) }}
            </p>
            <p class="job-meta">错误摘要：{{ resultSummaryText(job) }}</p>
          </li>
        </ul>

        <div
          v-if="jobsLoaded && jobsError === null"
          class="jobs-pagination"
          data-testid="admin-jobs-pagination"
        >
          <el-button
            size="small"
            :disabled="jobsLoading || jobsPage <= 1"
            @click="goJobsPage(jobsPage - 1)"
          >
            上一页
          </el-button>
          <span class="jobs-page-info" data-testid="admin-jobs-page-info">
            第 {{ jobsPage }} / {{ jobsTotalPages }} 页 · 共 {{ jobsTotal }} 条
          </span>
          <el-button
            size="small"
            :disabled="jobsLoading || jobsPage >= jobsTotalPages"
            @click="goJobsPage(jobsPage + 1)"
          >
            下一页
          </el-button>
        </div>

        <p class="section-note">任务失败不表示档案已被改写；本页不提供重试或打开用户材料的入口。</p>
      </section>
    </main>

    <DemoResetDialog
      :open="demoResetOpen"
      @close="demoResetOpen = false"
      @reset="onDemoReset"
    />
  </div>
</template>

<style scoped>
.admin-page {
  min-height: 100vh;
  background: var(--rm-bg);
  padding: 0 16px 32px;
  box-sizing: border-box;
}

.admin-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  max-width: 1320px;
  margin: 0 auto;
  padding: 18px 0 12px;
}

.admin-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 20px;
  font-weight: 700;
}

.admin-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.admin-user {
  display: flex;
  align-items: center;
  gap: 8px;
}

.admin-user-name {
  font-size: 13px;
  color: var(--rm-text);
}

.admin-tabs {
  display: flex;
  gap: 4px;
  max-width: 1320px;
  margin: 0 auto;
  border-bottom: 1px solid var(--rm-border);
  overflow-x: auto;
}

.admin-tab {
  padding: 8px 14px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  font: inherit;
  font-size: 13px;
  color: var(--rm-text-secondary);
  cursor: pointer;
  white-space: nowrap;
}

.admin-tab-active {
  color: var(--rm-primary-strong);
  border-bottom-color: var(--rm-primary);
  font-weight: 700;
}

.admin-main {
  max-width: 1320px;
  margin: 16px auto 0;
}

.section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.section-title {
  margin: 0;
  font-size: 16px;
  color: var(--rm-text-strong);
}

.section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.state-loading {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.metric-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
}

.metric-label {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.metric-value {
  font-size: 22px;
  color: var(--rm-text-strong);
}

.sub-title {
  margin: 16px 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text);
}

.job-count-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.job-count-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  font-size: 13px;
  color: var(--rm-text);
}

.section-note,
.deferred-note {
  margin: 10px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.demo-scope {
  margin-top: 12px;
}

.scope-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.8;
}

.jobs-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.jobs-status-filter {
  width: 132px;
}

.jobs-pagination {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  margin-top: 14px;
  flex-wrap: wrap;
}

.jobs-page-info {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.job-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.job-list-loading {
  opacity: 0.65;
}

.job-item {
  padding: 10px 12px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.job-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.job-type {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.job-meta {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
  word-break: break-word;
}

.job-error {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-danger);
  line-height: 1.6;
}

@media (max-width: 900px) {
  .metric-grid,
  .job-count-list {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .admin-header {
    align-items: flex-start;
  }

  .metric-grid,
  .job-count-list {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
