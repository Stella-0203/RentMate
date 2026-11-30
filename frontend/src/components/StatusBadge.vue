<script setup lang="ts">
/**
 * 信息状态徽标（Day 1 基础组件）
 *
 * 纯展示：枚举中文文案由调用方从 types/enums.ts 取，本组件只负责视觉语义色。
 * 默认 neutral 与 D2/D3 既有 gray badge 一致（11px 描边、18px 行高）。
 */
withDefaults(
  defineProps<{
    text: string
    tone?: "neutral" | "brand" | "success" | "warning" | "danger"
  }>(),
  { tone: "neutral" },
)
</script>

<template>
  <span class="status-badge" :class="`tone-${tone}`">{{ text }}</span>
</template>

<style scoped>
.status-badge {
  flex-shrink: 0;
  display: inline-block;
  font-size: 11px;
  color: #6b7280;
  border: 1px solid #9ca3af;
  border-radius: 3px;
  padding: 0 5px;
  line-height: 18px;
  white-space: nowrap;
}

.tone-brand {
  color: #2e6cc5;
  border-color: #9cc3fb;
  background: #eaf2ff;
}

.tone-success {
  color: #15803d;
  border-color: #86efac;
  background: #f0fdf4;
}

.tone-warning {
  color: #b45309;
  border-color: #fcd34d;
  background: #fffbeb;
}

.tone-danger {
  color: #b91c1c;
  border-color: #fca5a5;
  background: #fef2f2;
}
</style>
