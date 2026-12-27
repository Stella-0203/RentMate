import { flushPromises, mount } from "@vue/test-utils"
import { afterEach, describe, expect, it, vi } from "vitest"
import { defineComponent, h } from "vue"
import { createMemoryHistory, createRouter } from "vue-router"
import VerificationsTab from "./VerificationsTab.vue"
import type {
  Job,
  Material,
  VerificationItem,
  VerificationTask,
  VerificationTaskSummary,
} from "../../types/api"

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

const ElAlertStub = defineComponent({
  name: "ElAlert",
  props: { title: String },
  setup(props, { slots }) {
    return () => h("div", { class: "el-alert-stub" }, [props.title, slots.default?.()])
  },
})

function makeItem(overrides: Partial<VerificationItem> = {}): VerificationItem {
  return {
    id: "vi-1",
    item_code: "rent",
    found: false,
    excerpt: null,
    locator: null,
    archive_link_status: "unlinked",
    text_match: null,
    archive_value: null,
    evidence: [],
    disposition: "pending",
    display_hint: "未检索到相关条款",
    ...overrides,
  }
}

function makeMaterial(): Material {
  return {
    id: "m1",
    plan_id: "plan-1",
    origin: "contract",
    material_type: "word",
    original_filename: "contract.docx",
    mime_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    byte_size: 1024,
    parse_status: "parsed",
    parse_error: null,
    is_deleted: false,
    latest_job: null,
    created_at: "2026-12-28T00:00:00+08:00",
  }
}

function makeJob(status: Job["status"]): Job {
  return {
    id: "job-contract",
    task_type: "extract_contract_items",
    status,
    attempt: 0,
    max_attempts: 3,
    target_type: "verification_task",
    target_id: "v1",
    replayed: false,
  }
}

async function mountTab(status: VerificationTask["status"], items: VerificationItem[], jobs: Job[]) {
  const summary: VerificationTaskSummary = {
    id: "v1",
    material_id: "m1",
    status,
    closed_reason: null,
    supersedes_task_id: null,
  }
  const task: VerificationTask = {
    id: "v1",
    property_id: "p1",
    material_id: "m1",
    status,
    closed_reason: null,
    supersedes_task_id: null,
    items,
    unlinked_claims: [],
  }
  apiRequestMock.mockImplementation(async (request: { path: string }) => {
    if (request.path === "/properties/p1/verifications") {
      return { status: 200, body: { items: [summary] } }
    }
    if (request.path === "/verifications/v1") {
      return { status: 200, body: task }
    }
    if (request.path === "/materials/m1") {
      return { status: 200, body: makeMaterial() }
    }
    if (request.path === "/jobs") {
      return { status: 200, body: { items: jobs } }
    }
    throw new Error(`unexpected request ${request.path}`)
  })

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: "/plans/:planId/properties/:pid",
        component: { template: "<div />" },
      },
    ],
  })
  await router.push("/plans/plan-1/properties/p1?tab=verifications")
  await router.isReady()

  const wrapper = mount(VerificationsTab, {
    props: { pid: "p1" },
    global: {
      plugins: [router],
      stubs: {
        "el-button": ElButtonStub,
        "el-alert": ElAlertStub,
        VerificationCreateDialog: true,
        MaterialDetailDrawer: true,
        VerificationItemDrawer: true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe("VerificationsTab 合同核对自动检索表达", () => {
  afterEach(() => {
    vi.clearAllMocks()
  })

  it("queued + found=false 且人工已完成处置：显示等待自动检索，保留人工状态与任务完成状态", async () => {
    const items = [
      makeItem({
        id: "vi-rent",
        item_code: "rent",
        found: false,
        disposition: "modified",
        manual_excerpt: "月租金 4500 元",
        display_hint: "未检索到相关条款",
      }),
      makeItem({
        id: "vi-deposit",
        item_code: "deposit",
        found: false,
        disposition: "accepted",
        display_hint: "未检索到相关条款",
      }),
    ]
    const wrapper = await mountTab("completed", items, [makeJob("queued")])

    const text = wrapper.text()
    expect(text).toContain("已完成")
    expect(text).toContain("自动检索：等待自动检索")
    expect(text).toContain("该任务已完成人工核对；自动检索仍在等待中，你的处置结果不受影响。")
    expect(text).not.toContain("未检索到相关条款")
    expect(text).not.toContain("重新核对")

    const rows = wrapper.findAll(".item-row")
    expect(rows).toHaveLength(2)
    expect(rows[0]!.text()).toContain("已修改")
    expect(rows[0]!.text()).toContain("等待自动检索")
    expect(rows[0]!.text()).toContain("手填摘录：月租金 4500 元")
    expect(rows[0]!.text()).not.toContain("未检索到相关条款")
    expect(rows[1]!.text()).toContain("已确认")
    expect(rows[1]!.text()).toContain("等待自动检索")
    expect(rows[1]!.text()).not.toContain("未检索到相关条款")
  })

  it("succeeded + found=false：才显示未检索到相关条款", async () => {
    const items = [makeItem({ id: "vi-rent", found: false, display_hint: "未检索到相关条款" })]
    const wrapper = await mountTab("processing", items, [makeJob("succeeded")])
    const text = wrapper.text()
    expect(text).toContain("自动检索：自动检索已完成")
    expect(text).toContain("未检索到相关条款")
    expect(text).not.toContain("等待自动检索")
    expect(text).not.toContain("正在检索合同内容")
  })

  it("succeeded + found=true：显示实际摘录与来源", async () => {
    const items = [
      makeItem({
        id: "vi-rent",
        found: true,
        excerpt: "月租金人民币肆仟伍佰元整（¥4500）",
        locator: { page: 2, char_start: 10, char_end: 40 },
        evidence: [{ role: "archive", label: "档案有效信息" }],
        display_hint: null,
      }),
    ]
    const wrapper = await mountTab("completed", items, [makeJob("succeeded")])
    const text = wrapper.text()
    expect(text).toContain("已找到相关条款")
    expect(text).toContain("月租金人民币肆仟伍佰元整（¥4500）")
    expect(text).toContain("来源：第 2 页 · 档案有效信息")
    expect(text).not.toContain("未检索到相关条款")
  })

  it("自动检索失败与人工完成并存：显示自动检索未完成且保留人工处置", async () => {
    const items = [
      makeItem({
        id: "vi-rent",
        disposition: "modified",
        manual_excerpt: "手填内容",
        display_hint: "未检索到相关条款",
      }),
    ]
    const wrapper = await mountTab("completed", items, [makeJob("failed")])
    const text = wrapper.text()
    expect(text).toContain("自动检索：自动检索未完成")
    expect(text).toContain("该任务已完成人工核对；自动检索未完成，你的处置结果不受影响。")
    expect(text).toContain("已修改")
    expect(text).toContain("手填摘录：手填内容")
    expect(text).not.toContain("未检索到相关条款")
  })
})
