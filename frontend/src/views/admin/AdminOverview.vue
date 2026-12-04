<script setup lang="ts">
import { onMounted, ref } from "vue"
import { getAdminOverview, type AdminOverview } from "../../api/admin"
import { ApiError } from "../../api/http"

const data = ref<AdminOverview | null>(null)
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
    data.value = await getAdminOverview()
  } catch (reason) {
    data.value = null
    error.value = toError(reason)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <section>
    <div class="page-head">
      <div>
        <h1>概览</h1>
        <p class="page-note">全系统真实数据；加载失败不会显示为 0。</p>
      </div>
      <el-button :loading="loading" @click="load">刷新</el-button>
    </div>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      title="概览加载失败"
    >
      <p>{{ error.message }}</p>
      <p v-if="error.requestId" class="request-id">request_id: {{ error.requestId }}</p>
    </el-alert>

    <div v-if="loading && !data" class="state">加载中...</div>

    <template v-if="data">
      <h2>业务数据</h2>
      <div class="metric-grid">
        <el-card shadow="never">
          <div class="metric-label">计划</div>
          <div class="metric-value">{{ data.plans }}</div>
        </el-card>
        <el-card shadow="never">
          <div class="metric-label">房源</div>
          <div class="metric-value">{{ data.properties }}</div>
        </el-card>
        <el-card shadow="never">
          <div class="metric-label">材料待处理</div>
          <div class="metric-value">{{ data.materials.pending }}</div>
          <div class="metric-hint">pending，不含已删除与图片 stored</div>
        </el-card>
        <el-card shadow="never">
          <div class="metric-label">材料失败</div>
          <div class="metric-value">{{ data.materials.failed }}</div>
          <div class="metric-hint">解析失败 + 提取失败，不含已删除</div>
        </el-card>
      </div>

      <h2>任务健康</h2>
      <p class="page-note">当前快照；failed / needs_manual 为当前累计，不设时间窗口。</p>
      <div class="metric-grid">
        <el-card shadow="never">
          <div class="metric-label">排队中</div>
          <div class="metric-value">{{ data.jobs.queued }}</div>
        </el-card>
        <el-card shadow="never">
          <div class="metric-label">执行中</div>
          <div class="metric-value">{{ data.jobs.running }}</div>
        </el-card>
        <el-card shadow="never">
          <div class="metric-label">已失败</div>
          <div class="metric-value">{{ data.jobs.failed }}</div>
        </el-card>
        <el-card shadow="never">
          <div class="metric-label">需人工处理</div>
          <div class="metric-value">{{ data.jobs.needs_manual }}</div>
          <div class="metric-hint">当前主要来自材料清理任务耗尽</div>
        </el-card>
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
}

h2 {
  margin: 28px 0 10px;
  font-size: 18px;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 14px;
}

.metric-label {
  color: #64748b;
  font-size: 13px;
}

.metric-value {
  margin-top: 8px;
  font-size: 30px;
  font-weight: 600;
  color: #1f2d3d;
}

.metric-hint {
  margin-top: 8px;
  color: #94a3b8;
  font-size: 12px;
  line-height: 1.4;
}

.state {
  padding: 24px;
  color: #64748b;
}

.request-id {
  margin: 6px 0 0;
  color: #64748b;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
</style>
