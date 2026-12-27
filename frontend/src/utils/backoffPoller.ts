/**
 * 可退避、可暂停的任务状态轮询调度器
 *
 * 目标：
 *   - 有活动任务时按指数退避（初始延迟 × 1.5^attempts，封顶 maxDelayMs）请求；
 *   - 任务全部结束（isActive 返回 false）或显式停用时停止；
 *   - 长时间 queued/running 达到 maxAttempts 或 maxDurationMs 后自动暂停，
 *     避免持续高频请求；调用方通过 restart() 在手动刷新时恢复；
 *   - stop() 永久停止（组件卸载时调用），不会再有回调。
 *
 * 不依赖 Vue，便于单测用 fake timers 验证退避、暂停与停止。
 */

export interface BackoffPollerOptions {
  /** 首次轮询延迟（毫秒） */
  initialDelayMs: number
  /** 最大轮询间隔（毫秒） */
  maxDelayMs: number
  /** 达到该轮询次数后自动暂停 */
  maxAttempts: number
  /** 持续活动超过该时长后自动暂停（毫秒） */
  maxDurationMs: number
  /** 当前是否仍有需要轮询的任务 */
  isActive: () => boolean
  /** 一次轮询动作（通常为刷新列表或任务状态） */
  tick: () => void | Promise<void>
  /** 自动暂停时回调 */
  onPause?: () => void
}

export interface BackoffPoller {
  /** 根据当前活动状态启用或停用轮询 */
  setActive: (active: boolean) => void
  /** 手动刷新后重置退避计数与暂停状态，并重新开始调度 */
  restart: () => void
  /** 组件卸载时永久停止 */
  stop: () => void
  /** 当前是否因长时间活动而暂停 */
  isPaused: () => boolean
}

export function createBackoffPoller(options: BackoffPollerOptions): BackoffPoller {
  let timer: ReturnType<typeof setTimeout> | null = null
  let attempts = 0
  let startedAt: number | null = null
  let active = false
  let paused = false
  let running = false
  let stopped = false

  function clearTimer(): void {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function resetCounters(): void {
    attempts = 0
    startedAt = active ? Date.now() : null
    paused = false
  }

  function schedule(): void {
    if (stopped || running || timer !== null || !active || paused) {
      return
    }
    if (!options.isActive()) {
      return
    }
    if (startedAt === null) {
      startedAt = Date.now()
    }
    if (attempts >= options.maxAttempts || Date.now() - startedAt >= options.maxDurationMs) {
      paused = true
      clearTimer()
      options.onPause?.()
      return
    }
    const delay = Math.min(
      options.maxDelayMs,
      Math.round(options.initialDelayMs * Math.pow(1.5, attempts)),
    )
    timer = setTimeout(() => {
      timer = null
      void runTick()
    }, delay)
  }

  async function runTick(): Promise<void> {
    if (stopped || !active || paused) {
      return
    }
    running = true
    if (startedAt === null) {
      startedAt = Date.now()
    }
    attempts += 1
    try {
      await options.tick()
    } catch {
      // tick 自行负责错误呈现；调度器继续按活动状态决定是否重试
    } finally {
      running = false
      if (stopped) {
        return
      }
      if (!active || !options.isActive()) {
        active = false
        clearTimer()
        attempts = 0
        startedAt = null
        paused = false
        return
      }
      schedule()
    }
  }

  function setActive(next: boolean): void {
    if (stopped) {
      return
    }
    if (!next) {
      active = false
      clearTimer()
      attempts = 0
      startedAt = null
      paused = false
      return
    }
    if (!active) {
      active = true
      attempts = 0
      startedAt = Date.now()
      paused = false
    }
    schedule()
  }

  function restart(): void {
    if (stopped) {
      return
    }
    clearTimer()
    attempts = 0
    paused = false
    startedAt = active ? Date.now() : null
    schedule()
  }

  function stop(): void {
    stopped = true
    active = false
    clearTimer()
  }

  return {
    setActive,
    restart,
    stop,
    isPaused: () => paused,
  }
}
