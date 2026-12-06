<script setup lang="ts">
/**
 * 404 兜底页（Day 1 路由基础）
 *
 * 独立于 AppShell：未登录用户访问错误地址时也能看到可理解的页面，
 * 不触发账号区/退出等需要登录态的交互。去向仍交由路由守卫处理。
 */
import { useRouter } from "vue-router"

const router = useRouter()

function goPlans(): void {
  void router.push("/plans")
}

function goHome(): void {
  void router.push("/")
}
</script>

<template>
  <main class="standalone-page">
    <div class="rm-panel not-found-panel">
      <p class="not-found-code">404</p>
      <h1 class="not-found-title">页面不存在</h1>
      <p class="not-found-hint">你访问的地址不存在或已失效，请检查链接后重试。</p>
      <div class="not-found-actions">
        <el-button type="primary" class="rm-brand-btn" @click="goPlans">返回我的计划</el-button>
        <el-button @click="goHome">回到首页</el-button>
      </div>
    </div>
  </main>
</template>

<style scoped>
.standalone-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  box-sizing: border-box;
  background: var(--rm-bg);
}

.not-found-panel {
  width: 100%;
  max-width: 480px;
  text-align: center;
}

.not-found-code {
  margin: 0 0 4px;
  font-size: 40px;
  font-weight: 700;
  color: var(--rm-primary);
  line-height: 1;
}

.not-found-title {
  margin: 0 0 8px;
  font-size: 20px;
  font-weight: 700;
  color: var(--rm-text-strong);
}

.not-found-hint {
  margin: 0 0 20px;
  font-size: 13px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.not-found-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
