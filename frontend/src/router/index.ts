import { createRouter, createWebHistory } from "vue-router"
import RouteShell from "../views/RouteShell.vue"

declare module "vue-router" {
  interface RouteMeta {
    title?: string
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
      component: RouteShell,
      meta: { title: "后台概览" },
    },
  ],
})

router.afterEach((to) => {
  const title = typeof to.meta.title === "string" ? to.meta.title : "RentMate"
  document.title = `${title} · RentMate`
})
