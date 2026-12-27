<script setup lang="ts">
/**
 * F25 核对单项详情（抽屉）+ F07 逐项处置
 *
 * 契约：GET /verification-items/{viid}；
 *       POST /verification-items/{viid}/disposition {action: accept|modify|ignore|manual, excerpt?, note?}。
 * 处置只记录用户判断，不改档案、不给法律结论；manual 写入手填摘录后存储为 modified。
 */
import { computed, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import {
  describeApiError,
  isConflictError,
  isNotFoundError,
  isValidationError,
} from "../../utils/errors"
import { confirmAction } from "../../utils/confirm"
import { fetchAllPages } from "../../utils/paging"
import { verificationDispositionLabel, verificationDispositionTone, verificationTextMatchTone } from "../../utils/verifications"
import {
  verificationExcerptEmptyText,
  verificationItemDisplayHint,
  verificationItemSourceText,
  verificationRetrievalResultText,
  type RetrievalKind,
} from "../../utils/verificationRetrieval"
import {
  ITEM_CONFIRM_STATUS_TEXT,
  VERIFICATION_EVIDENCE_ROLE_TEXT,
  VERIFICATION_ITEM_CODE_TEXT,
  VERIFICATION_TEXT_MATCH_TEXT,
} from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import type { Item, VerificationItem, VerificationTaskStatus } from "../../types/api"

const props = withDefaults(
  defineProps<{
    itemId: string | null
    pid: string
    taskStatus?: VerificationTaskStatus
    /** 关联自动检索 Job 的真实状态；未知时保持中性提示 */
    retrievalKind?: RetrievalKind
  }>(),
  { retrievalKind: "unknown" },
)
const emit = defineEmits<{
  (event: "close"): void
  (event: "updated", item: VerificationItem): void
}>()

type DispositionMode = "modify" | "manual"

const item = ref<VerificationItem | null>(null)
const loading = ref(false)
const error = ref<string | null>(null)

const submitting = ref(false)
const submitError = ref<string | null>(null)
const mode = ref<DispositionMode | null>(null)
const excerptDraft = ref("")
const noteDraft = ref("")

const archiveItems = ref<Item[]>([])
const archiveItemsLoading = ref(false)
const archiveItemsError = ref<string | null>(null)
const selectedArchiveId = ref("")
const archiveLinking = ref(false)
const archiveLinkError = ref<string | null>(null)

let requestSeq = 0
let archiveSeq = 0

const canEdit = computed(
  () => props.taskStatus === "processing" && item.value?.disposition === "pending",
)

const retrievalResult = computed(() =>
  item.value === null ? "" : verificationRetrievalResultText(props.retrievalKind, item.value),
)

const displayHintText = computed(() =>
  item.value === null ? null : verificationItemDisplayHint(item.value, props.retrievalKind),
)

const excerptEmptyText = computed(() =>
  verificationExcerptEmptyText(props.retrievalKind, props.taskStatus !== "processing"),
)

const excerptSourceText = computed(() =>
  item.value === null || props.retrievalKind !== "succeeded"
    ? null
    : verificationItemSourceText(item.value),
)

function formatLocator(locator: VerificationItem["locator"]): string {
  if (locator === null || locator === undefined) {
    return "—"
  }
  const parts: string[] = []
  if (locator.page !== null && locator.page !== undefined) {
    parts.push(`第 ${locator.page} 页`)
  }
  if (locator.char_start !== null && locator.char_start !== undefined) {
    parts.push(`字符 ${locator.char_start}–${locator.char_end ?? "?"}`)
  }
  return parts.length === 0 ? "—" : parts.join(" · ")
}

async function loadItem(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  item.value = null
  error.value = null
  mode.value = null
  submitError.value = null
  excerptDraft.value = ""
  noteDraft.value = ""
  if (props.itemId === null) {
    return
  }
  loading.value = true
  try {
    const response = await apiRequest<VerificationItem>({
      path: `/verification-items/${props.itemId}`,
    })
    if (seq !== requestSeq) {
      return
    }
    if (response.body === null) {
      error.value = "核对单项响应为空，请重试"
      return
    }
    item.value = response.body
    selectedArchiveId.value = response.body.archive_item_id ?? ""
    void loadArchiveItems()
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    error.value = isNotFoundError(err) ? "核对单项不存在或不可访问" : describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

function openMode(next: DispositionMode): void {  if (item.value === null || submitting.value) {
    return
  }
  mode.value = next
  submitError.value = null
  noteDraft.value = item.value.disposition_note ?? ""
  excerptDraft.value = next === "modify" ? item.value.excerpt ?? "" : ""
}

function cancelMode(): void {
  if (submitting.value) {
    return
  }
  mode.value = null
  submitError.value = null
}

async function loadArchiveItems(): Promise<void> {
  if (props.pid === "") {
    return
  }
  archiveSeq += 1
  const seq = archiveSeq
  archiveItemsLoading.value = true
  archiveItemsError.value = null
  try {
    const list = await fetchAllPages<Item>(
      `/properties/${props.pid}/items`,
      () => seq === archiveSeq,
    )
    if (list === null || seq !== archiveSeq) {
      return
    }
    archiveItems.value = list
  } catch (err) {
    if (seq === archiveSeq) {
      archiveItemsError.value = describeApiError(err)
    }
  } finally {
    if (seq === archiveSeq) {
      archiveItemsLoading.value = false
    }
  }
}

async function linkArchiveItem(): Promise<void> {
  const current = item.value
  if (current === null || archiveLinking.value || selectedArchiveId.value === "") {
    return
  }
  archiveLinking.value = true
  archiveLinkError.value = null
  try {
    const response = await apiRequest<VerificationItem>({
      method: "POST",
      path: `/verification-items/${current.id}/archive-link`,
      body: { archive_item_id: selectedArchiveId.value },
    })
    if (response.body === null) {
      archiveLinkError.value = "关联响应为空，请重试。"
      return
    }
    item.value = { ...response.body }
    emit("updated", { ...response.body })
    ElMessage.success("已关联档案信息项")
  } catch (err) {
    if (isConflictError(err)) {
      archiveLinkError.value = "当前核对项已处置或任务已结束，不能修改档案关联。"
    } else if (isNotFoundError(err)) {
      archiveLinkError.value = "档案信息项不存在或不属于当前房源。"
    } else {
      archiveLinkError.value = describeApiError(err)
    }
  } finally {
    archiveLinking.value = false
  }
}

async function clearArchiveLink(): Promise<void> {
  const current = item.value
  if (current === null || archiveLinking.value) {
    return
  }
  const confirmed = await confirmAction({
    title: "清除档案关联",
    message: "清除后本核对项将不再与档案信息项对照；该操作不保留关联历史。",
    confirmText: "清除关联",
  })
  if (!confirmed) {
    return
  }
  archiveLinking.value = true
  archiveLinkError.value = null
  try {
    const response = await apiRequest<VerificationItem>({
      method: "DELETE",
      path: `/verification-items/${current.id}/archive-link`,
    })
    if (response.body === null) {
      archiveLinkError.value = "清除响应为空，请重试。"
      return
    }
    item.value = { ...response.body }
    selectedArchiveId.value = ""
    emit("updated", { ...response.body })
    ElMessage.success("已清除档案关联")
  } catch (err) {
    if (isConflictError(err)) {
      archiveLinkError.value = "当前核对项已处置或任务已结束，不能修改档案关联。"
    } else if (isNotFoundError(err)) {
      archiveLinkError.value = "核对项不存在或不可访问。"
    } else {
      archiveLinkError.value = describeApiError(err)
    }
  } finally {
    archiveLinking.value = false
  }
}

function archiveItemLabel(item: Item): string {
  return `${item.name} · ${ITEM_CONFIRM_STATUS_TEXT[item.confirm_status]}`
}

async function submitDisposition(action: "accept" | "modify" | "ignore" | "manual"): Promise<void> {
  const current = item.value
  if (current === null || submitting.value) {
    return
  }
  const needsExcerpt = action === "modify" || action === "manual"
  const excerpt = excerptDraft.value.trim()
  if (needsExcerpt && excerpt === "") {
    submitError.value = action === "manual" ? "请填写手填摘录" : "请填写修改后的摘录"
    return
  }
  submitting.value = true
  submitError.value = null
  try {
    const response = await apiRequest<VerificationItem>({
      method: "POST",
      path: `/verification-items/${current.id}/disposition`,
      body: {
        action,
        excerpt: needsExcerpt ? excerpt : null,
        note: noteDraft.value.trim() === "" ? null : noteDraft.value,
      },
    })
    if (response.body === null) {
      submitError.value = "处置响应为空，请刷新后确认。"
      return
    }
    item.value = { ...response.body }
    emit("updated", { ...response.body })
    mode.value = null
    ElMessage.success(
      action === "accept"
        ? "已接受该项"
        : action === "ignore"
          ? "已忽略该项"
          : action === "manual"
            ? "已保存手动填写的合同内容"
            : "已保存修改后的合同内容",
    )
  } catch (err) {
    if (isNotFoundError(err)) {
      submitError.value = "核对项不存在或不可访问。"
    } else if (isConflictError(err) || isValidationError(err)) {
      submitError.value = describeApiError(err)
    } else {
      submitError.value = describeApiError(err)
    }
  } finally {
    submitting.value = false
  }
}

watch(() => props.itemId, () => void loadItem(), { immediate: true })
</script>

<template>
  <el-drawer
    :model-value="props.itemId !== null"
    :with-header="false"
    size="min(100vw, 560px)"
    class="verification-item-drawer"
    @close="emit('close')"
  >
    <div class="item-drawer">
      <header class="drawer-head">
        <h3 class="drawer-title">核对单项</h3>
        <el-button size="small" @click="emit('close')">关闭</el-button>
      </header>

      <p v-if="loading" class="state-loading">正在加载核对单项…</p>
      <ErrorState
        v-else-if="error !== null"
        :message="error"
        hint="核对单项加载失败，请重试。"
        @retry="loadItem"
      />

      <template v-else-if="item !== null">
        <section class="drawer-section" aria-label="核对项基本信息">
          <div class="title-row">
            <h4 class="item-title">{{ VERIFICATION_ITEM_CODE_TEXT[item.item_code] }}</h4>
            <StatusBadge
              :text="verificationDispositionLabel(item.disposition)"
              :tone="verificationDispositionTone(item.disposition)"
            />
          </div>
          <dl class="meta-list">
            <div class="meta-row">
              <dt>检索结果</dt>
              <dd data-testid="verification-item-retrieval-result">{{ retrievalResult }}</dd>
            </div>
            <div class="meta-row">
              <dt>字面判断</dt>
              <dd>
                <StatusBadge
                  v-if="item.text_match"
                  :text="VERIFICATION_TEXT_MATCH_TEXT[item.text_match]"
                  :tone="verificationTextMatchTone(item.text_match)"
                />
                <span v-else>—</span>
              </dd>
            </div>
            <div class="meta-row">
              <dt>原文定位</dt>
              <dd>{{ formatLocator(item.locator) }}</dd>
            </div>
          </dl>
          <p v-if="displayHintText !== null" class="hint-text">{{ displayHintText }}</p>
        </section>

        <section class="drawer-section" aria-label="合同摘录">
          <h4 class="section-title">合同里的相关原文</h4>
          <p v-if="item.excerpt" class="excerpt">{{ item.excerpt }}</p>
          <EmptyState
            v-else
            title="没有摘录"
            :description="excerptEmptyText"
            compact
          />
          <p v-if="excerptSourceText !== null" class="excerpt-source" data-testid="verification-excerpt-source">
            {{ excerptSourceText }}
          </p>
          <p v-if="item.manual_excerpt" class="manual-excerpt">
            手填摘录：{{ item.manual_excerpt }}
          </p>
        </section>

        <section class="drawer-section" aria-label="档案值">
          <h4 class="section-title">对应的房源档案信息</h4>
          <p class="archive-link-status">
            {{ item.archive_link_status === "linked" ? "已关联档案信息" : "未关联档案信息" }}
          </p>
          <p v-if="item.archive_value" class="excerpt">{{ item.archive_value }}</p>
          <EmptyState v-else title="没有可比对的档案值" compact />

          <div class="archive-link-form">
            <el-select
              v-model="selectedArchiveId"
              filterable
              clearable
              class="archive-select"
              :loading="archiveItemsLoading"
              placeholder="选择对应的房源信息"
            >
              <el-option
                v-for="candidate in archiveItems"
                :key="candidate.id"
                :value="candidate.id"
                :label="archiveItemLabel(candidate)"
              />
            </el-select>
            <el-button
              size="small"
              type="primary"
              :loading="archiveLinking"
              :disabled="selectedArchiveId === '' || !canEdit"
              @click="linkArchiveItem"
            >
              关联对应的房源信息
            </el-button>
            <el-button
              v-if="item.archive_link_status === 'linked'"
              size="small"
              :loading="archiveLinking"
              :disabled="!canEdit"
              @click="clearArchiveLink"
            >
              取消关联
            </el-button>
          </div>
          <el-alert
            v-if="archiveItemsError !== null"
            type="warning"
            :title="archiveItemsError"
            :closable="false"
            show-icon
          />
          <p v-if="archiveLinkError !== null" class="field-error">{{ archiveLinkError }}</p>
        </section>

        <section class="drawer-section" aria-label="核对证据">
          <h4 class="section-title">相关证据（{{ item.evidence.length }}）</h4>
          <EmptyState v-if="item.evidence.length === 0" title="暂无可展示证据" compact />
          <ul v-else class="evidence-list">
            <li v-for="(evidence, index) in item.evidence" :key="`${index}-${evidence.role ?? 'role'}`" class="evidence-item">
              <StatusBadge
                v-if="evidence.role"
                :text="VERIFICATION_EVIDENCE_ROLE_TEXT[evidence.role]"
              />
              <span class="evidence-label">{{ evidence.label ?? "未命名证据" }}</span>
              <p v-if="evidence.excerpt" class="evidence-excerpt">{{ evidence.excerpt }}</p>
            </li>
          </ul>
        </section>

        <section class="drawer-section" aria-label="逐项处置">
          <h4 class="section-title">逐项处置</h4>
          <p class="section-desc">只影响本核对项，不修改档案，也不判断合同法律效力。</p>
          <el-alert
            v-if="!canEdit"
            type="info"
            :closable="false"
            show-icon
            title="该核对任务或这一项已经结束处理，只能查看；如需重新判断，请发起新的核对任务。"
          />
          <template v-else>
          <div class="disposition-actions">
            <el-button
              size="small"
              type="success"
              plain
              :disabled="submitting"
              @click="submitDisposition('accept')"
            >
              确认这段合同内容
            </el-button>
            <el-button
              size="small"
              :disabled="submitting"
              @click="openMode('modify')"
            >
              修改识别出的合同内容
            </el-button>
            <el-button
              size="small"
              :disabled="submitting"
              @click="submitDisposition('ignore')"
            >
              暂不处理此项
            </el-button>
            <el-button
              size="small"
              :disabled="submitting"
              @click="openMode('manual')"
            >
              手动填写合同内容
            </el-button>
          </div>

          <div v-if="mode !== null" class="disposition-form">
            <label class="form-label" for="verification-excerpt">
              {{ mode === "manual" ? "手动填写合同内容" : "修改后的合同内容" }}
            </label>
            <el-input
              id="verification-excerpt"
              v-model="excerptDraft"
              type="textarea"
              :rows="3"
              maxlength="2000"
              show-word-limit
              :placeholder="
                mode === 'manual' ? '填写合同中实际看到的条款内容' : '修改识别出的合同内容'
              "
            />
            <el-input
              v-model="noteDraft"
              maxlength="500"
              show-word-limit
              placeholder="处理备注（可选）"
            />
            <div class="form-actions">
              <el-button size="small" :disabled="submitting" @click="cancelMode">取消</el-button>
              <el-button
                size="small"
                type="primary"
                class="rm-brand-btn"
                :loading="submitting"
                @click="submitDisposition(mode)"
              >
                提交{{ mode === "manual" ? "手填摘录" : "修改" }}
              </el-button>
            </div>
          </div>

          <p v-if="submitting" class="state-loading">正在提交处置…</p>
          <p v-if="submitError !== null" class="field-error">{{ submitError }}</p>
          </template>
        </section>

        <p v-if="item.disposition_note" class="disposition-note">
          处理备注：{{ item.disposition_note }}
        </p>
      </template>
    </div>
  </el-drawer>
</template>

<style scoped>
.item-drawer {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.drawer-title {
  margin: 0;
  font-size: 16px;
  color: var(--rm-text-strong);
}

.drawer-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.item-title {
  margin: 0;
  font-size: 14px;
  color: var(--rm-text-strong);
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

.disposition-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.archive-link-status {
  margin: 0;
  font-size: 12.5px;
  color: var(--rm-text-secondary);
}

.archive-link-form {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.archive-select {
  flex: 1;
  min-width: 180px;
}

.disposition-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 4px;
  padding: 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
}

.form-label {
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.state-loading {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.meta-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.meta-row {
  display: flex;
  gap: 8px;
  font-size: 13px;
}

.meta-row dt {
  flex: 0 0 72px;
  color: var(--rm-text-secondary);
}

.meta-row dd {
  margin: 0;
  color: var(--rm-text);
}

.hint-text {
  margin: 0;
  font-size: 12px;
  color: var(--rm-warning);
  line-height: 1.6;
}

.found-note {
  margin: 0;
  padding: 8px 10px;
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.excerpt {
  margin: 0;
  padding: 8px 10px;
  border-left: 2px solid var(--rm-primary-border);
  background: var(--rm-primary-soft);
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.excerpt-source {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.manual-excerpt {
  margin: 0;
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
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.evidence-label {
  margin-left: 8px;
  font-size: 13px;
  color: var(--rm-text);
}

.evidence-excerpt {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.disposition-note {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}
</style>
