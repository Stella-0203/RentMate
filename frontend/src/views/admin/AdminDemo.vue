<script setup lang="ts">
import { ref } from "vue"

const dialogVisible = ref(false)
const step = ref<"confirm" | "not_enabled">("confirm")

function open(): void {
  step.value = "confirm"
  dialogVisible.value = true
}

function close(): void {
  dialogVisible.value = false
  step.value = "confirm"
}

function confirm(): void {
  // Deliberately local only: no reset API, no request, no data change.
  step.value = "not_enabled"
}

function onClosed(): void {
  step.value = "confirm"
}
</script>

<template>
  <section>
    <div class="page-head">
      <div>
        <h1>演示数据</h1>
        <p class="page-note">保留页面与二次确认交互；本版本不执行真实重置。</p>
      </div>
      <el-tag type="info">未启用真实重置</el-tag>
    </div>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="当前版本仅保留交互演示"
      class="notice"
    >
      本页不会调用重置接口，也不会删除、恢复或修改任何业务数据。
    </el-alert>

    <el-card shadow="never" class="scope-card">
      <h2>重置范围说明</h2>
      <p>演示计划及其关联的房源、材料、档案和业务记录（概念说明，不执行）。</p>
      <p>不影响真实用户的计划、材料、档案和业务记录。</p>
      <p class="muted">
        本版本未接入演示数据种子、重置、文件清理或级联删除能力；当前展示的是真实空数据或已有数据。
      </p>
      <el-button type="primary" @click="open">重置演示数据</el-button>
    </el-card>

    <el-dialog
      v-model="dialogVisible"
      :title="step === 'confirm' ? '确认重置演示数据？' : '未执行重置'"
      width="520px"
      @closed="onClosed"
    >
      <template v-if="step === 'confirm'">
        <p>影响范围：演示计划及其关联数据。</p>
        <p>不影响：真实用户的计划、材料、档案和业务记录。</p>
        <p class="warning">本版本不执行真实重置；确认后不会删除或修改任何数据。</p>
      </template>
      <template v-else>
        <p>本版本未启用真实重置；没有删除或修改任何数据。</p>
        <p class="muted">演示数据维护不在本阶段范围内。</p>
      </template>

      <template #footer>
        <template v-if="step === 'confirm'">
          <el-button @click="close">取消</el-button>
          <el-button type="primary" @click="confirm">确认（仅演示）</el-button>
        </template>
        <template v-else>
          <el-button type="primary" @click="close">关闭</el-button>
        </template>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.page-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 20px;
}

.page-head h1 {
  margin: 0 0 6px;
}

.page-note {
  margin: 0;
  color: #64748b;
  font-size: 13px;
}

.notice {
  margin-bottom: 18px;
}

.scope-card h2 {
  margin-top: 0;
  font-size: 18px;
}

.scope-card p {
  line-height: 1.7;
}

.muted {
  color: #64748b;
  font-size: 13px;
}

.warning {
  color: #b45309;
  font-weight: 600;
}
</style>
