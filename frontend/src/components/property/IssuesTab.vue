<script setup lang="ts">
/**
 * F26 问题列表（房源工作台「问题」页签，含 F27 行展开详情）
 *
 * 正式定义：
 *   - 按跟踪中 / 已解决 / 已关闭但未解决三态分列，没有笼统的“完成”；
 *   - 手动创建问题（POST /properties/{pid}/issues），创建后为跟踪中；
 *   - 打开详情（F27）阅读描述、依据与日志，并把状态改为三态之一；
 *   - 问题可由看房观察、沟通条目处置（新建/关联已有问题）或手动创建产生；
 *     本页只读取这些来源，不伪造来源或依据。
 *
 * 展示方式（02 前端实现方案）：桌面三态分列＋行展开；窄屏（<768px）详情为抽屉。
 * 页面上下文：选中问题写入 ?issue=，刷新/返回保持；从依据跳转看房时清掉 issue 参数。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError } from "../../utils/errors"
import { ISSUE_STATUS_TONE, cloneIssue } from "../../utils/issues"
import { ISSUE_STATUS_TEXT } from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import IssueCreateDialog from "./IssueCreateDialog.vue"
import IssueDetailPanel from "./IssueDetailPanel.vue"
import type { Issue, IssueStatus } from "../../types/api"

const props = defineProps<{ pid: string; propertyName?: string }>()

const route = useRoute()
const router = useRouter()

interface IssueColumn {
  status: IssueStatus
  title: string
}

const COLUMNS: readonly IssueColumn[] = [
  { status: "tracking", title: "跟踪中" },
  { status: "resolved", title: "已解决" },
  { status: "closed_unresolved", title: "已关闭但未解决" },
]

const issues = ref<Issue[]>([])
const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)
const createOpen = ref(false)
const expandedId = ref<string | null>(null)
const isNarrow = ref(false)

let requestSeq = 0
let mediaQuery: MediaQueryList | null = null

const columns = computed(() =>
  COLUMNS.map((column) => ({
    ...column,
    issues: issues.value.filter((issue) => issue.status === column.status),
  })),
)

function linkCount(issue: Issue, targetType: string): number {
  return (issue.links ?? []).filter((link) => link.target_type === targetType).length
}

function materialCount(issue: Issue): number {
  return linkCount(issue, "material")
}

function viewingCount(issue: Issue): number {
  return linkCount(issue, "viewing_record")
}

function latestFollowUp(issue: Issue): string {
  const logs = (issue.logs ?? []).filter((log) => (log.content ?? "").trim() !== "")
  const last = logs[logs.length - 1]
  const content = last?.content?.trim() ?? ""
  return content.length > 60 ? `${content.slice(0, 60)}…` : content
}

const selectedIssue = computed(
  () => issues.value.find((issue) => issue.id === expandedId.value) ?? null,
)

function formatDateTime(iso: string | undefined): string {
  if (iso === undefined || iso === "") {
    return ""
  }
  return iso.replace("T", " ").slice(0, 16)
}

function descriptionPreview(issue: Issue): string {
  const description = issue.description?.trim() ?? ""
  return description
}

function queryIssueId(): string | null {
  const raw = route.query.issue
  return typeof raw === "string" && raw !== "" ? raw : null
}

function syncIssueQuery(id: string | null): void {
  const current = queryIssueId()
  if (current === id) {
    return
  }
  const query = { ...route.query }
  if (id === null) {
    delete query.issue
  } else {
    query.issue = id
  }
  void router.replace({ query })
}

function reconcileSelection(): void {
  const currentId = expandedId.value
  if (currentId !== null && !issues.value.some((issue) => issue.id === currentId)) {
    expandedId.value = null
    syncIssueQuery(null)
  }
  if (expandedId.value !== null) {
    return
  }
  const fromQuery = queryIssueId()
  if (fromQuery === null) {
    return
  }
  if (issues.value.some((issue) => issue.id === fromQuery)) {
    expandedId.value = fromQuery
  } else {
    syncIssueQuery(null)
  }
}

async function loadIssues(silent = false): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  if (silent) {
    refreshing.value = true
  } else {
    loading.value = true
  }
  error.value = null
  try {
    // 最新契约：问题列表分页（page/size，默认 20）。逐页拉全后再按三态分列。
    const items = await fetchAllPages<Issue>(
      `/properties/${props.pid}/issues`,
      () => seq === requestSeq,
    )
    if (items === null || seq !== requestSeq) {
      return
    }
    issues.value = items.map(cloneIssue)
    reconcileSelection()
  } catch (err) {
    if (seq === requestSeq) {
      error.value = describeApiError(err)
    }
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

function toggleIssue(id: string): void {
  if (expandedId.value === id) {
    closeDetail()
    return
  }
  expandedId.value = id
  syncIssueQuery(id)
}

function closeDetail(): void {
  expandedId.value = null
  syncIssueQuery(null)
}

function onCreated(created: Issue): void {
  const clone = cloneIssue(created)
  issues.value = [clone, ...issues.value]
  expandedId.value = clone.id
  syncIssueQuery(clone.id)
  ElMessage.success("已创建问题")
  void loadIssues(true)
}

function onIssueUpdated(updated: Issue): void {
  const clone = cloneIssue(updated)
  issues.value = issues.value.map((issue) => (issue.id === clone.id ? clone : issue))
}

function openViewing(viewingId: string): void {
  const query: Record<string, string> = {}
  for (const [key, value] of Object.entries(route.query)) {
    if (key !== "issue" && typeof value === "string") {
      query[key] = value
    }
  }
  query.tab = "viewings"
  query.viewing = viewingId
  void router.replace({ query })
}

function onMediaChange(event: MediaQueryListEvent): void {
  isNarrow.value = event.matches
}

watch(
  () => props.pid,
  () => {
    issues.value = []
    expandedId.value = null
    error.value = null
    loading.value = false
    refreshing.value = false
    void loadIssues()
  },
  { immediate: true },
)

watch(
  () => route.query.issue,
  (raw) => {
    if (typeof raw !== "string" || raw === "") {
      if (expandedId.value !== null) {
        expandedId.value = null
      }
      return
    }
    if (raw === expandedId.value) {
      return
    }
    if (issues.value.some((issue) => issue.id === raw)) {
      expandedId.value = raw
    }
  },
)

onMounted(() => {
  mediaQuery = window.matchMedia("(max-width: 1199px)")
  isNarrow.value = mediaQuery.matches
  mediaQuery.addEventListener("change", onMediaChange)
})

onBeforeUnmount(() => {
  requestSeq += 1
  mediaQuery?.removeEventListener("change", onMediaChange)
  mediaQuery = null
})
</script>

<template>
  <div class="issues-tab">
    <header class="issues-toolbar">
      <div class="head-actions">
        <el-button
          size="small"
          :loading="refreshing"
          :disabled="loading"
          @click="loadIssues(true)"
        >
          刷新
        </el-button>
        <el-button
          size="small"
          type="primary"
          class="rm-brand-btn"
          :disabled="loading"
          @click="createOpen = true"
        >
          新建问题
        </el-button>
      </div>
    </header>

    <p v-if="loading" class="issues-loading">正在加载问题列表…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="问题列表加载失败，请重试。"
      @retry="loadIssues()"
    />

    <template v-else>
      <div class="issue-board">
        <section
          v-for="column in columns"
          :key="column.status"
          class="issue-column"
          :aria-label="`${column.title}的问题`"
        >
          <header class="column-head">
            <div class="column-heading">
              <h5 class="column-title">{{ column.title }}</h5>
              <span class="column-count">{{ column.issues.length }}</span>
            </div>
          </header>

          <EmptyState
            v-if="column.issues.length === 0"
            :title="`暂无${column.title}的问题`"
            compact
          />

          <div v-else class="column-list">
            <template v-for="issue in column.issues" :key="issue.id">
              <button
                type="button"
                class="issue-card"
                :class="{ 'issue-card-active': issue.id === expandedId }"
                :aria-expanded="issue.id === expandedId"
                @click="toggleIssue(issue.id)"
              >
                <span class="issue-card-top">
                  <span class="issue-title">{{ issue.title }}</span>
                  <StatusBadge
                    :text="ISSUE_STATUS_TEXT[issue.status]"
                    :tone="ISSUE_STATUS_TONE[issue.status]"
                  />
                </span>
                <span class="issue-property">
                  房源：{{ props.propertyName?.trim() || "当前房源" }}
                </span>
                <span v-if="descriptionPreview(issue) !== ''" class="issue-desc">
                  {{ descriptionPreview(issue) }}
                </span>
                <span v-if="latestFollowUp(issue) !== ''" class="issue-followup">
                  最近跟进：{{ latestFollowUp(issue) }}
                </span>
                <span class="issue-meta">
                  材料 {{ materialCount(issue) }} · 看房记录 {{ viewingCount(issue) }} ·
                  跟进 {{ (issue.logs ?? []).length }}
                  <template v-if="issue.created_at">
                    · {{ formatDateTime(issue.created_at) }}
                  </template>
                  <span class="issue-open">{{ issue.id === expandedId ? "收起详情" : "查看详情" }}</span>
                </span>
              </button>

              <IssueDetailPanel
                v-if="!isNarrow && issue.id === expandedId"
                :issue-id="issue.id"
                :pid="pid"
                @close="closeDetail"
                @updated="onIssueUpdated"
                @open-viewing="openViewing"
              />
            </template>
          </div>
        </section>
      </div>
    </template>

    <el-drawer
      v-if="isNarrow"
      :model-value="selectedIssue !== null"
      :with-header="false"
      size="100%"
      class="issue-detail-drawer"
      @close="closeDetail"
    >
      <IssueDetailPanel
        v-if="selectedIssue !== null"
        :issue-id="selectedIssue.id"
        :pid="pid"
        @close="closeDetail"
        @updated="onIssueUpdated"
        @open-viewing="openViewing"
      />
    </el-drawer>

    <IssueCreateDialog v-model="createOpen" :pid="pid" @created="onCreated" />
  </div>
</template>

<style scoped>
.issues-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.issues-toolbar {
  display: flex;
  justify-content: flex-end;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.issues-loading {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
}

.issue-board {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
  align-items: start;
}

.issue-column {
  display: flex;
  flex-direction: column;
  gap: 9px;
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface-subtle);
}

.column-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.column-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.column-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 13px;
  font-weight: 700;
}

.column-count {
  display: inline-block;
  min-width: 18px;
  padding: 0 6px;
  border-radius: 5px;
  background: var(--rm-surface);
  color: var(--rm-text-secondary);
  font-size: 11px;
  font-weight: 650;
  line-height: 18px;
  text-align: center;
}

.column-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.issue-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  box-sizing: border-box;
  padding: 11px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface);
  text-align: left;
  font: inherit;
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.issue-card:hover {
  border-color: var(--rm-primary-border);
  box-shadow: var(--rm-shadow-card);
}

.issue-card:focus-visible {
  outline: 2px solid var(--rm-primary-soft-strong);
  outline-offset: 1px;
}

.issue-card-active {
  border-color: var(--rm-primary);
  background: var(--rm-primary-soft);
  box-shadow: 0 0 0 1px rgba(37, 99, 235, 0.08);
}

.issue-card-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.issue-title {
  color: var(--rm-text-strong);
  font-size: 12.5px;
  font-weight: 650;
  line-height: 1.5;
  word-break: break-word;
}

.issue-desc {
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.issue-property {
  font-size: 11.5px;
  color: var(--rm-text-muted);
  line-height: 1.5;
}

.issue-followup {
  font-size: 11.5px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.issue-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--rm-text-muted);
}

.issue-open {
  flex-shrink: 0;
  color: var(--rm-primary-strong);
}

@media (max-width: 900px) {
  .issue-board {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (min-width: 901px) and (max-width: 1199px) {
  .issue-board {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .issues-toolbar {
    justify-content: stretch;
  }

  .head-actions {
    width: 100%;
    justify-content: flex-end;
  }

  .issue-column {
    padding: 10px;
  }
}
</style>

<style>
/* el-drawer 内容由 teleport 渲染，窄屏下让详情占满宽度并去掉默认内边距挤压 */
.issue-detail-drawer .el-drawer__body {
  padding: 12px;
}
</style>
