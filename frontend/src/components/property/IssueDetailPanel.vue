<script setup lang="ts">
/**
 * F27 问题详情（F26 行展开 / 窄屏抽屉内容）
 *
 * 契约：
 *   - GET /issues/{iid}：详情＋依据（links）＋日志（logs）；
 *   - PATCH /issues/{iid}：只更新 status（三态）；
 *   - POST /issues/{iid}/logs：追加处理日志（最多 2000 字符）。
 *
 * 业务边界：
 *   - 状态迁移只按正式规则提供入口（见 utils/issues.ts），不把 Mock 行为当后端结论；
 *   - 不提供标题/描述编辑（契约 PATCH 只开放 status）、不提供删除或解除依据（无契约）；
 *   - 不伪造处理人/处理时间/处理结论；日志内容与时间只来自接口返回；
 *   - 依据类型五类：信息项、材料、看房记录、提取条目、核对项。信息项/材料/看房
 *     可跳转查看真实来源；提取条目与核对项当前无按 ID 读取的详情接口，只展示已存 label，
 *     不伪造原文。
 */
import { computed, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import {
  describeApiError,
  isNotFoundError,
  isStateIllegalError,
  isValidationError,
} from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import {
  ISSUE_STATUS_TONE,
  allowedIssueStatusActions,
  cloneIssue,
  issueStatusHint,
  type IssueStatusAction,
} from "../../utils/issues"
import { ISSUE_LINK_TARGET_TYPE_TEXT, ISSUE_STATUS_TEXT } from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import ItemSourceDrawer from "./ItemSourceDrawer.vue"
import MaterialDetailDrawer from "./MaterialDetailDrawer.vue"
import IssueLinkDialog from "./IssueLinkDialog.vue"
import type {
  Issue,
  IssueLink,
  IssueLinkTargetType,
  ItemDetail,
  Material,
} from "../../types/api"

const props = defineProps<{
  issueId: string
  pid: string
}>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "updated", issue: Issue): void
  (event: "open-viewing", viewingId: string): void
}>()

const issue = ref<Issue | null>(null)
const loading = ref(false)
const error = ref<string | null>(null)
const actionError = ref<string | null>(null)
const statusUpdating = ref(false)
const logDraft = ref("")
const logError = ref<string | null>(null)
const logSubmitting = ref(false)
const evidenceBusyKey = ref<string | null>(null)
const linkDialogOpen = ref(false)
const linkInitialType = ref<IssueLinkTargetType | null>(null)

const itemEvidence = ref<ItemDetail | null>(null)
const materialEvidence = ref<Material | null>(null)

let requestSeq = 0

const links = computed(() => issue.value?.links ?? [])

const sortedLogs = computed(() => {
  const logs = issue.value?.logs ?? []
  // created_at 未标 required；缺失时保持接口顺序，不伪造时间
  return [...logs].sort((left, right) => {
    const a = left.created_at ?? ""
    const b = right.created_at ?? ""
    if (a === "" || b === "") {
      return 0
    }
    return a.localeCompare(b)
  })
})

const statusActions = computed<IssueStatusAction[]>(() =>
  issue.value === null ? [] : allowedIssueStatusActions(issue.value.status),
)

function formatDateTime(iso: string | undefined): string {
  if (iso === undefined || iso === "") {
    return "—"
  }
  return iso.replace("T", " ").slice(0, 16)
}

function linkTypeText(link: IssueLink): string {
  const type = link.target_type
  return type === undefined ? "未知依据" : ISSUE_LINK_TARGET_TYPE_TEXT[type]
}

function linkLabel(link: IssueLink): string {
  const label = link.label?.trim() ?? ""
  return label === "" ? "（未命名依据）" : label
}

function linkKey(link: IssueLink, index: number): string {
  return `${link.target_type ?? "unknown"}:${link.target_id ?? "unknown"}:${index}`
}

function openLinkDialog(type: IssueLinkTargetType | null = null): void {
  linkInitialType.value = type
  linkDialogOpen.value = true
}

function isNavigable(link: IssueLink): boolean {
  if (link.target_id === undefined || link.target_id === "") {
    return false
  }
  return (
    link.target_type === "information_item" ||
    link.target_type === "material" ||
    link.target_type === "viewing_record"
  )
}

function evidenceActionText(link: IssueLink): string {
  switch (link.target_type) {
    case "information_item":
      return "查看档案来源"
    case "material":
      return "查看材料原文"
    case "viewing_record":
      return "查看看房记录"
    default:
      return ""
  }
}

async function loadIssue(silent = false): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  if (!silent) {
    loading.value = true
  }
  error.value = null
  try {
    const response = await apiRequest<Issue>({ path: `/issues/${props.issueId}` })
    if (seq !== requestSeq) {
      return
    }
    if (response.body === null) {
      error.value = "问题详情响应为空，请重试"
      return
    }
    issue.value = cloneIssue(response.body)
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    error.value = isNotFoundError(err) ? "问题不存在或不可访问" : describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

async function changeStatus(action: IssueStatusAction): Promise<void> {
  const current = issue.value
  if (current === null || statusUpdating.value) {
    return
  }
  if (action.confirm !== undefined) {
    const confirmed = await confirmAction(action.confirm)
    if (!confirmed) {
      return
    }
  }
  statusUpdating.value = true
  actionError.value = null
  try {
    const response = await apiRequest<Issue>({
      method: "PATCH",
      path: `/issues/${current.id}`,
      body: { status: action.status },
    })
    if (response.body === null) {
      actionError.value = "状态更新响应为空，请刷新详情确认"
      await loadIssue(true)
      return
    }
    const updated = cloneIssue(response.body)
    issue.value = updated
    emit("updated", updated)
    ElMessage.success(`问题状态已更新为「${ISSUE_STATUS_TEXT[action.status]}」`)
  } catch (err) {
    if (isStateIllegalError(err)) {
      actionError.value = "问题状态已变化或该迁移不被允许，已刷新详情。"
      await loadIssue(true)
      if (issue.value !== null) {
        emit("updated", issue.value)
      }
    } else if (isNotFoundError(err)) {
      actionError.value = "问题不存在或不可访问。"
    } else if (isValidationError(err)) {
      actionError.value = err.payload.message
    } else {
      actionError.value = describeApiError(err)
    }
  } finally {
    statusUpdating.value = false
  }
}

async function submitLog(): Promise<void> {
  const current = issue.value
  if (current === null || logSubmitting.value) {
    return
  }
  const content = logDraft.value.trim()
  if (content === "") {
    logError.value = "请填写跟进记录"
    return
  }
  if (content.length > 2000) {
    logError.value = "跟进记录不能超过 2000 个字符"
    return
  }
  logSubmitting.value = true
  logError.value = null
  try {
    const response = await apiRequest<null>({
      method: "POST",
      path: `/issues/${current.id}/logs`,
      body: { content },
    })
    if (response.status !== 201) {
      logError.value = "日志追加响应异常，请刷新详情确认"
      return
    }
    logDraft.value = ""
    ElMessage.success("已追加跟进记录")
    await loadIssue(true)
    if (issue.value !== null) {
      emit("updated", issue.value)
    }
  } catch (err) {
    if (isNotFoundError(err)) {
      logError.value = "问题不存在或不可访问。"
    } else if (isValidationError(err)) {
      logError.value = err.payload.message
    } else {
      logError.value = describeApiError(err)
    }
  } finally {
    logSubmitting.value = false
  }
}

async function openEvidence(link: IssueLink, index: number): Promise<void> {
  const targetId = link.target_id
  if (targetId === undefined || targetId === "") {
    return
  }
  const key = linkKey(link, index)
  if (evidenceBusyKey.value !== null) {
    return
  }
  if (link.target_type === "viewing_record") {
    emit("open-viewing", targetId)
    return
  }
  if (link.target_type !== "information_item" && link.target_type !== "material") {
    return
  }
  evidenceBusyKey.value = key
  try {
    if (link.target_type === "information_item") {
      const response = await apiRequest<ItemDetail>({ path: `/items/${targetId}` })
      if (response.body === null) {
        ElMessage.error("信息项详情为空，请重试")
        return
      }
      itemEvidence.value = response.body
    } else {
      const response = await apiRequest<Material>({ path: `/materials/${targetId}` })
      if (response.body === null) {
        ElMessage.error("材料详情为空，请重试")
        return
      }
      materialEvidence.value = response.body
    }
  } catch (err) {
    ElMessage.error(
      isNotFoundError(err) ? "来源不存在或不可访问" : describeApiError(err),
    )
  } finally {
    evidenceBusyKey.value = null
  }
}

async function onEvidenceLinked(): Promise<void> {
  await loadIssue(true)
  if (issue.value !== null) {
    emit("updated", issue.value)
  }
}

watch(
  () => [props.issueId, props.pid],
  () => {
    issue.value = null
    error.value = null
    actionError.value = null
    logDraft.value = ""
    logError.value = null
    linkDialogOpen.value = false
    itemEvidence.value = null
    materialEvidence.value = null
    void loadIssue()
  },
  { immediate: true },
)
</script>

<template>
  <section class="issue-detail" aria-label="问题详情">
    <header class="detail-head">
      <div class="detail-heading">
        <div class="detail-title-row">
          <h4 class="detail-title">{{ issue?.title ?? "问题详情" }}</h4>
          <StatusBadge
            v-if="issue !== null"
            :text="ISSUE_STATUS_TEXT[issue.status]"
            :tone="ISSUE_STATUS_TONE[issue.status]"
          />
        </div>
        <p v-if="issue !== null" class="detail-meta">
          <template v-if="issue.created_at">创建于 {{ formatDateTime(issue.created_at) }} · </template>
          相关依据 {{ links.length }} · 跟进 {{ sortedLogs.length }}
        </p>
      </div>
      <el-button size="small" @click="emit('close')">收起</el-button>
    </header>

    <p v-if="loading" class="detail-loading">正在加载问题详情…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="问题详情加载失败，请重试。"
      @retry="loadIssue()"
    />

    <template v-else-if="issue !== null">
      <el-alert
        v-if="actionError !== null"
        type="error"
        :title="actionError"
        show-icon
        :closable="false"
      />

      <section class="detail-section" aria-label="问题描述">
        <h5 class="section-title">问题情况</h5>
        <p v-if="(issue.description ?? '').trim() !== ''" class="description">
          {{ issue.description }}
        </p>
        <EmptyState v-else title="暂无描述" compact />
      </section>

      <section class="detail-section" aria-label="问题状态">
        <div class="section-head">
          <h5 class="section-title">状态</h5>
          <StatusBadge
            :text="ISSUE_STATUS_TEXT[issue.status]"
            :tone="ISSUE_STATUS_TONE[issue.status]"
          />
        </div>
        <p class="section-desc">{{ issueStatusHint(issue.status) }}</p>
        <div class="status-actions">
          <el-button
            v-for="action in statusActions"
            :key="action.status"
            size="small"
            :type="action.type"
            :loading="statusUpdating"
            @click="changeStatus(action)"
          >
            {{ action.label }}
          </el-button>
          <span v-if="statusActions.length === 0" class="status-note">
            当前状态无可用状态操作。
          </span>
        </div>
      </section>

      <section class="detail-section" aria-label="问题依据">
        <div class="section-head">
          <h5 class="section-title">相关依据（{{ links.length }}）</h5>
          <div class="evidence-actions">
            <el-button size="small" plain @click="openLinkDialog('material')">
              添加相关材料
            </el-button>
            <el-button size="small" plain @click="openLinkDialog('viewing_record')">
              关联看房记录
            </el-button>
            <el-button size="small" plain @click="openLinkDialog('information_item')">
              关联档案信息
            </el-button>
            <el-button size="small" type="primary" plain @click="openLinkDialog(null)">
              更多依据
            </el-button>
          </div>
        </div>
        <EmptyState
          v-if="links.length === 0"
          title="暂无相关依据"
          description="可以添加相关材料、关联看房记录，或从更多依据里选择其他内容。"
          compact
        />
        <ul v-else class="evidence-list">
          <li
            v-for="(link, index) in links"
            :key="linkKey(link, index)"
            class="evidence-item"
          >
            <div class="evidence-main">
              <StatusBadge :text="linkTypeText(link)" />
              <span class="evidence-label">{{ linkLabel(link) }}</span>
            </div>
            <el-button
              v-if="isNavigable(link)"
              size="small"
              text
              type="primary"
              :loading="evidenceBusyKey === linkKey(link, index)"
              @click="openEvidence(link, index)"
            >
              {{ evidenceActionText(link) }}
            </el-button>
            <span v-else class="evidence-note">只读内容</span>
          </li>
        </ul>
      </section>

      <section class="detail-section" aria-label="处理日志">
        <div class="section-head">
          <h5 class="section-title">跟进记录（{{ sortedLogs.length }}）</h5>
        </div>
        <EmptyState
          v-if="sortedLogs.length === 0"
          title="暂无跟进记录"
          description="记录联系房东、确认维修、复查结果等；跟进不会改变问题状态。"
          compact
        />
        <ul v-else class="log-list">
          <li v-for="(log, index) in sortedLogs" :key="log.id ?? index" class="log-item">
            <p class="log-content">{{ log.content ?? "" }}</p>
            <span class="log-time">{{ formatDateTime(log.created_at) }}</span>
          </li>
        </ul>

        <div class="log-form">
          <el-input
            v-model="logDraft"
            type="textarea"
            :rows="2"
            maxlength="2000"
            show-word-limit
            placeholder="记录本次跟进，例如：已联系中介、房东答应周末维修"
          />
          <el-alert
            v-if="logError !== null"
            type="error"
            :title="logError"
            show-icon
            :closable="false"
            class="log-error"
          />
          <div class="log-actions">
            <el-button
              size="small"
              type="primary"
              class="rm-brand-btn"
              :loading="logSubmitting"
              @click="submitLog"
            >
              追加跟进记录
            </el-button>
          </div>
        </div>
      </section>
    </template>

    <ItemSourceDrawer
      :item="itemEvidence"
      :pid="pid"
      :detail="itemEvidence ?? undefined"
      @close="itemEvidence = null"
    />
    <MaterialDetailDrawer :material="materialEvidence" @close="materialEvidence = null" />

    <IssueLinkDialog
      :open="linkDialogOpen"
      :issue-id="issueId"
      :pid="pid"
      :existing-links="links"
      :initial-target-type="linkInitialType"
      @close="linkDialogOpen = false"
      @linked="onEvidenceLinked"
    />
  </section>
</template>

<style scoped>
.issue-detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
  border: 1px solid var(--rm-primary-border);
  border-radius: var(--rm-radius);
  background: var(--rm-primary-soft);
  padding: 14px;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.detail-heading {
  min-width: 0;
}

.detail-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.detail-title {
  margin: 0;
  font-size: 15px;
  color: var(--rm-text-strong);
  word-break: break-word;
}

.detail-meta {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.detail-loading {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
}

.detail-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.evidence-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.section-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text);
}

.section-desc {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.description {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.status-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.status-note {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.evidence-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.evidence-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.evidence-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.evidence-label {
  font-size: 13px;
  color: var(--rm-text);
  word-break: break-word;
}

.evidence-note {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--rm-text-muted);
}

.log-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.log-item {
  padding: 8px 10px;
  border-left: 2px solid var(--rm-primary-border);
  background: #ffffff;
  border-radius: 0 4px 4px 0;
}

.log-content {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.log-time {
  display: block;
  margin-top: 4px;
  font-size: 12px;
  color: var(--rm-text-muted);
}

.log-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 4px;
}

.log-error {
  margin: 0;
}

.log-actions {
  display: flex;
  justify-content: flex-end;
}

@media (max-width: 768px) {
  .issue-detail {
    padding: 12px;
  }

  .detail-head {
    align-items: center;
  }

  .evidence-item {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
