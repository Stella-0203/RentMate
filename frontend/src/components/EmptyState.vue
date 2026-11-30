<script setup lang="ts">
/**
 * 空状态（Day 1 基础组件）
 *
 * 用于列表为空、分组为空、页签功能尚未接入等场景；
 * 可选的默认插槽放置恢复操作（如"新增需求"），不为空态伪造禁用按钮。
 */
withDefaults(
  defineProps<{
    title: string
    description?: string
    /** 紧凑模式：用于卡片内的小分组，减少上下留白并左对齐 */
    compact?: boolean
  }>(),
  { description: "", compact: false },
)
</script>

<template>
  <div class="empty-state" :class="{ 'empty-compact': compact }">
    <p class="empty-title">{{ title }}</p>
    <p v-if="description !== ''" class="empty-desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty-actions">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.empty-state {
  text-align: center;
  padding: 32px 16px;
}

.empty-compact {
  text-align: left;
  padding: 12px 0;
}

.empty-title {
  margin: 0 0 6px;
  font-size: 14px;
  font-weight: 600;
  color: #374151;
}

.empty-desc {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
  line-height: 1.6;
}

.empty-actions {
  margin-top: 12px;
}
</style>
