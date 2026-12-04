import { createRouter, createWebHistory } from "vue-router"
import AuthPage from "../views/auth/AuthPage.vue"
import PlansListPage from "../views/plans/PlansListPage.vue"
import PlanWorkbenchPage from "../views/plans/PlanWorkbenchPage.vue"
import PropertyWorkbenchPage from "../views/properties/PropertyWorkbenchPage.vue"
import ComparisonPage from "../views/comparisons/ComparisonPage.vue"
import AdminPage from "../views/admin/AdminPage.vue"
import NotFoundPage from "../views/NotFoundPage.vue"
import ServiceUnavailablePage from "../views/ServiceUnavailablePage.vue"
import { useAuthStore } from "../stores/auth"

declare module "vue-router" {
  interface RouteMeta {
    title?: string
    /** 需要登录才能访问（守卫在会话初始化完成后判定） */
    requiresAuth?: boolean
    /** 已登录用户不可访问（如 /auth；守卫重定向到 /plans） */
    guestOnly?: boolean
    /**
     * 需要管理员角色。`/admin` 已启用；Mock 未提供管理员账号，普通用户会被
     * 守卫重定向回 /plans，不绕过权限。
     */
    requiresAdmin?: boolean
  }
}

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      // 根路由重定向到计划列表（B3-C）；未登录由守卫继续转到 /auth，已登录直达 /plans
      path: "/",
      redirect: "/plans",
    },
    {
      path: "/auth",
      component: AuthPage,
      meta: { title: "登录与注册", guestOnly: true },
    },
    {
      path: "/plans",
      component: PlansListPage,
      meta: { title: "我的计划", requiresAuth: true },
    },
    {
      path: "/plans/:planId",
      component: PlanWorkbenchPage,
      meta: { title: "计划工作台", requiresAuth: true },
    },
    {
      path: "/plans/:planId/properties/:pid",
      component: PropertyWorkbenchPage,
      meta: { title: "房源工作台", requiresAuth: true },
    },
    {
      path: "/plans/:planId/comparisons/:cid",
      component: ComparisonPage,
      meta: { title: "比较方案与结果", requiresAuth: true },
    },
    {
      path: "/admin",
      component: AdminPage,
      meta: { title: "后台概览", requiresAuth: true, requiresAdmin: true },
    },
    {
      // 初始化失败（网络等非 401）：受保护页面不白屏，提供重试与恢复原地址
      path: "/unavailable",
      component: ServiceUnavailablePage,
      meta: { title: "暂时无法连接" },
    },
    {
      // 404 兜底：必须位于所有具体路由之后
      path: "/:pathMatch(.*)*",
      component: NotFoundPage,
      meta: { title: "页面不存在" },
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
      // 不再 return false 导致白屏：转错误页，保留原地址供重试后恢复
      return { path: "/unavailable", query: { redirect: to.fullPath } }
    }
  }
  if (to.meta.requiresAuth === true && !auth.isAuthenticated) {
    return { path: "/auth", query: { redirect: to.fullPath } }
  }
  if (to.meta.guestOnly === true && auth.isAuthenticated) {
    return { path: "/plans" }
  }
  // 预留：后台角色守卫。requiresAdmin 在 A01 接入时启用，当前无路由设置该标记。
  if (to.meta.requiresAdmin === true && auth.user?.role !== "admin") {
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
