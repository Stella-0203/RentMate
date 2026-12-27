import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { createBackoffPoller } from "./backoffPoller"

describe("createBackoffPoller", () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it("按指数退避调度，达到最大次数后暂停，手动 restart 可恢复", async () => {
    const tick = vi.fn(async () => {})
    const onPause = vi.fn()
    let active = true
    const poller = createBackoffPoller({
      initialDelayMs: 1000,
      maxDelayMs: 4000,
      maxAttempts: 5,
      maxDurationMs: 600000,
      isActive: () => active,
      tick,
      onPause,
    })

    poller.setActive(true)
    await vi.advanceTimersByTimeAsync(999)
    expect(tick).toHaveBeenCalledTimes(0)
    await vi.advanceTimersByTimeAsync(1)
    expect(tick).toHaveBeenCalledTimes(1)

    // 1.5 倍退避：1500 → 2250 → 3375 → 封顶 4000
    await vi.advanceTimersByTimeAsync(1499)
    expect(tick).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(tick).toHaveBeenCalledTimes(2)

    await vi.advanceTimersByTimeAsync(2250)
    expect(tick).toHaveBeenCalledTimes(3)
    await vi.advanceTimersByTimeAsync(3375)
    expect(tick).toHaveBeenCalledTimes(4)
    await vi.advanceTimersByTimeAsync(4000)
    expect(tick).toHaveBeenCalledTimes(5)
    expect(onPause).toHaveBeenCalledTimes(1)
    expect(poller.isPaused()).toBe(true)

    await vi.advanceTimersByTimeAsync(60000)
    expect(tick).toHaveBeenCalledTimes(5)

    poller.restart()
    expect(poller.isPaused()).toBe(false)
    await vi.advanceTimersByTimeAsync(1000)
    expect(tick).toHaveBeenCalledTimes(6)
    poller.stop()
  })

  it("任务结束后停止轮询；停用或 stop 后不再触发", async () => {
    let active = true
    const tick = vi.fn(async () => {
      active = false
    })
    const poller = createBackoffPoller({
      initialDelayMs: 500,
      maxDelayMs: 2000,
      maxAttempts: 10,
      maxDurationMs: 60000,
      isActive: () => active,
      tick,
    })
    poller.setActive(true)
    await vi.advanceTimersByTimeAsync(500)
    expect(tick).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(60000)
    expect(tick).toHaveBeenCalledTimes(1)

    active = true
    poller.setActive(true)
    poller.setActive(false)
    await vi.advanceTimersByTimeAsync(60000)
    expect(tick).toHaveBeenCalledTimes(1)

    poller.setActive(true)
    poller.stop()
    await vi.advanceTimersByTimeAsync(60000)
    expect(tick).toHaveBeenCalledTimes(1)
  })

  it("超过最长持续时间后暂停", async () => {
    const tick = vi.fn(async () => {})
    const onPause = vi.fn()
    const poller = createBackoffPoller({
      initialDelayMs: 1000,
      maxDelayMs: 1000,
      maxAttempts: 100,
      maxDurationMs: 2500,
      isActive: () => true,
      tick,
      onPause,
    })
    poller.setActive(true)
    await vi.advanceTimersByTimeAsync(1000)
    await vi.advanceTimersByTimeAsync(1000)
    expect(tick).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1000)
    expect(tick).toHaveBeenCalledTimes(3)
    expect(poller.isPaused()).toBe(true)
    expect(onPause).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(10000)
    expect(tick).toHaveBeenCalledTimes(3)
    poller.stop()
  })
})
