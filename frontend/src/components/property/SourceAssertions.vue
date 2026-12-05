<script setup lang="ts">
/**
 * 候选/信息项来源摘录列表（F13 查看原始依据）
 *
 * 只展示 AssertionDTO 已有字段：来源类型、摘录、定位、来源状态、是否基线来源。
 * 不推断来源真实性，不把摘录内容改写成业务结论。
 */
import StatusBadge from "../StatusBadge.vue"
import { ASSERTION_ROLE_TEXT, ASSERTION_SOURCE_TYPE_TEXT } from "../../types/enums"
import type { Assertion } from "../../types/api"

const props = withDefaults(
  defineProps<{
    assertions?: Assertion[]
    emptyText?: string
    /** F14 差异断言需要显示 baseline/challenger/additional 角色 */
    showRole?: boolean
  }>(),
  {
    assertions: () => [],
    emptyText: "暂无来源摘录",
    showRole: false,
  },
)

function locatorText(assertion: Assertion): string {
  const locator = assertion.locator
  if (locator === null || locator === undefined) {
    return ""
  }
  const parts: string[] = []
  if (locator.page !== null && locator.page !== undefined) {
    parts.push(`第 ${locator.page} 页`)
  }
  if (locator.char_start !== null && locator.char_start !== undefined) {
    const end = locator.char_end ?? "?"
    parts.push(`字符 ${locator.char_start}–${end}`)
  } else if (locator.char_end !== null && locator.char_end !== undefined) {
    parts.push(`字符 ?–${locator.char_end}`)
  }
  return parts.join(" · ")
}

function excerptText(assertion: Assertion): string {
  const excerpt = assertion.excerpt
  if (excerpt === null || excerpt === undefined || excerpt.trim() === "") {
    return "来源摘录已清空"
  }
  return excerpt
}
</script>

<template>
  <div class="source-list">
    <p v-if="props.assertions.length === 0" class="source-empty">{{ props.emptyText }}</p>
    <div v-for="assertion in props.assertions" :key="assertion.id" class="source-row">
      <div class="source-badges">
        <StatusBadge
          v-if="props.showRole && assertion.role !== undefined"
          :text="ASSERTION_ROLE_TEXT[assertion.role]"
          tone="brand"
        />
        <StatusBadge :text="ASSERTION_SOURCE_TYPE_TEXT[assertion.source_type]" />
        <StatusBadge v-if="assertion.is_baseline" text="当前基线来源" tone="brand" />
        <StatusBadge v-if="assertion.source_status === 'deleted'" text="来源已删除" tone="danger" />
      </div>
      <p class="source-excerpt">{{ excerptText(assertion) }}</p>
      <p v-if="locatorText(assertion) !== ''" class="source-locator">定位：{{ locatorText(assertion) }}</p>
    </div>
  </div>
</template>

<style scoped>
.source-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}

.source-empty {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.source-row {
  border-left: 2px solid var(--rm-primary-border);
  padding: 6px 0 6px 10px;
}

.source-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.source-excerpt {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--rm-text);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.source-locator {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}
</style>
