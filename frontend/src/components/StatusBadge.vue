<script setup lang="ts">
/**
 * 信息状态徽标（Day 1 基础组件）
 *
 * 纯展示：枚举中文文案由调用方从 types/enums.ts 取，本组件只负责视觉语义色。
 * 视觉：低饱和底色 + 同色圆点 + 深色文字，与全局状态色保持一致。
 */
withDefaults(
  defineProps<{
    text: string
    tone?: "neutral" | "brand" | "success" | "warning" | "danger" | "info" | "purple"
  }>(),
  { tone: "neutral" },
)
</script>

<template>
  <span class="status-badge" :class="`tone-${tone}`">
    <span class="status-dot" aria-hidden="true"></span>
    <span class="status-text">{{ text }}</span>
  </span>
</template>

<style scoped>
.status-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  flex-shrink: 0;
  height: 24px;
  padding: 0 9px;
  border: 0;
  border-radius: var(--rm-radius-sm);
  background: var(--rm-badge-neutral-bg);
  color: var(--rm-badge-neutral-text);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
}

.status-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.75;
  flex-shrink: 0;
}

.status-text {
  overflow: hidden;
  text-overflow: ellipsis;
}

.tone-brand {
  background: var(--rm-badge-brand-bg);
  color: var(--rm-badge-brand-text);
}

.tone-success {
  background: var(--rm-badge-success-bg);
  color: var(--rm-badge-success-text);
}

.tone-warning {
  background: var(--rm-badge-warning-bg);
  color: var(--rm-badge-warning-text);
}

.tone-danger {
  background: var(--rm-badge-danger-bg);
  color: var(--rm-badge-danger-text);
}

.tone-info {
  background: var(--rm-badge-info-bg);
  color: var(--rm-badge-info-text);
}

.tone-purple {
  background: var(--rm-badge-purple-bg);
  color: var(--rm-badge-purple-text);
}
</style>
