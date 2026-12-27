import { flushPromises, mount } from "@vue/test-utils"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { defineComponent, h } from "vue"
import { ElMessage } from "element-plus"
import MaterialsTab from "./MaterialsTab.vue"
import { resetAiStatus } from "../../stores/ai"
import type { AiStatus, Job, Material } from "../../types/api"

const { apiRequestMock } = vi.hoisted(() => ({ apiRequestMock: vi.fn() }))
vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>()
  return { ...actual, apiRequest: apiRequestMock }
})

const ElButtonStub = defineComponent({
  name: "ElButton",
  props: { disabled: Boolean, loading: Boolean },
  emits: ["click"],
  setup(props, { slots, emit }) {
    return () =>
      h(
        "button",
        {
          disabled: props.disabled,
          onClick: () => {
            if (!props.disabled) {
              emit("click")
            }
          },
        },
        slots.default?.(),
      )
  },
})

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: "job-1",
    task_type: "extract_material",
    status: "queued",
    attempt: 0,
    max_attempts: 3,
    target_type: "material",
    target_id: "m-1",
    replayed: false,
    ...overrides,
  }
}

function makeMaterial(overrides: Partial<Material> = {}): Material {
  return {
    id: "m-1",
    plan_id: "plan-1",
    origin: "upload",
    material_type: "text",
    original_filename: "rent.txt",
    mime_type: "text/plain",
    byte_size: 100,
    parse_status: "parsed",
    parse_error: null,
    is_deleted: false,
    latest_job: null,
    created_at: "2026-12-28T00:00:00+08:00",
    ...overrides,
  }
}

function listResponse(items: Material[]) {
  return {
    status: 200,
    body: { items, page: 1, size: 100, total: items.length },
  }
}

const MaterialUploadPanelStub = defineComponent({
  name: "MaterialUploadPanel",
  emits: ["uploaded"],
  setup() {
    return () => h("div", { class: "upload-panel-stub" })
  },
})

function mountTab() {
  return mount(MaterialsTab, {
    props: { pid: "p1", propertyName: "测试房源" },
    global: {
      stubs: {
        "el-button": ElButtonStub,
        "el-alert": { props: ["title"], template: "<div>{{ title }}</div>" },
        MaterialUploadPanel: MaterialUploadPanelStub,
        MaterialDetailDrawer: true,
        MaterialLinkDialog: true,
        MaterialDeleteDialog: true,
      },
    },
  })
}

describe("MaterialsTab 解析状态与智能识别状态", () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
    resetAiStatus()
  })

  it("区分图片仅保存、排队、成功、失败、取消与解析失败提示", async () => {
    const materials: Material[] = [
      makeMaterial({
        id: "m-img",
        original_filename: "room.png",
        material_type: "image",
        mime_type: "image/png",
        parse_status: "stored",
      }),
      makeMaterial({
        id: "m-queued",
        original_filename: "queued.txt",
        latest_job: makeJob({ status: "queued", authorized: false }),
      }),
      makeMaterial({
        id: "m-authorized",
        original_filename: "authorized.txt",
        latest_job: makeJob({
          id: "j-auth",
          status: "queued",
          authorized: true,
          authorization_generation: "gen-1",
        }),
      }),
      makeMaterial({
        id: "m-ok",
        original_filename: "ok.txt",
        latest_job: makeJob({ id: "j2", status: "succeeded" }),
      }),
      makeMaterial({
        id: "m-failed",
        original_filename: "failed.txt",
        latest_job: makeJob({ id: "j3", status: "failed" }),
      }),
      makeMaterial({
        id: "m-cancelled",
        original_filename: "cancelled.txt",
        latest_job: makeJob({ id: "j4", status: "cancelled" }),
      }),
      makeMaterial({
        id: "m-parse-code",
        original_filename: "bad.txt",
        parse_status: "parse_failed",
        parse_error: "parse_failed",
      }),
      makeMaterial({
        id: "m-parse-stack",
        original_filename: "stack.pdf",
        material_type: "pdf",
        mime_type: "application/pdf",
        parse_status: "parse_failed",
        parse_error: "Traceback (most recent call last):\n  File \"parse.py\", line 12\nINTERNAL_ERROR",
      }),
    ]
    apiRequestMock.mockResolvedValue(listResponse(materials))
    const wrapper = mountTab()
    await flushPromises()

    const cardFor = (filename: string) => {
      const card = wrapper
        .findAll(".material-card")
        .find((candidate) => candidate.find(".material-name").text() === filename)
      expect(card, `找不到材料卡片 ${filename}`).toBeTruthy()
      return card!
    }

    const imageCard = cardFor("room.png")
    expect(imageCard.text()).toContain("已保存（图片不解析）")
    expect(imageCard.text()).not.toContain("等待智能识别")
    expect(imageCard.text()).not.toContain("重新识别内容")

    const queuedCard = cardFor("queued.txt")
    expect(queuedCard.text()).toContain("已解析")
    expect(queuedCard.text()).toContain("等待授权")
    expect(queuedCard.text()).toContain("尚未获得你的授权")
    expect(queuedCard.text()).toContain("授权智能识别")
    expect(queuedCard.text()).not.toContain("正在排队")

    const authorizedCard = cardFor("authorized.txt")
    expect(authorizedCard.text()).toContain("已授权，等待识别")
    expect(authorizedCard.text()).toContain("已授权")

    expect(cardFor("ok.txt").text()).toContain("识别完成，待查看")
    const failedText = cardFor("failed.txt").text()
    expect(failedText).toContain("识别失败")
    expect(failedText).toContain("智能识别未完成，可稍后重新识别")
    expect(cardFor("cancelled.txt").text()).toContain("识别已取消")

    for (const name of ["bad.txt", "stack.pdf"]) {
      const text = cardFor(name).text()
      expect(text).toContain("文件解析失败，请检查文件内容或格式后重试。")
      expect(text).not.toContain("parse_failed")
      expect(text).not.toContain("INTERNAL_ERROR")
      expect(text).not.toContain("Traceback")
    }
    wrapper.unmount()
  })

  it("上传成功反馈区分图片仅保存、解析失败与智能识别排队", async () => {
    apiRequestMock.mockResolvedValue(listResponse([]))
    const successSpy = vi.spyOn(ElMessage, "success").mockImplementation((() => undefined) as never)
    const warningSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => undefined) as never)
    const wrapper = mountTab()
    await flushPromises()
    const uploadPanel = wrapper.findComponent(MaterialUploadPanelStub)

    uploadPanel.vm.$emit(
      "uploaded",
      makeMaterial({
        id: "m-queued",
        latest_job: makeJob({ status: "queued" }),
      }),
    )
    await flushPromises()
    expect(successSpy).toHaveBeenCalledWith(
      "文件已解析；智能识别任务尚未授权，确认授权后才会调用外部模型，你也可以直接手动维护房源信息。",
    )

    uploadPanel.vm.$emit(
      "uploaded",
      makeMaterial({
        id: "m-failed",
        parse_status: "parse_failed",
        parse_error: "parse_failed",
        latest_job: null,
      }),
    )
    await flushPromises()
    expect(warningSpy).toHaveBeenCalledWith("文件已保存，但解析失败，请检查文件内容或格式后重试。")

    uploadPanel.vm.$emit(
      "uploaded",
      makeMaterial({
        id: "m-img",
        material_type: "image",
        mime_type: "image/png",
        parse_status: "stored",
        latest_job: null,
      }),
    )
    await flushPromises()
    expect(successSpy).toHaveBeenCalledWith("图片已保存（不解析）；材料列表已更新")

    successSpy.mockRestore()
    warningSpy.mockRestore()
    wrapper.unmount()
  })
})

describe("MaterialsTab 列表级轮询", () => {
  beforeEach(() => {
    vi.useFakeTimers()
    apiRequestMock.mockReset()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it("复用材料列表批量请求退避刷新，任务结束后停止，卸载后不再请求", async () => {
    const queued = makeMaterial({
      id: "m1",
      latest_job: makeJob({ status: "queued", authorized: true }),
    })
    const succeeded = makeMaterial({ id: "m1", latest_job: makeJob({ status: "succeeded" }) })
    let calls = 0
    apiRequestMock.mockImplementation(async () => {
      calls += 1
      return listResponse([calls >= 3 ? succeeded : queued])
    })

    const wrapper = mountTab()
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain("已授权，等待识别")

    await vi.advanceTimersByTimeAsync(1999)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(2)

    // 第二次延迟按 1.5 倍退避（3000ms）
    await vi.advanceTimersByTimeAsync(2999)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain("识别完成，待查看")

    // 已结束任务停止轮询
    await vi.advanceTimersByTimeAsync(60000)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(3)

    // 只请求材料列表（批量 latest_job），不逐条请求 /jobs/{id}
    for (const callArgs of apiRequestMock.mock.calls) {
      const request = callArgs[0] as { path: string; query?: Record<string, string> }
      expect(request.path).toBe("/properties/p1/materials")
      expect(request.query).toEqual({ page: "1", size: "100" })
    }
    wrapper.unmount()
  })

  it("长时间 queued 退避后自动暂停，手动刷新恢复", async () => {
    const queued = makeMaterial({
      id: "m1",
      latest_job: makeJob({ status: "queued", authorized: true }),
    })
    apiRequestMock.mockResolvedValue(listResponse([queued]))

    const wrapper = mountTab()
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(1)

    const delays = [2000, 3000, 4500, 6750, 10125, 15000, 15000, 15000, 15000, 15000]
    for (const delay of delays) {
      await vi.advanceTimersByTimeAsync(delay - 1)
      await flushPromises()
      const before = apiRequestMock.mock.calls.length
      await vi.advanceTimersByTimeAsync(1)
      await flushPromises()
      expect(apiRequestMock.mock.calls.length).toBe(before + 1)
    }
    expect(apiRequestMock).toHaveBeenCalledTimes(11)
    expect(wrapper.find('[data-testid="material-poll-paused"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="material-poll-paused"]').text()).toContain("自动刷新已暂停")

    await vi.advanceTimersByTimeAsync(60000)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(11)

    const refreshButton = wrapper.findAll("button").find((button) => button.text() === "刷新")
    expect(refreshButton).toBeTruthy()
    await refreshButton!.trigger("click")
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(12)
    expect(wrapper.find('[data-testid="material-poll-paused"]').exists()).toBe(false)

    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(13)
    wrapper.unmount()
  })

  it("组件销毁后停止轮询", async () => {
    const queued = makeMaterial({
      id: "m1",
      latest_job: makeJob({ status: "queued", authorized: true }),
    })
    apiRequestMock.mockResolvedValue(listResponse([queued]))
    const wrapper = mountTab()
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(60000)
    await flushPromises()
    expect(apiRequestMock).toHaveBeenCalledTimes(1)
  })
})

describe("MaterialsTab 智能识别授权确认", () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
    resetAiStatus()
  })

  const readyStatus: AiStatus = {
    configured: true,
    enabled: true,
    provider: "deepseek",
    model: "deepseek-flash",
    key_configured: true,
    installation_id: "inst",
    bound: true,
    bound_to_current_user: true,
    bound_user: { display_name: "u", email: "u@example.com" },
    state: "ready",
    config_generation: "gen-1",
    max_calls_per_job: 1,
    timeout_seconds: 120,
    max_context_chars: 64000,
    worker: {
      running: true,
      status: "running",
      heartbeat_at: null,
      mode: "cleanup+ai",
      ai_state: "ready",
    },
  }

  it("取消授权不产生任何请求；确认后复用已存在的未授权 queued Job 而不重复创建", async () => {
    const material = makeMaterial({
      latest_job: makeJob({
        id: "job-q",
        status: "queued",
        authorized: false,
      }),
    })
    const posts: Array<{ path: string; method?: string }> = []
    apiRequestMock.mockImplementation(async (request: { path: string; method?: string }) => {
      if (request.path === "/properties/p1/materials") {
        return listResponse([material])
      }
      if (request.path === "/ai/status") {
        return { status: 200, body: readyStatus }
      }
      if ((request.method ?? "GET") === "POST") {
        posts.push(request)
      }
      if (request.path === "/jobs/job-q/authorize") {
        return {
          status: 200,
          body: {
            job_id: "job-q",
            task_type: "extract_material",
            authorized: true,
            replayed: false,
            authorized_at: "2026-12-28T00:00:00+08:00",
          },
        }
      }
      if (request.path === "/jobs/job-q") {
        return {
          status: 200,
          body: makeJob({ id: "job-q", status: "succeeded", authorized: true }),
        }
      }
      throw new Error(`unexpected request ${request.method ?? "GET"} ${request.path}`)
    })
    const wrapper = mountTab()
    await flushPromises()
    const action = wrapper.find('[data-testid="material-recognition-action"]')
    expect(action.text()).toBe("授权智能识别")
    await action.trigger("click")
    await flushPromises()
    expect(wrapper.find('[data-testid="ai-authorize-dialog"]').exists()).toBe(true)
    const consent = wrapper.find('[data-testid="ai-authorize-consent"]')
    expect((consent.element as HTMLInputElement).checked).toBe(false)
    const confirm = wrapper.find('[data-testid="ai-authorize-confirm"]')
    expect((confirm.element as HTMLButtonElement).disabled).toBe(true)
    await wrapper.find('[data-testid="ai-authorize-cancel"]').trigger("click")
    await flushPromises()
    expect(wrapper.find('[data-testid="ai-authorize-dialog"]').exists()).toBe(false)
    expect(posts).toHaveLength(0)

    await action.trigger("click")
    await flushPromises()
    await wrapper.find('[data-testid="ai-authorize-consent"]').setValue(true)
    await wrapper.find('[data-testid="ai-authorize-confirm"]').trigger("click")
    await flushPromises()
    expect(posts.map((call) => `${call.method} ${call.path}`)).toEqual([
      "POST /jobs/job-q/authorize",
    ])
    expect(wrapper.find('[data-testid="ai-authorize-dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it("无任务时确认后创建并授权一次，未配置时确认按钮不可用", async () => {
    const material = makeMaterial({ latest_job: null })
    const posts: Array<{ path: string; method?: string }> = []
    let statusState: AiStatus = readyStatus
    apiRequestMock.mockImplementation(async (request: { path: string; method?: string }) => {
      if (request.path === "/properties/p1/materials") {
        return listResponse([material])
      }
      if (request.path === "/ai/status") {
        return { status: 200, body: statusState }
      }
      if ((request.method ?? "GET") === "POST") {
        posts.push(request)
      }
      if (request.path === "/materials/m-1/extract" && request.method === "POST") {
        return { status: 202, body: { job_id: "job-new", replayed: false } }
      }
      if (request.path === "/jobs/job-new/authorize" && request.method === "POST") {
        return {
          status: 200,
          body: {
            job_id: "job-new",
            task_type: "extract_material",
            authorized: true,
            replayed: false,
            authorized_at: "2026-12-28T00:00:00+08:00",
          },
        }
      }
      if (request.path === "/jobs/job-new") {
        return {
          status: 200,
          body: makeJob({ id: "job-new", status: "succeeded", authorized: true }),
        }
      }
      throw new Error(`unexpected request ${request.method ?? "GET"} ${request.path}`)
    })
    const wrapper = mountTab()
    await flushPromises()
    const action = wrapper.find('[data-testid="material-recognition-action"]')
    expect(action.text()).toBe("识别材料内容")

    statusState = { ...readyStatus, state: "unconfigured", configured: false, enabled: false }
    await action.trigger("click")
    await flushPromises()
    expect(wrapper.find('[data-testid="ai-authorize-guidance"]').text()).toContain("ConfigureAI.bat")
    expect(
      (wrapper.find('[data-testid="ai-authorize-consent"]').element as HTMLInputElement).disabled,
    ).toBe(true)
    await wrapper.find('[data-testid="ai-authorize-cancel"]').trigger("click")

    statusState = readyStatus
    await action.trigger("click")
    await flushPromises()
    await wrapper.find('[data-testid="ai-authorize-consent"]').setValue(true)
    await wrapper.find('[data-testid="ai-authorize-confirm"]').trigger("click")
    await flushPromises()
    expect(posts.map((call) => `${call.method} ${call.path}`)).toEqual([
      "POST /materials/m-1/extract",
      "POST /jobs/job-new/authorize",
    ])
    wrapper.unmount()
  })
})
