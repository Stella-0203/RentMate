<script setup lang="ts">
/**
 * 通用条目卡片（Day 1 基础组件）
 *
 * 纯布局外壳：标题 / 操作 / 元信息 / 正文四个插槽，不承载任何业务逻辑。
 * 视觉与 D3 工作台房源卡片一致（1px #e4e7ed 描边、4px 圆角、12px 内边距）。
 */
</script>

<template>
  <article class="entry-card">
    <header class="entry-head">
      <div class="entry-heading">
        <slot name="title" />
      </div>
      <div v-if="$slots.actions" class="entry-actions">
        <slot name="actions" />
      </div>
    </header>
    <div v-if="$slots.meta" class="entry-meta">
      <slot name="meta" />
    </div>
    <div v-if="$slots.default" class="entry-body">
      <slot />
    </div>
  </article>
</template>

<style scoped>
.entry-card {
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  padding: 14px;
  background: var(--rm-surface);
  box-shadow: var(--rm-shadow-card);
}

.entry-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.entry-heading {
  min-width: 0;
  flex: 1;
}

.entry-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.entry-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 9px;
  color: var(--rm-text-secondary);
  font-size: 12px;
}

.entry-body {
  margin-top: 8px;
}

@media (max-width: 768px) {
  .entry-actions :deep(.el-button) {
    min-height: 32px;
  }
}
</style>
