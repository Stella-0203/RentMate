<script setup lang="ts">
/**
 * 来源信息展示（Day 1 基础组件）
 *
 * 只展示契约字段 source_channel / source_url。来源链接只在 http(s) 协议下渲染为
 * 可点击链接（契约未限制格式，前端不得把任意字符串直接放进 href）；
 * 其他格式按纯文本展示，供用户识别但不提供跳转。
 */
import { computed } from "vue"

const props = withDefaults(
  defineProps<{
    channel?: string | null
    url?: string | null
  }>(),
  { channel: null, url: null },
)

const channelText = computed(() => props.channel?.trim() ?? "")

const rawUrl = computed(() => props.url?.trim() ?? "")

/** 仅允许 http/https，避免 javascript: 等可执行协议进入 href */
const safeUrl = computed(() => {
  if (!/^https?:\/\//i.test(rawUrl.value)) {
    return null
  }
  return rawUrl.value
})
</script>

<template>
  <dl class="source-info">
    <div class="source-row">
      <dt>来源渠道</dt>
      <dd>{{ channelText !== "" ? channelText : "未记录" }}</dd>
    </div>
    <div v-if="rawUrl !== ''" class="source-row">
      <dt>来源链接</dt>
      <dd>
        <a
          v-if="safeUrl !== null"
          class="source-link"
          :href="safeUrl"
          target="_blank"
          rel="noopener noreferrer"
          :title="rawUrl"
        >
          查看来源页面
        </a>
        <span v-else class="source-text" :title="rawUrl">{{ rawUrl }}</span>
      </dd>
    </div>
  </dl>
</template>

<style scoped>
.source-info {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.source-row {
  display: flex;
  gap: 8px;
  font-size: 13px;
  line-height: 1.6;
  min-width: 0;
}

.source-row dt {
  flex-shrink: 0;
  width: 56px;
  color: var(--rm-text-secondary);
}

.source-row dd {
  margin: 0;
  color: var(--rm-text);
  min-width: 0;
  overflow-wrap: anywhere;
}

.source-link {
  color: var(--rm-primary);
  text-decoration: none;
}

.source-link:hover {
  text-decoration: underline;
}

.source-text {
  color: var(--rm-text-secondary);
}
</style>
