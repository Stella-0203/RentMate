import { createRouter, createWebHistory } from "vue-router"
import RouteShell from "../views/RouteShell.vue"
import { useAuthStore } from "../stores/auth"

declare module "vue-router" {
  interface RouteMeta {
    title?: string
    /** 需要登录才能访问（守卫在会话初始化完成后判定） */
    requiresAuth?: boolean
    /** 已登录用户不可访问（如 /auth；守卫重定向到 /plans） */
    guestOnly?: boolean
  }
}

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/",
      component: RouteShell,
      meta: { title: "工程骨架", requiresAuth: true },
    },
    {
      path: "/auth",
      component: RouteShell,
      meta: { title: "登录与注册", guestOnly: true },
    },
    {
      path: "/plans",
      component: RouteShell,
      meta: { title: "我的计划", requiresAuth: true },
    },
    {
      path: "/plans/:planId",
      component: RouteShell,
      meta: { title: "计划工作台", requiresAuth: true },
    },
    {
      path: "/plans/:planId/properties/:pid",
      component: RouteShell,
      meta: { title: "房源工作台", requiresAuth: true },
    },
    {
      path: "/plans/:planId/comparisons/:cid",
      component: RouteShell,
      meta: { title: "比较方案与结果", requiresAuth: true },
    },
    {
      path: "/admin",
      component: RouteShell,
      meta: { title: "后台概览", requiresAuth: true },
    },
  ],
})

/**
 * 登录守卫（D1-S2-3B-2-4B）
 *
 * 1. 首次导航先等待 ensureInitialized（记忆化：并发/后续调用共享同一次探测）；
 * 2. 初始化因网络等非 401 原因失败时：受保护页面阻止进入（保留 auth.initError 供
 *    页面展示，不当成未登录重定向）；非受保护页面放行；
 * 3. requiresAuth 且未登录 → /auth（携带 redirect 原目标，供登录页后续恢复）；
 * 4. guestOnly 且已登录 → /plans；
 * 5. useAuthStore 在回调内调用（Pinia 已在 app 创建时先于 Router 注册）。
 */
router.beforeEach(async (to) => {
  const auth = useAuthStore()
  try {
    await auth.ensureInitialized()
  } catch {
    if (to.meta.requiresAuth === true) {
      return false
    }
  }
  if (to.meta.requiresAuth === true && !auth.isAuthenticated) {
    return { path: "/auth", query: { redirect: to.fullPath } }
  }
  if (to.meta.guestOnly === true && auth.isAuthenticated) {
    return { path: "/plans" }
  }
  return true
})

router.afterEach((to) => {
  // 非浏览器环境（SSR/测试）跳过标题更新
  if (typeof document === "undefined") {
    return
  }
  const title = typeof to.meta.title === "string" ? to.meta.title : "RentMate"
  document.title = `${title} · RentMate`
})
