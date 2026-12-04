<script setup lang="ts">
import { RouterLink, RouterView } from "vue-router"
</script>

<template>
  <div class="admin-shell">
    <header class="admin-header">
      <div class="admin-brand">RentMate 管理后台</div>
      <nav class="admin-nav" aria-label="后台导航">
        <RouterLink to="/admin/overview">概览</RouterLink>
        <RouterLink to="/admin/demo">演示数据</RouterLink>
        <RouterLink to="/admin/jobs">Agent 任务</RouterLink>
      </nav>
    </header>
    <main class="admin-main">
      <RouterView />
    </main>
  </div>
</template>

<style scoped>
.admin-shell {
  min-height: 100vh;
  background: #f5f7fa;
}

.admin-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 24px;
  padding: 16px 28px;
  background: #1f2d3d;
  color: #fff;
}

.admin-brand {
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.admin-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.admin-nav a {
  padding: 8px 14px;
  border-radius: 6px;
  color: #cbd5e1;
  text-decoration: none;
}

.admin-nav a:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.08);
}

.admin-nav a.router-link-active {
  color: #fff;
  background: #409eff;
}

.admin-main {
  max-width: 1280px;
  margin: 0 auto;
  padding: 24px 28px 48px;
}
</style>
