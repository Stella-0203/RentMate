<script setup lang="ts">
/**
 * P3.2-A 普通用户账号绑定入口。
 *
 * 绑定机制：
 *   - 已登录的普通用户向后端申请一次性短时绑定码（POST /ai/binding-codes）；
 *   - 用户在独立工具 ConfigureAI.bat 中输入绑定码，由配置工具调用 /ai/bind；
 *   - 网页不接触 API Key、密码或 Cookie，仅显示绑定码与当前绑定状态；
 *   - 管理员不可绑定/授权。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue"
import { apiRequest } from "../api/client"
import { aiRuntimeState, refreshAiStatus, stopAiPolling } from "../stores/ai"
import {
  aiStateGuidance,
  aiStateLabel,
  aiStatusSummary,
  formatBindingCode,
} from "../utils/aiStatus"
import type { AiBindingCode } from "../types/api"

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ (event: "close"): void }>()

const generating = ref(false)
const code = ref<string | null>(null)
const expiresAt = ref<string | null>(null)
const error = ref<string | null>(null)
const nowMs = ref(Date.now())
let statusTimer: ReturnType<typeof setInterval> | null = null
let clockTimer: ReturnType<typeof setInterval> | null = null

const status = computed(() => aiRuntimeState.status)
const bound = computed(() => status.value?.bound_to_current_user === true)
const ineligible = computed(() => status.value?.state === "ineligible")

const remainingText = computed(() => {
  if (expiresAt.value === null) {
    return ""
  }
  const target = Date.parse(expiresAt.value)
  if (!Number.isFinite(target)) {
    return "请在 5 分钟内完成绑定"
  }
  const seconds = Math.max(0, Math.ceil((target - nowMs.value) / 1000))
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  if (seconds <= 0) {
    return "绑定码已过期，请重新生成"
  }
  return `绑定码将在 ${minutes} 分 ${rest.toString().padStart(2, "0")} 秒后过期`
})

function stopTimers(): void {
  if (statusTimer !== null) {
    clearInterval(statusTimer)
    statusTimer = null
  }
  if (clockTimer !== null) {
    clearInterval(clockTimer)
    clockTimer = null
  }
}

async function generate(): Promise<void> {
  if (generating.value || bound.value || ineligible.value) {
    return
  }
  generating.value = true
  error.value = null
  try {
    const response = await apiRequest<AiBindingCode>({
      method: "POST",
      path: "/ai/binding-codes",
    })
    if (response.body === null) {
      error.value = "绑定码生成失败，请稍后重试。"
      return
    }
    code.value = response.body.code
    expiresAt.value = response.body.expires_at
    nowMs.value = Date.now()
  } catch {
    error.value = "绑定码生成失败，请确认当前为普通用户账号并稍后重试。"
  } finally {
    generating.value = false
  }
}

function close(): void {
  emit("close")
}

watch(
  () => props.open,
  (open) => {
    stopTimers()
    if (!open) {
      stopAiPolling()
      return
    }
    code.value = null
    expiresAt.value = null
    error.value = null
    nowMs.value = Date.now()
    void refreshAiStatus()
    statusTimer = setInterval(() => {
      void refreshAiStatus()
    }, 2000)
    clockTimer = setInterval(() => {
      nowMs.value = Date.now()
    }, 1000)
  },
  { immediate: true },
)

watch(bound, (value) => {
  if (value && props.open) {
    code.value = null
    expiresAt.value = null
  }
})

onBeforeUnmount(() => {
  stopTimers()
})
</script>

<template>
  <div v-if="open" class="ai-bind-mask" data-testid="ai-binding-dialog">
    <section class="ai-bind-dialog" role="dialog" aria-modal="true" aria-label="绑定智能识别账号">
      <header class="ai-bind-head">
        <div>
          <h3 class="ai-bind-title">绑定本机智能识别</h3>
          <p class="ai-bind-subtitle">把一个本机 ConfigureAI 配置绑定到你当前登录的 RentMate 普通用户账号。</p>
        </div>
        <button type="button" class="ai-bind-close" data-testid="ai-binding-close" @click="close">
          关闭
        </button>
      </header>

      <div class="ai-bind-body">
        <p class="ai-bind-status" data-testid="ai-binding-status">
          当前状态：<strong>{{ aiStatusSummary(status) }}</strong>
        </p>
        <p v-if="status !== null" class="ai-bind-status-meta">
          {{ aiStateLabel(status) }}
          <template v-if="status.bound_user !== null">
            · 已绑定 {{ status.bound_user.display_name || status.bound_user.email }}
          </template>
        </p>

        <el-alert
          v-if="ineligible"
          type="warning"
          title="管理员账号不能绑定或授权智能识别，请使用普通用户账号登录。"
          show-icon
          :closable="false"
        />

        <el-alert
          v-else-if="bound && status?.bound_user"
          type="success"
          :title="`当前账号已绑定此智能识别配置：${status.bound_user.display_name}（${status.bound_user.email}）`"
          show-icon
          :closable="false"
          data-testid="ai-binding-success"
        />

        <template v-else>
          <p v-if="aiStateGuidance(status) !== null" class="ai-bind-guidance">
            {{ aiStateGuidance(status) }}
          </p>

          <ol class="ai-bind-steps">
            <li>保持当前 RentMate 账号登录状态。</li>
            <li>在个人运行包根目录双击 <code>ConfigureAI.bat</code>。</li>
            <li>在“绑定 RentMate 账号”区域输入下方绑定码，点击“绑定账号”。</li>
            <li>绑定码 5 分钟内有效且只能使用一次；返回本页面后会自动更新状态。</li>
          </ol>

          <div v-if="code !== null" class="ai-bind-code-box">
            <p class="ai-bind-code-label">本次绑定码</p>
            <p class="ai-bind-code" data-testid="ai-binding-code">{{ formatBindingCode(code) }}</p>
            <p class="ai-bind-code-expire">{{ remainingText }}</p>
            <p class="ai-bind-code-note">请勿把绑定码发送给他人；它不是 API Key，也不是登录密码。</p>
          </div>
          <p v-else class="ai-bind-empty">尚未生成绑定码。</p>

          <el-alert
            v-if="error !== null"
            type="error"
            :title="error"
            show-icon
            :closable="false"
            data-testid="ai-binding-error"
          />

          <div class="ai-bind-actions">
            <button
              type="button"
              class="ai-bind-btn ai-bind-btn-primary"
              data-testid="ai-binding-generate"
              :disabled="generating || bound || ineligible"
              @click="generate"
            >
              {{ generating ? "正在生成…" : code === null ? "生成绑定码" : "重新生成绑定码" }}
            </button>
            <button type="button" class="ai-bind-btn" @click="close">取消</button>
          </div>
        </template>
      </div>
    </section>
  </div>
</template>

<style scoped>
.ai-bind-mask {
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

.ai-bind-dialog {
  width: min(100%, 560px);
  max-height: calc(100vh - 40px);
  overflow-y: auto;
  background: var(--rm-surface, #ffffff);
  color: var(--rm-text, #1f2937);
  border-radius: 14px;
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.24);
}

.ai-bind-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 22px 10px;
  border-bottom: 1px solid var(--rm-border-soft, #eef2f7);
}

.ai-bind-title {
  margin: 0;
  font-size: 17px;
  font-weight: 750;
  color: var(--rm-text-strong, #111827);
}

.ai-bind-subtitle {
  margin: 5px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--rm-text-secondary, #4b5563);
}

.ai-bind-close {
  border: none;
  background: transparent;
  color: var(--rm-text-secondary, #4b5563);
  cursor: pointer;
  font-size: 12px;
}

.ai-bind-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 22px 20px;
}

.ai-bind-status {
  margin: 0;
  font-size: 13px;
}

.ai-bind-status-meta {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary, #4b5563);
}

.ai-bind-guidance {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff7ed;
  border: 1px solid #fdba74;
  color: #9a3412;
  font-size: 12px;
  line-height: 1.55;
}

.ai-bind-steps {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--rm-text-secondary, #4b5563);
}

.ai-bind-steps code {
  padding: 1px 4px;
  border-radius: 4px;
  background: var(--rm-surface-subtle, #f3f4f6);
  color: var(--rm-text-strong, #111827);
  font-size: 11.5px;
}

.ai-bind-code-box {
  padding: 12px 14px;
  border: 1px dashed #93c5fd;
  border-radius: 10px;
  background: #eff6ff;
  text-align: center;
}

.ai-bind-code-label {
  margin: 0;
  font-size: 11.5px;
  color: #1d4ed8;
}

.ai-bind-code {
  margin: 4px 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 24px;
  font-weight: 750;
  letter-spacing: 0.08em;
  color: #1e3a8a;
}

.ai-bind-code-expire {
  margin: 0;
  font-size: 11.5px;
  color: #1e40af;
}

.ai-bind-code-note {
  margin: 5px 0 0;
  font-size: 11px;
  color: var(--rm-text-secondary, #4b5563);
}

.ai-bind-empty {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-muted, #6b7280);
}

.ai-bind-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}

.ai-bind-btn {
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

.ai-bind-btn-primary {
  border-color: #2563eb;
  background: #2563eb;
  color: #ffffff;
}

.ai-bind-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

@media (max-width: 480px) {
  .ai-bind-actions {
    flex-direction: column-reverse;
  }

  .ai-bind-btn {
    width: 100%;
  }
}
</style>
