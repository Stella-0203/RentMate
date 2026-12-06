<script setup lang="ts">
/**
 * 隐私说明弹窗（D2-B3-B，自 AuthPage 抽取）
 *
 * 职责边界：
 *   - 纯展示共享组件：文案固定，不含任何业务逻辑，不直接操作父组件状态；
 *   - 开关状态由父组件持有，经标准 v-model（modelValue / update:modelValue）通信；
 *   - 四种关闭途径（底部"我知道了"、右上角 ×、遮罩点击、ESC）全部沿用 el-dialog
 *     原生行为并统一经 update:modelValue 回传，父组件无需逐个处理；
 *   - Mock 演示限制只在 Mock 模式展示；真实 API 构建不把演示环境说明当成生产事实。
 */
import { computed } from "vue"
import { useMock } from "../config"

const props = defineProps<{ modelValue: boolean }>()

const emit = defineEmits<{ (event: "update:modelValue", value: boolean): void }>()

/** 可写 computed：让 el-dialog 的 v-model 直接桥接到父组件的 v-model */
const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit("update:modelValue", value),
})
</script>

<template>
  <el-dialog v-model="visible" title="隐私说明" :width="'min(92vw, 480px)'">
    <div class="privacy-body">
      <p><strong>用途</strong>：你上传的租房材料（如合同、聊天记录、房源照片）仅用于提取并核对房源信息，帮助你整理和比较租房计划。</p>
      <p><strong>材料管理</strong>：材料归属于你自己创建的计划与房源，仅在你的账号范围内使用。</p>
      <p><strong>控制权</strong>：由材料提取的每一条房源信息都是候选建议，只有你确认后才会作为依据；你可以随时查看、修改或排除这些信息。</p>
      <p v-if="useMock"><strong>演示环境限制</strong>：当前为开发演示环境（Mock）：数据仅保存在浏览器内存与会话中，刷新后恢复初始演示数据；页面展示的演示账号不涉及真实认证。本页面不承诺任何尚未实现的安全或隐私保护能力。</p>
    </div>
    <template #footer>
      <el-button @click="visible = false">我知道了</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.privacy-body p {
  line-height: 1.7;
  margin: 0 0 10px;
  font-size: 13px;
}

.privacy-body p:last-child {
  margin-bottom: 0;
}
</style>
