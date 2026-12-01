<script setup lang="ts">
/**
 * 区域级错误 + 重试（Day 1 基础组件）
 *
 * 与 D3 工作台三区错误态同一视觉模式：el-alert + 说明 + 重试按钮。
 * 页面仍各自持有 loading / error 状态与竞态序号，本组件不发起请求。
 */
withDefaults(
  defineProps<{
    message: string
    hint?: string
    loading?: boolean
    retryText?: string
  }>(),
  { hint: "", loading: false, retryText: "重试" },
)

const emit = defineEmits<{ retry: [] }>()
</script>

<template>
  <el-alert type="error" :title="message" :closable="false" show-icon>
    <div class="state-actions">
      <span>{{ hint }}</span>
      <el-button size="small" :loading="loading" @click="emit('retry')">{{ retryText }}</el-button>
    </div>
  </el-alert>
</template>

<style scoped>
.state-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
