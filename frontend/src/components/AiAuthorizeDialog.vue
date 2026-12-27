<script setup lang="ts">
/**
 * P3.2-A 统一授权确认弹窗（材料/沟通/看房/合同四个入口共用）。
 *
 * 边界：
 *   - 默认不勾选同意；仅当 AI 状态 ready、用户勾选同意且不在提交中时才可确认；
 *   - 取消只关闭弹窗，由父组件保证不发起 Job 创建或授权请求；
 *   - 不在前端保存或展示 API Key；不把“已授权”描述成“已开始/已完成”。
 */
import { computed, ref, watch } from "vue"
import {
  MAX_OUTPUT_TOKENS,
  aiStateGuidance,
  aiStateLabel,
  isAiReady,
  jobAuthorizationPhase,
  jobPhaseHint,
  type AiJobContext,
} from "../utils/aiStatus"
import type { AiStatus, Job } from "../types/api"

const props = withDefaults(
  defineProps<{
    open: boolean
    context: AiJobContext
    aiStatus: AiStatus | null
    job?: Job | null
    submitting?: boolean
    error?: string | null
    title?: string
    confirmLabel?: string
    statusLoading?: boolean
  }>(),
  {
    job: null,
    submitting: false,
    error: null,
    title: "",
    confirmLabel: "",
    statusLoading: false,
  },
)

const emit = defineEmits<{
  (event: "cancel"): void
  (event: "confirm"): void
}>()

const consent = ref(false)

watch(
  () => props.open,
  (open) => {
    if (open) {
      consent.value = false
    }
  },
)

const ready = computed(() => isAiReady(props.aiStatus))
const phase = computed(() => jobAuthorizationPhase(props.job, props.aiStatus))
const guidance = computed(() => {
  if (props.statusLoading && props.aiStatus === null) {
    return null
  }
  if (!ready.value && props.aiStatus !== null) {
    return aiStateGuidance(props.aiStatus) ?? jobPhaseHint(phase.value, props.context, props.job, props.aiStatus)
  }
  return jobPhaseHint(phase.value, props.context, props.job, props.aiStatus)
})
const guideLine = computed(() =>
  ready.value ? jobPhaseHint(phase.value, props.context, props.job, props.aiStatus) : null,
)

const dialogTitle = computed(() => {
  if (props.title !== "") {
    return props.title
  }
  switch (props.context) {
    case "material":
      return "授权智能识别材料内容"
    case "communication":
      return "授权提取沟通候选"
    case "viewing":
      return "授权整理看房观察"
    case "verification":
      return "授权自动检索合同内容"
  }
})

const confirmText = computed(() => {
  if (props.confirmLabel !== "") {
    return props.confirmLabel
  }
  if (phase.value === "stale") {
    return "重新授权"
  }
  switch (props.context) {
    case "material":
      return "授权并识别"
    case "communication":
      return "授权并提取"
    case "viewing":
      return "授权并整理"
    case "verification":
      return "授权并检索"
  }
})

const dataSummary = computed(() => {
  switch (props.context) {
    case "material":
      return "当前材料的已解析文本与关联房源上下文（不发送其他材料或其他账号数据）"
    case "communication":
      return "当前沟通版本的原文及关联房源上下文（不发送其他账号数据）"
    case "viewing":
      return "当前看房记录的文字观察与关联房源上下文（不发送其他看房记录）"
    case "verification":
      return "当前合同材料文本与关联的档案、沟通核对上下文（不发送其他账号数据）"
  }
})

const providerLabel = computed(() => {
  if (props.aiStatus === null) {
    return "DeepSeek"
  }
  const provider = props.aiStatus.provider.trim()
  if (provider === "" || provider.toLowerCase() === "deepseek") {
    return "DeepSeek"
  }
  return provider
})

const modelLabel = computed(() => props.aiStatus?.model.trim() || "deepseek-flash")
const maxCalls = computed(() => Math.max(1, props.aiStatus?.max_calls_per_job ?? 1))
const timeoutSeconds = computed(() => Math.max(1, props.aiStatus?.timeout_seconds ?? 120))

const statusText = computed(() => {
  if (props.statusLoading && props.aiStatus === null) {
    return "正在读取智能识别状态…"
  }
  return aiStateLabel(props.aiStatus)
})

const canConfirm = computed(
  () => ready.value && consent.value && !props.submitting,
)

function cancel(): void {
  if (props.submitting) {
    return
  }
  emit("cancel")
}

function confirm(): void {
  if (!canConfirm.value) {
    return
  }
  emit("confirm")
}
</script>

<template>
  <div v-if="open" class="ai-dialog-mask" data-testid="ai-authorize-dialog">
    <section
      class="ai-dialog"
      role="dialog"
      aria-modal="true"
      :aria-label="dialogTitle"
      tabindex="-1"
    >
      <header class="ai-dialog-head">
        <h3 class="ai-dialog-title">{{ dialogTitle }}</h3>
        <p class="ai-dialog-subtitle">调用外部模型前，请确认本次任务的数据范围与费用。</p>
      </header>

      <div class="ai-dialog-body">
        <div class="ai-status-box" data-testid="ai-authorize-status">
          <span class="ai-status-label">智能识别状态</span>
          <span class="ai-status-value">{{ statusText }}</span>
        </div>

        <div
          v-if="!ready"
          class="ai-guidance ai-guidance-warning"
          data-testid="ai-authorize-guidance"
          role="alert"
        >
          <p>{{ guidance ?? "智能识别当前不可用，请先完成本地配置与账号绑定。" }}</p>
          <p v-if="aiStatus === null && !statusLoading">暂时无法读取智能识别状态，请稍后重试或检查本机 RentMate 服务。</p>
        </div>

        <div
          v-else-if="guideLine"
          class="ai-guidance"
          data-testid="ai-authorize-guidance"
        >
          {{ guideLine }}
        </div>

        <dl class="ai-notice-list">
          <div class="ai-notice-row">
            <dt>模型服务</dt>
            <dd>{{ providerLabel }} / {{ modelLabel }}</dd>
          </div>
          <div class="ai-notice-row">
            <dt>发送的数据</dt>
            <dd>{{ dataSummary }}</dd>
          </div>
          <div class="ai-notice-row">
            <dt>调用与费用</dt>
            <dd>
              本次任务最多调用模型 {{ maxCalls }} 次，单次超时 {{ timeoutSeconds }} 秒，单次输出上限
              {{ MAX_OUTPUT_TOKENS }} tokens。调用将使用你在{{ providerLabel }}处的账户，可能产生费用，请确认额度。
            </dd>
          </div>
          <div class="ai-notice-row">
            <dt>隐私与限制</dt>
            <dd>
              不会发送 API Key、账号密码、Cookie 或其他账号数据。输入超过长度上限时会截断并明确标记，
              不会把截断结果宣称为完整的识别或核对结果。
            </dd>
          </div>
          <div class="ai-notice-row">
            <dt>结果边界</dt>
            <dd>
              识别结果只是待你确认的候选或核对参考，不会自动写入已确认档案，也不会直接修改已有处置结果。
            </dd>
          </div>
        </dl>

        <el-alert
          v-if="error !== null && error !== ''"
          type="error"
          :title="error"
          show-icon
          :closable="false"
        />

        <label class="ai-consent" :class="{ 'ai-consent-disabled': !ready }">
          <input
            v-model="consent"
            type="checkbox"
            data-testid="ai-authorize-consent"
            :disabled="!ready || submitting"
          />
          <span>
            我已知悉：本次授权会调用外部模型，可能产生费用，并会发送上述任务数据；结果需由我确认。
          </span>
        </label>
      </div>

      <footer class="ai-dialog-actions">
        <button
          type="button"
          class="ai-btn"
          data-testid="ai-authorize-cancel"
          :disabled="submitting"
          @click="cancel"
        >
          取消
        </button>
        <button
          type="button"
          class="ai-btn ai-btn-primary"
          data-testid="ai-authorize-confirm"
          :disabled="!canConfirm"
          :aria-disabled="!canConfirm"
          @click="confirm"
        >
          {{ submitting ? "正在提交授权…" : confirmText }}
        </button>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.ai-dialog-mask {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: rgba(15, 23, 42, 0.42);
  box-sizing: border-box;
}

.ai-dialog {
  width: min(100%, 620px);
  max-height: calc(100vh - 40px);
  overflow-y: auto;
  background: var(--rm-surface, #ffffff);
  color: var(--rm-text, #1f2937);
  border-radius: 14px;
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.24);
  outline: none;
}

.ai-dialog-head {
  padding: 18px 22px 10px;
  border-bottom: 1px solid var(--rm-border-soft, #eef2f7);
}

.ai-dialog-title {
  margin: 0;
  font-size: 17px;
  font-weight: 750;
  color: var(--rm-text-strong, #111827);
}

.ai-dialog-subtitle {
  margin: 5px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--rm-text-secondary, #4b5563);
}

.ai-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 22px 6px;
}

.ai-status-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--rm-surface-subtle, #f8fafc);
  font-size: 12.5px;
}

.ai-status-label {
  color: var(--rm-text-secondary, #4b5563);
}

.ai-status-value {
  font-weight: 650;
  color: var(--rm-text-strong, #111827);
}

.ai-guidance {
  padding: 9px 11px;
  border-radius: 8px;
  background: var(--rm-primary-soft, #eff6ff);
  color: var(--rm-text, #1f2937);
  font-size: 12px;
  line-height: 1.6;
}

.ai-guidance-warning {
  background: #fff7ed;
  border: 1px solid #fdba74;
  color: #9a3412;
}

.ai-guidance p {
  margin: 0;
}

.ai-guidance p + p {
  margin-top: 4px;
}

.ai-notice-list {
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.ai-notice-row {
  display: grid;
  grid-template-columns: 88px minmax(0, 1fr);
  gap: 8px;
  font-size: 12px;
  line-height: 1.55;
}

.ai-notice-row dt {
  margin: 0;
  color: var(--rm-text-secondary, #4b5563);
  font-weight: 600;
}

.ai-notice-row dd {
  margin: 0;
  color: var(--rm-text, #1f2937);
  overflow-wrap: anywhere;
}

.ai-consent {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 10px;
  border: 1px solid var(--rm-border, #e5e7eb);
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--rm-text-strong, #111827);
  cursor: pointer;
}

.ai-consent-disabled {
  color: var(--rm-text-muted, #6b7280);
  cursor: not-allowed;
}

.ai-consent input {
  margin-top: 2px;
  flex-shrink: 0;
}

.ai-dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 22px 18px;
}

.ai-btn {
  min-width: 86px;
  height: 34px;
  padding: 0 14px;
  border: 1px solid var(--rm-border, #d1d5db);
  border-radius: 8px;
  background: var(--rm-surface, #ffffff);
  color: var(--rm-text, #1f2937);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.ai-btn:hover:not(:disabled) {
  border-color: var(--rm-primary-border, #93c5fd);
  color: var(--rm-primary-strong, #1d4ed8);
}

.ai-btn-primary {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.ai-btn-primary:hover:not(:disabled) {
  border-color: #1d4ed8;
  background: #1d4ed8;
  color: #ffffff;
}

.ai-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

@media (max-width: 560px) {
  .ai-notice-row {
    grid-template-columns: 1fr;
    gap: 2px;
  }

  .ai-dialog-actions {
    flex-direction: column-reverse;
  }

  .ai-btn {
    width: 100%;
  }
}
</style>
