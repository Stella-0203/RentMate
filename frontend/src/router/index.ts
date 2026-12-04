import { createRouter, createWebHistory } from "vue-router"
import { getCurrentUser } from "../api/auth"
import AdminLayout from "../layouts/AdminLayout.vue"
import RouteShell from "../views/RouteShell.vue"
import AdminDemo from "../views/admin/AdminDemo.vue"
import AdminJobs from "../views/admin/AdminJobs.vue"
import AdminOverview from "../views/admin/AdminOverview.vue"

declare module "vue-router" {
  interface RouteMeta {
    title?: string
    requiresAdmin?: boolean
  }
}

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/",
      component: RouteShell,
      meta: { title: "工程骨架" },
    },
    {
      path: "/auth",
      component: RouteShell,
      meta: { title: "登录与注册" },
    },
    {
      path: "/plans",
      component: RouteShell,
      meta: { title: "我的计划" },
    },
    {
      path: "/plans/:planId",
      component: RouteShell,
      meta: { title: "计划工作台" },
    },
    {
      path: "/plans/:planId/properties/:pid",
      component: RouteShell,
      meta: { title: "房源工作台" },
    },
    {
      path: "/plans/:planId/comparisons/:cid",
      component: RouteShell,
      meta: { title: "比较方案与结果" },
    },
    {
      path: "/admin",
      component: AdminLayout,
      meta: { title: "管理后台", requiresAdmin: true },
      children: [
        {
          path: "",
          redirect: "/admin/overview",
        },
        {
          path: "overview",
          component: AdminOverview,
          meta: { title: "后台概览", requiresAdmin: true },
        },
        {
          path: "demo",
          component: AdminDemo,
          meta: { title: "演示数据", requiresAdmin: true },
        },
        {
          path: "jobs",
          component: AdminJobs,
          meta: { title: "Agent 任务", requiresAdmin: true },
        },
      ],
    },
  ],
})

router.beforeEach(async (to) => {
  if (!to.meta.requiresAdmin) {
    return true
  }
  try {
    const user = await getCurrentUser()
    if (user.role !== "admin") {
      return { path: "/plans" }
    }
    return true
  } catch {
    return { path: "/auth", query: { redirect: to.fullPath } }
  }
})

router.afterEach((to) => {
  const title = typeof to.meta.title === "string" ? to.meta.title : "RentMate"
  document.title = `${title} · RentMate`
})
