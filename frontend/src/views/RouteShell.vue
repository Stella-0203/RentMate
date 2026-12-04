<script setup lang="ts">
import { computed } from "vue"
import { useRoute } from "vue-router"
import { apiBase } from "../config"

const route = useRoute()
const title = computed(() =>
  typeof route.meta.title === "string" ? route.meta.title : "RentMate",
)

const links = [
  { to: "/", label: "工程骨架 /" },
  { to: "/auth", label: "登录与注册 /auth" },
  { to: "/plans", label: "我的计划 /plans" },
  { to: "/plans/example-plan", label: "计划工作台 /plans/:planId" },
  { to: "/plans/example-plan/properties/example-property", label: "房源工作台 /plans/:planId/properties/:pid" },
  { to: "/plans/example-plan/comparisons/example-comparison", label: "比较 /plans/:planId/comparisons/:cid" },
  { to: "/admin", label: "后台概览 /admin" },
]
</script>

<template>
  <main class="shell">
    <el-card>
      <el-alert
        title="Sprint 0 工程骨架"
        type="info"
        :closable="false"
        show-icon
      />
      <h1>{{ title }}</h1>
      <p>这六条地址按已确认的前端方案建立。除 <code>/admin</code> 已实现 M12 只读后台外，其他页面仍为骨架。</p>
      <p>带 example 的路径只用来打开路由，不是业务数据。</p>
      <p>当前地址：{{ route.fullPath }}</p>
      <p>接口基址：{{ apiBase || "未配置。开发服务器会把 /api 和 /healthz 代理到本机后端。" }}</p>
      <ul>
        <li v-for="link in links" :key="link.to">
          <router-link :to="link.to">{{ link.label }}</router-link>
        </li>
      </ul>
    </el-card>
  </main>
</template>
