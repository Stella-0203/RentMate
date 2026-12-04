<script setup lang="ts">
import { onMounted, reactive, ref } from "vue"
import {
  getAdminJobs,
  type AdminJobPage,
  type AdminJobSummary,
  type JobStatus,
  type JobTaskType,
} from "../../api/admin"
import { ApiError } from "../../api/http"

const statusOptions: { value: JobStatus; label: string }[] = [
  { value: "queued", label: "排队中" },
  { value: "running", label: "执行中" },
  { value: "succeeded", label: "已成功" },
  { value: "failed", label: "已失败" },
  { value: "needs_manual", label: "需人工处理" },
  { value: "cancelled", label: "已取消" },
]

const taskTypeOptions: { value: JobTaskType; label: string }[] = [
  { value: "extract_material", label: "材料信息提取" },
  { value: "extract_commitments", label: "沟通承诺提取" },
  { value: "organize_observation", label: "看房观察整理" },
  { value: "extract_contract_items", label: "合同十项检索" },
  { value: "summarize_comparison", label: "比较摘要" },
  { value: "cleanup_material_file", label: "材料文件清理" },
  { value: "suggest_issues", label: "问题建议" },
]

const statusLabels: Record<JobStatus, string> = Object.fromEntries(
  statusOptions.map((option) => [option.value, option.label]),
) as Record<JobStatus, string>

const taskTypeLabels: Record<JobTaskType, string> = Object.fromEntries(
  taskTypeOptions.map((option) => [option.value, option.label]),
) as Record<JobTaskType, string>

const targetTypeLabels: Record<string, string> = {
  material: "材料",
  communication_version: "沟通版本",
  viewing_record: "看房记录",
  verification_task: "合同核对任务",
  comparison_result: "比较结果",
  property: "房源",
}

const filters = reactive<{
  status: JobStatus | ""
  task_type: JobTaskType | ""
  page: number
  size: number
}>({
  status: "",
  task_type: "",
  page: 1,
  size: 20,
})

const data = ref<AdminJobPage | null>(null)
const loading = ref(false)
const error = ref<{ message: string; requestId: string | null } | null>(null)

function toError(reason: unknown): { message: string; requestId: string | null } {
  if (reason instanceof ApiError) {
    return { message: reason.message, requestId: reason.requestId }
  }
  return { message: "请求失败", requestId: null }
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    data.value = await getAdminJobs({
      status: filters.status || undefined,
      task_type: filters.task_type || undefined,
      page: filters.page,
      size: filters.size,
    })
  } catch (reason) {
    data.value = null
    error.value = toError(reason)
  } finally {
    loading.value = false
  }
}

function search(): void {
  filters.page = 1
  void load()
}

function reset(): void {
  filters.status = ""
  filters.task_type = ""
  filters.page = 1
  filters.size = 20
  void load()
}

function onPageChange(page: number): void {
  filters.page = page
  void load()
}

function onSizeChange(size: number): void {
  filters.size = size
  filters.page = 1
  void load()
}

function statusLabel(status: string): string {
  return statusLabels[status as JobStatus] ?? status
}

function taskTypeLabel(taskType: string): string {
  return taskTypeLabels[taskType as JobTaskType] ?? taskType
}

function targetTypeLabel(targetType: string): string {
  return targetTypeLabels[targetType] ?? targetType
}

function statusTagType(status: string): "success" | "warning" | "danger" | "info" {
  if (status === "succeeded") return "success"
  if (status === "failed") return "danger"
  if (status === "needs_manual") return "warning"
  return "info"
}

function shortId(value: string): string {
  return value.slice(0, 8)
}

function formatTime(value: string | null): string {
  if (!value) return "—"
  return value.replace("T", " ").replace("+08:00", "")
}

function jobError(row: AdminJobSummary): string {
  if (!row.error_code) return "—"
  return row.error_summary ?? "任务失败"
}

onMounted(load)
</script>

<template>
  <section>
    <div class="page-head">
      <div>
        <h1>Agent 任务</h1>
        <p class="page-note">
          只读安全摘要；不返回任务内容、原始异常或用户标识，不提供详情/取消/重试。
        </p>
      </div>
      <el-button :loading="loading" @click="load">刷新</el-button>
    </div>

    <el-card shadow="never" class="filter-card">
      <div class="filters">
        <el-select v-model="filters.status" clearable placeholder="全部状态" class="filter">
          <el-option
            v-for="option in statusOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-select v-model="filters.task_type" clearable placeholder="全部任务类型" class="filter wide">
          <el-option
            v-for="option in taskTypeOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-button type="primary" :loading="loading" @click="search">查询</el-button>
        <el-button @click="reset">重置</el-button>
      </div>
      <p class="page-note">
        排序固定为创建时间倒序、ID 倒序；每页最多 100 条。
      </p>
    </el-card>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      title="任务列表加载失败"
      class="error-alert"
    >
      <p>{{ error.message }}</p>
      <p v-if="error.requestId" class="request-id">request_id: {{ error.requestId }}</p>
    </el-alert>

    <div v-if="loading && !data" class="state">加载中...</div>

    <template v-if="data">
      <el-table :data="data.items" row-key="id" empty-text="暂无任务" class="job-table">
        <el-table-column label="Job ID" min-width="120">
          <template #default="{ row }">
            <code :title="row.id">{{ shortId(row.id) }}</code>
          </template>
        </el-table-column>
        <el-table-column label="任务类型" min-width="150">
          <template #default="{ row }">{{ taskTypeLabel(row.task_type) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="120">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="目标（排障用）" min-width="180">
          <template #default="{ row }">
            <div>{{ targetTypeLabel(row.target_type) }}</div>
            <code class="target-id" :title="row.target_id">{{ shortId(row.target_id) }}</code>
          </template>
        </el-table-column>
        <el-table-column label="重试" width="90">
          <template #default="{ row }">{{ row.attempt }}/{{ row.max_attempts }}</template>
        </el-table-column>
        <el-table-column label="错误" min-width="180">
          <template #default="{ row }">
            <div v-if="row.error_code">
              {{ jobError(row) }}
              <span class="error-code">{{ row.error_code }}</span>
            </div>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="160">
          <template #default="{ row }">{{ formatTime(row.queued_at) }}</template>
        </el-table-column>
        <el-table-column label="开始时间" min-width="160">
          <template #default="{ row }">{{ formatTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="结束时间" min-width="160">
          <template #default="{ row }">{{ formatTime(row.finished_at) }}</template>
        </el-table-column>
      </el-table>

      <div class="pagination-row">
        <el-pagination
          background
          layout="total, sizes, prev, pager, next"
          :total="data.total"
          :current-page="filters.page"
          :page-size="filters.size"
          :page-sizes="[20, 50, 100]"
          @current-change="onPageChange"
          @size-change="onSizeChange"
        />
      </div>
    </template>
  </section>
</template>

<style scoped>
.page-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 20px;
}

.page-head h1 {
  margin: 0 0 6px;
}

.page-note {
  margin: 0;
  color: #64748b;
  font-size: 13px;
  line-height: 1.5;
}

.filter-card {
  margin-bottom: 18px;
}

.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}

.filter {
  width: 180px;
}

.filter.wide {
  width: 220px;
}

.error-alert {
  margin-bottom: 18px;
}

.state {
  padding: 24px;
  color: #64748b;
}

.job-table {
  width: 100%;
}

.target-id {
  color: #64748b;
  font-size: 12px;
}

.error-code {
  margin-left: 6px;
  color: #94a3b8;
  font-size: 12px;
}

.pagination-row {
  display: flex;
  justify-content: flex-end;
  margin-top: 18px;
}

.request-id {
  margin: 6px 0 0;
  color: #64748b;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
</style>
