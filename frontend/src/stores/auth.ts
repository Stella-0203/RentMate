/**
 * 认证状态 Store（D1-S2-3B-2-4B）
 *
 * 职责：统一登录态（user）与会话初始化状态，转调 API Client 完成四个认证动作。
 *
 * 设计要点：
 *   - isAuthenticated 为派生值，不维护重复状态；
 *   - ensureInitialized 记忆化：并发/后续调用共享同一次 GET /auth/me 探测；
 *     401 AUTH_REQUIRED ＝ 确定未登录（不算异常）；网络/其他错误不当成未登录，
 *     保留 initError 供守卫识别，且允许下次导航重试（不把 initialized 置为完成）；
 *   - 不保存密码；不直接操作 sessionStorage（会话持久化由 mock/session.ts 负责）；
 *   - 不重复实现 CSRF（client 自动注入；logout 失败保留用户并向上抛出）；
 *   - Sprint 3-1 混合模式：真实认证成功后经 api/auth-bridge.ts 建立/复用 Mock 业务会话
 *     （只镜像公开 UserDTO，不复制真实 Cookie / CSRF Token）；真实登出、确定未登录、
 *     会话失效时同步清理。纯 Mock / 全真实模式下桥接为 no-op。
 */

import { computed, ref } from "vue"
import { defineStore } from "pinia"
import { apiRequest, ApiClientError } from "../api/client"
import { adoptRealUserIntoMockSession, clearMockSessionForRealAuth } from "../api/auth-bridge"
import type { User } from "../types/api"

export const useAuthStore = defineStore("auth", () => {
  const user = ref<User | null>(null)
  /** /auth/me 探测已完成（成功或确定未登录）；网络异常时保持 false 以便重试 */
  const initialized = ref(false)
  /** 初始化的非 401 失败（网络等）；守卫据此阻止进入受保护页面，不当成未登录 */
  const initError = ref<ApiClientError | null>(null)
  /** 记忆化：并发调用共享同一个初始化过程 */
  let initPromise: Promise<void> | null = null

  const isAuthenticated = computed(() => user.value !== null)

  /** 确保完成一次 GET /auth/me 探测；401 视为未登录，其他错误保留并向上抛出 */
  function ensureInitialized(): Promise<void> {
    if (initialized.value) {
      return Promise.resolve()
    }
    if (initPromise !== null) {
      return initPromise
    }
    const probe = async (): Promise<void> => {
      try {
        const response = await apiRequest<User>({ path: "/auth/me" })
        user.value = response.body
        // 刷新恢复：真实用户 → Mock 业务会话（混合模式；纯 Mock 为 no-op）
        if (response.body !== null) {
          adoptRealUserIntoMockSession(response.body)
        }
        initError.value = null
        initialized.value = true
      } catch (error) {
        if (
          error instanceof ApiClientError &&
          error.kind === "http" &&
          error.status === 401 &&
          (error.payload.code === "AUTH_REQUIRED" || error.payload.code === "AUTH_EXPIRED")
        ) {
          // 401 AUTH_REQUIRED＝无会话；AUTH_EXPIRED＝会话已失效。两者都确定未登录
          user.value = null
          initError.value = null
          initialized.value = true
          // 真实会话已不存在：一并清理可能残留的 Mock 业务会话（仅混合模式生效）
          clearMockSessionForRealAuth()
          return
        }
        // 网络/其他错误：不当成未登录；保留错误、允许下次导航重试
        initError.value =
          error instanceof ApiClientError
            ? error
            : new ApiClientError(0, { code: "INTERNAL_ERROR", message: "初始化失败", details: null, request_id: "req_store_init" }, "network")
        initPromise = null
        throw error
      }
    }
    initPromise = probe()
    return initPromise
  }

  /** 登录：成功更新 user 并返回；失败（401 等）向上抛 ApiClientError 供页面提示 */
  async function login(email: string, password: string): Promise<User> {
    const response = await apiRequest<User>({ method: "POST", path: "/auth/login", body: { email, password } })
    // 契约：200 必为 UserDTO；204 语义不适用于本端点
    const loginUser = response.body as User
    user.value = loginUser
    // 真实登录成功 → 建立/复用 Mock 业务会话（混合模式；纯 Mock 为 no-op）
    adoptRealUserIntoMockSession(loginUser)
    return loginUser
  }

  /** 注册：成功即建立会话并更新 user；失败（422 details/403）向上抛出供表单映射 */
  async function register(email: string, password: string, displayName: string): Promise<User> {
    const response = await apiRequest<User>({
      method: "POST",
      path: "/auth/register",
      body: { email, password, display_name: displayName },
    })
    const registered = response.body as User
    user.value = registered
    // 真实注册成功与登录一致：建立/复用 Mock 业务会话
    adoptRealUserIntoMockSession(registered)
    return registered
  }

  /**
   * 会话被服务端判定失效（受保护请求 401 AUTH_REQUIRED / AUTH_EXPIRED）：
   * 清空本地用户并标记初始化完成，避免守卫再次探测；跳转由 main.ts 统一执行。
   */
  function markSessionExpired(): void {
    user.value = null
    initError.value = null
    initialized.value = true
    // 真实会话失效：清理 Mock 业务会话，避免残留登录上下文（仅混合模式生效）
    clearMockSessionForRealAuth()
  }

  /** 登出：成功清空 user；失败不能假装成功——保留用户并向上抛出 */
  async function logout(): Promise<void> {
    try {
      await apiRequest({ method: "POST", path: "/auth/logout" })
    } catch (error) {
      if (
        error instanceof ApiClientError &&
        error.kind === "http" &&
        error.status === 401 &&
        (error.payload.code === "AUTH_REQUIRED" || error.payload.code === "AUTH_EXPIRED")
      ) {
        // 401＝服务端会话已不存在（或已失效），事实上的已登出：清空本地用户（非失败场景）
        user.value = null
        clearMockSessionForRealAuth()
        return
      }
      // 网络/403 CSRF 等真实失败：不清空用户，向上抛出
      throw error
    }
    user.value = null
    clearMockSessionForRealAuth()
  }

  return {
    user,
    initialized,
    initError,
    isAuthenticated,
    ensureInitialized,
    markSessionExpired,
    login,
    register,
    logout,
  }
})
