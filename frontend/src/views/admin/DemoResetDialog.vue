<script setup lang="ts">
/**
 * F09 演示数据重置确认与执行（A03/A04）
 *
 * 契约：POST /admin/demo/reset {scope: "demo_only"} → {reset, plans}。
 * 仅管理员可用（路由守卫 + 服务端 404 防枚举）。
 * 本组件只调用正式接口，不用前端本地状态冒充重置成功；结果只展示接口返回。
 */
import { ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import {
  describeApiError,
  isNotFoundError,
  isValidationError,
} from "../../utils/errors"

const props = defineProps<{ open: boolean }>()

const emit = defineEmits<{
  (event: "close"): void
  (event: "reset", plans: number): void
}>()

const acknowledged = ref(false)
const submitting = ref(false)
const submitError = ref<string | null>(null)
const result = ref<{ reset: boolean; plans: number } | null>(null)

function resetState(): void {
  acknowledged.value = false
  submitting.value = false
  submitError.value = null
  result.value = null
}

async function submit(): Promise<void> {
  if (!acknowledged.value || submitting.value || result.value !== null) {
    return
  }
  submitting.value = true
  submitError.value = null
  try {
    const response = await apiRequest<{ reset: boolean; plans: number }>({
      method: "POST",
      path: "/admin/demo/reset",
      body: { scope: "demo_only" },
    })
    if (response.body === null) {
      submitError.value = "重置响应为空，请刷新后台数据确认结果。"
      return
    }
    result.value = response.body
    if (response.body.reset) {
      ElMessage.success(`演示数据已重置（${response.body.plans} 个演示计划）`)
      emit("reset", response.body.plans)
    } else {
      submitError.value = "服务端未返回重置成功标记，请刷新后台数据确认。"
    }
  } catch (error) {
    if (isNotFoundError(error)) {
      submitError.value = "无权限执行演示数据重置，或会话已失效。"
    } else if (isValidationError(error)) {
      submitError.value = describeApiError(error)
    } else {
      submitError.value = describeApiError(error)
    }
  } finally {
    submitting.value = false
  }
}

function onVisibleChange(visible: boolean): void {
  if (!visible) {
    emit("close")
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      resetState()
    }
  },
  { immediate: true },
)
</script>

<template>
  <el-dialog
    :model-value="props.open"
    title="确认重置演示数据"
    :width="'min(92vw, 560px)'"
    :top="'6vh'"
    @update:model-value="onVisibleChange"
  >
    <div class="demo-reset">
      <el-alert
        type="warning"
        title="该操作会恢复演示计划的数据"
        show-icon
        :closable="false"
      >
        <ul class="impact-list">
          <li>只重置带 is_demo 标记的演示计划及其演示数据。</li>
          <li>真实计划、房源、材料、档案与问题不受影响。</li>
          <li>重置不是删除账户或清空浏览器状态；结果以服务端返回为准。</li>
        </ul>
      </el-alert>

      <template v-if="result === null">
        <el-checkbox v-model="acknowledged" class="ack-checkbox">
          我已知晓：本次操作只重置演示数据，不影响非演示数据
        </el-checkbox>
        <p v-if="submitError !== null" class="field-error">{{ submitError }}</p>
      </template>

      <div v-else class="reset-result">
        <p class="result-title">重置完成</p>
        <p class="result-line">重置标记：{{ result.reset ? "成功" : "未成功" }}</p>
        <p class="result-line">涉及演示计划：{{ result.plans }} 个</p>
        <p class="result-note">后台概览与任务计数已刷新；演示数据以服务端当前返回为准。</p>
      </div>
    </div>

    <template #footer>
      <template v-if="result === null">
        <el-button :disabled="submitting" @click="emit('close')">取消</el-button>
        <el-button
          type="danger"
          :loading="submitting"
          :disabled="!acknowledged"
          @click="submit"
        >
          确认重置
        </el-button>
      </template>
      <el-button v-else type="primary" class="rm-brand-btn" @click="emit('close')">
        完成
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.demo-reset {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.impact-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.7;
}

.ack-checkbox {
  height: auto;
  white-space: normal;
  font-size: 12px;
  line-height: 1.6;
}

.field-error {
  margin: 0;
  font-size: 12px;
  color: var(--rm-danger);
}

.reset-result {
  padding: 10px 12px;
  border: 1px solid #b7ebc6;
  border-radius: var(--rm-radius);
  background: var(--rm-success-soft);
}

.result-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #1f7a3d;
}

.result-line {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text);
}

.result-note {
  margin: 6px 0 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}
</style>
