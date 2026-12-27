import { flushPromises, mount } from "@vue/test-utils"
import { afterEach, describe, expect, it, vi } from "vitest"
import AiBindingDialog from "./AiBindingDialog.vue"
import { resetAiStatus } from "../stores/ai"
import type { AiStatus } from "../types/api"

const { apiRequestMock } = vi.hoisted(() => ({ apiRequestMock: vi.fn() }))
vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>()
  return { ...actual, apiRequest: apiRequestMock }
})

const ElAlertStub = {
  name: "ElAlert",
  props: { title: String },
  template: "<div class='alert-stub'>{{ title }}</div>",
}

function makeStatus(overrides: Partial<AiStatus> = {}): AiStatus {
  return {
    configured: true,
    enabled: true,
    provider: "deepseek",
    model: "deepseek-flash",
    key_configured: true,
    installation_id: "inst",
    bound: false,
    bound_to_current_user: false,
    bound_user: null,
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
    ...overrides,
  }
}

function mountDialog() {
  return mount(AiBindingDialog, {
    props: { open: true },
    global: {
      stubs: { "el-alert": ElAlertStub },
    },
  })
}

describe("AiBindingDialog 账号绑定入口", () => {
  afterEach(() => {
    resetAiStatus()
    vi.clearAllMocks()
  })

  it("未绑定时生成一次性绑定码并展示 ConfigureAI.bat 操作指引", async () => {
    let generated = false
    apiRequestMock.mockImplementation(async (request: { path: string; method?: string }) => {
      if (request.path === "/ai/status") {
        return { status: 200, body: makeStatus() }
      }
      if (request.path === "/ai/binding-codes" && request.method === "POST") {
        generated = true
        return {
          status: 200,
          body: { code: "ABCD-EFGH-JKLM", expires_at: new Date(Date.now() + 300_000).toISOString() },
        }
      }
      throw new Error(`unexpected request ${request.path}`)
    })
    const wrapper = mountDialog()
    await flushPromises()
    expect(generated).toBe(false)
    expect(wrapper.text()).toContain("ConfigureAI.bat")
    expect(wrapper.text()).toContain("尚未生成绑定码")
    expect(wrapper.text()).not.toContain("API Key")

    await wrapper.find('[data-testid="ai-binding-generate"]').trigger("click")
    await flushPromises()
    expect(generated).toBe(true)
    expect(wrapper.find('[data-testid="ai-binding-code"]').text()).toBe("ABCD-EFGH-JKLM")
    expect(wrapper.text()).toContain("5 分钟内有效")
    expect(wrapper.text()).toContain("不是 API Key")
    wrapper.unmount()
  })

  it("已绑定当前账号时展示成功状态且不再提供生成按钮", async () => {
    apiRequestMock.mockResolvedValue({
      status: 200,
      body: makeStatus({
        bound: true,
        bound_to_current_user: true,
        bound_user: { display_name: "普通用户", email: "user@example.com" },
      }),
    })
    const wrapper = mountDialog()
    await flushPromises()
    expect(wrapper.text()).toContain("当前账号已绑定此智能识别配置")
    expect(wrapper.text()).toContain("user@example.com")
    expect(wrapper.find('[data-testid="ai-binding-generate"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it("管理员账号不可绑定，生成按钮禁用", async () => {
    apiRequestMock.mockResolvedValue({
      status: 200,
      body: makeStatus({ state: "ineligible", bound: false, bound_to_current_user: false }),
    })
    const wrapper = mountDialog()
    await flushPromises()
    expect(wrapper.text()).toContain("管理员账号不能绑定或授权智能识别")
    expect(wrapper.find('[data-testid="ai-binding-generate"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
