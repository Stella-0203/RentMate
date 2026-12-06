<script setup lang="ts">
/**
 * F14 信息差异处理抽屉
 *
 * 数据来源：GET /items/{iid}/differences；处理：POST /differences/{did}/resolve。
 * 只实现 keep/adopt/uncertain；split 的 conditions 语义未确认，不提供表单或提交。
 * 注意：DifferenceDTO 只暴露来源摘录，不暴露结构化候选值；界面将 challenger 摘录
 * 作为“差异候选陈述”展示，adopt 的结构化值由服务端/Mock 内部处理。
 */
import EmptyState from "../EmptyState.vue"
import StatusBadge from "../StatusBadge.vue"
import SourceAssertions from "./SourceAssertions.vue"
import { formatItemValue } from "../../utils/item-value"
import {
  DIFFERENCE_RESOLUTION_TYPE_TEXT,
  DIFFERENCE_STATUS_TEXT,
} from "../../types/enums"
import type { Difference, Item } from "../../types/api"

const props = withDefaults(
  defineProps<{
    item: Item | null
    differences: Difference[]
    loading?: boolean
    busy?: boolean
  }>(),
  {
    loading: false,
    busy: false,
  },
)

const emit = defineEmits<{
  (event: "close"): void
  (event: "resolve", payload: { differenceId: string; outcome: "keep" | "adopt" | "uncertain" }): void
}>()

function candidateText(difference: Difference): string {
  const challenger = difference.assertions.find((assertion) => assertion.role === "challenger")
  if (challenger === undefined) {
    return "未提供差异候选陈述"
  }
  const excerpt = challenger.excerpt
  if (excerpt === null || excerpt === undefined || excerpt.trim() === "") {
    return "差异候选陈述为空"
  }
  return excerpt
}

function resolutionText(difference: Difference): string {
  if (difference.status !== "resolved") {
    return "尚未处理"
  }
  const type = difference.resolution_type ?? null
  return type === null ? "已处理" : DIFFERENCE_RESOLUTION_TYPE_TEXT[type]
}

function resolve(difference: Difference, outcome: "keep" | "adopt" | "uncertain"): void {
  if (props.busy || difference.status !== "open") {
    return
  }
  emit("resolve", { differenceId: difference.id, outcome })
}
</script>

<template>
  <el-drawer
    :model-value="props.item !== null"
    :with-header="false"
    size="min(100vw, 560px)"
    class="difference-drawer-panel"
    @close="emit('close')"
  >
    <div v-if="props.item !== null" class="difference-drawer">
      <header class="drawer-head">
        <div class="drawer-heading">
          <h3 class="drawer-title">差异处理</h3>
          <p class="drawer-subtitle">{{ props.item.name }}</p>
        </div>
        <el-button size="small" text @click="emit('close')">关闭</el-button>
      </header>

      <section class="current-value" aria-label="当前确认值">
        <p class="block-label">当前确认值</p>
        <p class="current-text">{{ formatItemValue(props.item) }}</p>
        <p class="hint">版本 {{ props.item.version }}；处理差异前，当前已确认值保持不变。</p>
      </section>

      <p v-if="props.loading" class="drawer-loading">正在加载差异…</p>
      <EmptyState
        v-else-if="props.differences.length === 0"
        title="暂无差异记录"
        description="该信息项当前没有可展示的差异。"
        compact
      />

      <template v-else>
        <article
          v-for="difference in props.differences"
          :key="difference.id"
          class="difference-card"
          :class="{ 'difference-card-open': difference.status === 'open' }"
        >
          <header class="difference-head">
            <div class="difference-title-row">
              <h4 class="difference-title">来源差异</h4>
              <StatusBadge
                :text="DIFFERENCE_STATUS_TEXT[difference.status]"
                :tone="difference.status === 'open' ? 'warning' : 'success'"
              />
            </div>
            <p class="difference-time">开启于 {{ difference.opened_at }}</p>
          </header>

          <div class="candidate-block">
            <p class="block-label">差异候选陈述</p>
            <p class="candidate-text">{{ candidateText(difference) }}</p>
            <p class="hint">候选内容来自 challenger 来源摘录；本页不推断未暴露的结构化值。</p>
          </div>

          <div class="source-block">
            <p class="block-label">来源与陈述</p>
            <SourceAssertions :assertions="difference.assertions" show-role />
          </div>

          <div v-if="difference.status === 'resolved'" class="resolved-block">
            <p class="resolved-line">处理结果：{{ resolutionText(difference) }}</p>
            <p v-if="difference.resolved_at !== null && difference.resolved_at !== undefined" class="resolved-line">
              处理时间：{{ difference.resolved_at }}
            </p>
            <p v-if="difference.resolution_note !== null && difference.resolution_note !== undefined && difference.resolution_note !== ''" class="resolved-line">
              备注：{{ difference.resolution_note }}
            </p>
          </div>

          <template v-else>
            <p class="hint">请选择处理方式。维持原值/暂存疑不会修改当前确认值；采用新值会更新有效档案。</p>
            <div class="difference-actions">
              <el-button
                size="small"
                :disabled="props.busy"
                @click="resolve(difference, 'keep')"
              >
                维持原值
              </el-button>
              <el-button
                size="small"
                type="primary"
                class="rm-brand-btn"
                :disabled="props.busy"
                @click="resolve(difference, 'adopt')"
              >
                采用新值
              </el-button>
              <el-button
                size="small"
                type="warning"
                plain
                :disabled="props.busy"
                @click="resolve(difference, 'uncertain')"
              >
                暂存疑
              </el-button>
              <span class="split-note">拆分信息暂未开放。</span>
            </div>
          </template>
        </article>
      </template>
    </div>
  </el-drawer>
</template>

<style scoped>
.difference-drawer {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--rm-border);
}

.drawer-heading {
  min-width: 0;
}

.drawer-title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.drawer-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.current-value {
  padding: 10px;
  border-radius: var(--rm-radius);
  background: var(--rm-primary-soft);
  border: 1px solid var(--rm-primary-border);
}

.block-label {
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
}

.current-text {
  margin: 4px 0 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--rm-text-strong);
  overflow-wrap: anywhere;
}

.hint {
  margin: 6px 0 0;
  font-size: 11px;
  color: var(--rm-text-muted);
  line-height: 1.6;
}

.drawer-loading {
  margin: 0;
  font-size: 13px;
  color: var(--rm-text-secondary);
}

.difference-card {
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  padding: 12px;
  background: #ffffff;
}

.difference-card-open {
  border-color: #fcd34d;
  background: var(--rm-warning-soft);
}

.difference-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.difference-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.difference-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.difference-time {
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-muted);
}

.candidate-block,
.source-block {
  margin-top: 10px;
}

.candidate-text {
  margin: 4px 0 0;
  padding: 8px;
  border-left: 3px solid #fcd34d;
  background: var(--rm-warning-soft);
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-warning);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.resolved-block {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--rm-border);
}

.resolved-line {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.difference-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
}

.split-note {
  font-size: 11px;
  color: var(--rm-text-muted);
}

@media (max-width: 768px) {
  /* 移动端全屏抽屉；宽度用 !important 覆盖 size="560px" 的内联宽度 */
  :global(.difference-drawer-panel) {
    width: 100% !important;
  }

  .difference-actions :deep(.el-button) {
    min-height: 32px;
  }
}
</style>
