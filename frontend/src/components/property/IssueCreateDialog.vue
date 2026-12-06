<script setup lang="ts">
/**
 * F26 手动创建问题（弹窗）
 *
 * 契约：POST /properties/{pid}/issues（required: title ≤200；description 可空）
 *   - 创建后状态固定为 tracking（由后端/Mock 决定，前端不传 status）；
 *   - 不传依据：手动创建的问题可以没有依据（F27 依赖表：依据可以缺）；
 *   - 不发送处理人、时间、日志等字段，避免伪造处理记录。
 *
 * 本组件只负责表单与提交；成功后由父组件刷新列表并展开详情。
 */
import { computed, nextTick, reactive, ref, watch } from "vue"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isValidationError } from "../../utils/errors"
import { applyServerFieldErrors, clearFieldErrors } from "../../utils/form-errors"
import { confirmAction } from "../../utils/confirm"
import type { Issue } from "../../types/api"

const props = defineProps<{
  modelValue: boolean
  pid: string
}>()

const emit = defineEmits<{
  (event: "update:modelValue", value: boolean): void
  (event: "created", issue: Issue): void
}>()

const FIELD_LABELS: Record<string, string> = {
  title: "问题标题",
  description: "描述",
}

const formRef = ref<FormInstance>()
const form = reactive({
  title: "",
  description: "",
})
const serverErrors = reactive<Record<string, string>>({})
const submitError = ref<string | null>(null)
const submitting = ref(false)
const baseline = ref("")

const rules: FormRules = {
  title: [
    { required: true, message: "请填写问题标题", trigger: "blur" },
    { max: 200, message: "问题标题不能超过 200 个字符", trigger: "blur" },
  ],
}

const isDirty = computed(() => JSON.stringify(form) !== baseline.value)

function resetForm(): void {
  form.title = ""
  form.description = ""
  submitError.value = null
  submitting.value = false
  clearFieldErrors(serverErrors)
  baseline.value = JSON.stringify(form)
  void nextTick(() => {
    formRef.value?.clearValidate()
  })
}

function closeDialog(): void {
  emit("update:modelValue", false)
}

function requestClose(): void {
  if (submitting.value) {
    return
  }
  if (!isDirty.value) {
    closeDialog()
    return
  }
  void confirmAction({
    title: "放弃填写",
    message: "放弃本次创建？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      closeDialog()
    }
  })
}

function onBeforeClose(done: () => void): void {
  if (submitting.value) {
    return
  }
  if (!isDirty.value) {
    done()
    return
  }
  void confirmAction({
    title: "放弃填写",
    message: "放弃本次创建？未保存的内容将丢失。",
    confirmText: "放弃",
    cancelText: "继续填写",
  }).then((discard) => {
    if (discard) {
      done()
    }
  })
}

async function submit(): Promise<void> {
  const formInstance = formRef.value
  if (formInstance === undefined || submitting.value) {
    return
  }
  clearFieldErrors(serverErrors)
  submitError.value = null
  try {
    await formInstance.validate()
  } catch {
    return
  }
  // required 规则对纯空白字符串不生效，按契约补一次非空校验
  const title = form.title.trim()
  if (title === "") {
    serverErrors.title = "请填写问题标题"
    return
  }
  if (title.length > 200) {
    serverErrors.title = "问题标题不能超过 200 个字符"
    return
  }
  submitting.value = true
  try {
    const response = await apiRequest<Issue>({
      method: "POST",
      path: `/properties/${props.pid}/issues`,
      body: {
        title,
        description: form.description.trim() === "" ? null : form.description.trim(),
      },
    })
    if (response.body === null) {
      submitError.value = "创建响应为空，请重试"
      return
    }
    emit("created", response.body)
    closeDialog()
  } catch (error) {
    if (isValidationError(error)) {
      applyServerFieldErrors(error.payload.details, serverErrors, FIELD_LABELS)
      submitError.value = error.payload.message
    } else {
      submitError.value = describeApiError(error)
    }
  } finally {
    submitting.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      resetForm()
    }
  },
)
</script>

<template>
  <el-dialog
    :model-value="props.modelValue"
    title="新建问题"
    :width="'min(92vw, 520px)'"
    :top="'6vh'"
    :before-close="onBeforeClose"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-alert v-if="submitError !== null" type="error" :title="submitError" show-icon class="form-alert" />
    <p class="form-hint">
      新建问题用于记录这套房尚未处理完的事项；创建后状态为「跟踪中」，可在详情中改状态或追加日志。
    </p>

    <el-form ref="formRef" :model="form" :rules="rules" label-position="top">
      <el-form-item label="问题标题" prop="title" :error="serverErrors.title">
        <el-input
          v-model="form.title"
          maxlength="200"
          show-word-limit
          placeholder="例如 厨房下水有异味，需要确认是否维修过"
        />
      </el-form-item>

      <el-form-item label="描述（可选）" prop="description" :error="serverErrors.description">
        <el-input
          v-model="form.description"
          type="textarea"
          :rows="4"
          placeholder="补充问题背景、需要确认的事项等"
        />
        <p class="field-note">描述仅用于说明问题，不会确认或修改任何信息项。</p>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button :disabled="submitting" @click="requestClose">取消</el-button>
      <el-button type="primary" class="rm-brand-btn" :loading="submitting" @click="submit">
        创建问题
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.form-alert {
  margin-bottom: 12px;
}

.form-hint {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.field-note {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.5;
}
</style>
