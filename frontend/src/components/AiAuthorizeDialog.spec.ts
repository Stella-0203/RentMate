import { mount } from "@vue/test-utils"
import { describe, expect, it } from "vitest"
import AiAuthorizeDialog from "./AiAuthorizeDialog.vue"
import type { AiStatus, Job } from "../types/api"

function makeAiStatus(overrides: Partial<AiStatus> = {}): AiStatus {
  return {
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
    ...overrides,
  }
}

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
    authorized: false,
    ...overrides,
  }
}

const ElAlertStub = {
  name: "ElAlert",
  props: { title: String },
  template: "<div class='alert'>{{ title }}</div>",
}

function mountDialog(aiStatus: AiStatus | null, job: Job | null) {
  return mount(AiAuthorizeDialog, {
    props: {
      open: true,
      context: "material" as const,
      aiStatus,
      job,
    },
    global: {
      stubs: { "el-alert": ElAlertStub },
    },
  })
}

describe("AiAuthorizeDialog 统一授权确认", () => {
  it("默认不勾选同意且未同意不可确认；勾选后确认才发出事件", async () => {
    const wrapper = mountDialog(makeAiStatus(), makeJob())
    expect(wrapper.find('[data-testid="ai-authorize-dialog"]').exists()).toBe(true)
    const consent = wrapper.find('[data-testid="ai-authorize-consent"]').element as HTMLInputElement
    const confirm = wrapper.find('[data-testid="ai-authorize-confirm"]').element as HTMLButtonElement
    expect(consent.checked).toBe(false)
    expect(confirm.disabled).toBe(true)
    expect(wrapper.text()).toContain("可能产生费用")
    expect(wrapper.text()).toContain("API Key")
    expect(wrapper.text()).toContain("最多调用模型 1 次")
    expect(wrapper.text()).toContain("单次超时 120 秒")
    expect(wrapper.text()).toContain("4096 tokens")

    await wrapper.find('[data-testid="ai-authorize-confirm"]').trigger("click")
    expect(wrapper.emitted("confirm")).toBeUndefined()

    await wrapper.find('[data-testid="ai-authorize-consent"]').setValue(true)
    expect(confirm.disabled).toBe(false)
    await wrapper.find('[data-testid="ai-authorize-confirm"]').trigger("click")
    expect(wrapper.emitted("confirm")).toHaveLength(1)
  })

  it("取消只发出取消事件，不触发表单提交；重新打开时同意状态重置", async () => {
    const wrapper = mountDialog(makeAiStatus(), makeJob())
    await wrapper.find('[data-testid="ai-authorize-consent"]').setValue(true)
    await wrapper.find('[data-testid="ai-authorize-cancel"]').trigger("click")
    expect(wrapper.emitted("cancel")).toHaveLength(1)
    expect(wrapper.emitted("confirm")).toBeUndefined()

    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true })
    const consent = wrapper.find('[data-testid="ai-authorize-consent"]').element as HTMLInputElement
    expect(consent.checked).toBe(false)
  })

  it("AI 未就绪时展示本地配置指引并禁用同意与确认", () => {
    const wrapper = mountDialog(
      makeAiStatus({ state: "unconfigured", configured: false, enabled: false }),
      makeJob(),
    )
    expect(wrapper.find('[data-testid="ai-authorize-guidance"]').text()).toContain("ConfigureAI.bat")
    const consent = wrapper.find('[data-testid="ai-authorize-consent"]').element as HTMLInputElement
    expect(consent.disabled).toBe(true)
    const confirm = wrapper.find('[data-testid="ai-authorize-confirm"]').element as HTMLButtonElement
    expect(confirm.disabled).toBe(true)
  })

  it("已授权但配置代次变化时提示重新授权", () => {
    const wrapper = mountDialog(
      makeAiStatus({ config_generation: "gen-new" }),
      makeJob({ authorized: true, authorization_generation: "gen-old" }),
    )
    expect(wrapper.text()).toContain("授权已失效")
    const confirm = wrapper.find('[data-testid="ai-authorize-confirm"]')
    expect(confirm.text()).toBe("重新授权")
  })
})
