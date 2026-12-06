<script setup lang="ts">
/**
 * 页面级错误（Day 1 基础组件）
 *
 * 用于"计划/房源不存在""页面加载失败"等整页替换场景；
 * 恢复动作由默认插槽提供（返回列表 / 重试），组件不猜测去向。
 */
withDefaults(
  defineProps<{
    title: string
    hint?: string
  }>(),
  { hint: "" },
)
</script>

<template>
  <div class="page-error">
    <p class="page-error-title">{{ title }}</p>
    <p v-if="hint !== ''" class="page-error-hint">{{ hint }}</p>
    <div class="page-error-actions">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.page-error {
  max-width: 640px;
  margin: 24px auto;
  padding: 48px 32px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  background: var(--rm-surface);
  box-shadow: var(--rm-shadow-card);
  text-align: center;
}

.page-error-title {
  margin: 0 0 8px;
  color: var(--rm-text-strong);
  font-size: 18px;
  font-weight: 700;
}

.page-error-hint {
  margin: 0 0 18px;
  color: var(--rm-text-secondary);
  font-size: 13px;
  line-height: 1.6;
}

.page-error-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
