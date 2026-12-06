<script setup lang="ts">
/**
 * 材料状态徽标（B6）
 *
 * 图片固定“已保存（图片不解析）”；已删除优先“已删除”；
 * 其余沿用 MATERIAL_PARSE_STATUS_TEXT。不在此组件内提供重提取入口。
 */
import StatusBadge from "../StatusBadge.vue"
import { materialStatusText, materialStatusTone } from "../../utils/materials"
import type { Material } from "../../types/api"

const props = defineProps<{ material: Material }>()
</script>

<template>
  <StatusBadge :text="materialStatusText(props.material)" :tone="materialStatusTone(props.material)" />
</template>
