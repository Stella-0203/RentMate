/**
 * P3.2-A 本机智能识别状态（GET /ai/status）。
 *
 * 该状态只包含安全摘要：服务地址由前端固定使用同源 /api/v1，不接收 API Key，
 * 不把“本地配置已启用”当作“服务可用”；所有授权入口以服务端 state === ready 为准。
 * 采用模块级响应式状态，避免与页面级 Pinia 挂载方式耦合。
 */
import { reactive } from "vue"
import { apiRequest } from "../api/client"
import type { AiStatus } from "../types/api"

export interface AiRuntimeHolder {
  status: AiStatus | null
  loading: boolean
  error: string | null
  initialized: boolean
}

export const aiRuntimeState = reactive<AiRuntimeHolder>({
  status: null,
  loading: false,
  error: null,
  initialized: false,
})

let requestSeq = 0
let pollTimer: ReturnType<typeof setInterval> | null = null
let wantPolling = false

/** 读取最新状态；失败保留 null（fail-closed），不展示技术细节。 */
export async function refreshAiStatus(): Promise<AiStatus | null> {
  requestSeq += 1
  const seq = requestSeq
  aiRuntimeState.loading = true
  aiRuntimeState.error = null
  try {
    const response = await apiRequest<AiStatus>({ path: "/ai/status" })
    if (seq !== requestSeq) {
      return aiRuntimeState.status
    }
    if (response.body === null || typeof response.body !== "object") {
      aiRuntimeState.status = null
      aiRuntimeState.error = "暂时无法读取智能识别状态"
      return null
    }
    aiRuntimeState.status = response.body
    aiRuntimeState.initialized = true
    return response.body
  } catch {
    if (seq === requestSeq) {
      aiRuntimeState.status = null
      aiRuntimeState.error = "暂时无法读取智能识别状态"
    }
    return null
  } finally {
    if (seq === requestSeq) {
      aiRuntimeState.loading = false
    }
  }
}

/** 在应用外壳中保持状态更新；只有首次读取成功后才启动轮询，测试/离线不遗留定时器。 */
export async function startAiPolling(intervalMs = 3000): Promise<void> {
  wantPolling = true
  const loaded = await refreshAiStatus()
  if (!wantPolling) {
    return
  }
  if (loaded === null && pollTimer === null) {
    // 401/未登录或网络失败时不偷偷轮询；用户登录后由 AppShell 再次触发。
    return
  }
  if (pollTimer === null) {
    pollTimer = setInterval(() => {
      if (wantPolling) {
        void refreshAiStatus()
      }
    }, intervalMs)
  }
}

export function stopAiPolling(): void {
  wantPolling = false
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

export function resetAiStatus(): void {
  stopAiPolling()
  requestSeq += 1
  aiRuntimeState.status = null
  aiRuntimeState.loading = false
  aiRuntimeState.error = null
  aiRuntimeState.initialized = false
}
