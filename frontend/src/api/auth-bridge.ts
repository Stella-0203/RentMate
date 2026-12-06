/**
 * 真实认证 ↔ Mock 业务会话桥（Sprint 3-1）
 *
 * 背景：真实认证由后端 HttpOnly Session Cookie 维护；Mock 业务路由要求
 * mock/session.ts 的会话（用户 + X-CSRF-Token 双提交）。两套会话互相独立，
 * 真实登录后直接访问 Mock 业务会因 getSession() === null 被全局门拦成 401。
 *
 * 方案：真实认证成功后，只把后端返回的公开 UserDTO 镜像为 Mock 会话；
 * Mock 侧 CSRF Token 在浏览器本地随机生成——与真实 session / csrf_token Cookie
 * 完全无关，不复制、不持久化任何真实凭证。
 *
 * 边界：
 *   - 非混合模式（纯 Mock / 全真实）下全部 no-op，原有 Mock 会话行为不变；
 *   - 只接收 UserDTO（公开资料），密码、Session Cookie、真实 CSRF Token 不进入本模块；
 *   - 真实会话仍是唯一登录态来源：Mock 会话只承担业务演示层的用户上下文；
 *   - 同一用户重复认证（如刷新后 /auth/me）复用既有 Mock 会话与 Token，避免会话抖动。
 */

import { isMixedApiMode } from "./endpoint-mode"
import { clearSession, getSession, setSession } from "./mock/session"
import type { User } from "../types/api"

/**
 * 真实认证成功（登录 / 注册 / 刷新后 /auth/me）后建立或复用 Mock 业务会话。
 * 用户不同（或原会话不存在）时替换 Mock 会话；Token 为本地随机生成。
 */
export function adoptRealUserIntoMockSession(user: User): void {
  if (!isMixedApiMode()) {
    return
  }
  const existing = getSession()
  if (existing !== null && existing.user.id === user.id) {
    return
  }
  setSession(user, crypto.randomUUID())
}

/** 真实登出、确定未登录或真实会话失效时清理 Mock 业务会话（仅混合模式生效） */
export function clearMockSessionForRealAuth(): void {
  if (!isMixedApiMode()) {
    return
  }
  clearSession()
}
