import { flushPromises, mount } from "@vue/test-utils"
import { afterEach, describe, expect, it, vi } from "vitest"
import { defineComponent, h } from "vue"
import VerificationItemDrawer from "./VerificationItemDrawer.vue"
import type { VerificationItem } from "../../types/api"
import type { RetrievalKind } from "../../utils/verificationRetrieval"

const { apiRequestMock } = vi.hoisted(() => ({ apiRequestMock: vi.fn() }))
vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>()
  return { ...actual, apiRequest: apiRequestMock }
})

const ElDrawerStub = defineComponent({
  name: "ElDrawer",
  props: { modelValue: Boolean },
  setup(props, { slots }) {
    return () => (props.modelValue ? h("div", { class: "drawer-stub" }, slots.default?.()) : null)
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

async function mountDrawer(
  item: VerificationItem,
  retrievalKind: RetrievalKind,
  taskStatus: "processing" | "completed" | "closed" = "processing",
) {
  apiRequestMock.mockImplementation(async (request: { path: string }) => {
    if (request.path === `/verification-items/${item.id}`) {
      return { status: 200, body: item }
    }
    if (request.path === "/properties/p1/items") {
      return { status: 200, body: { items: [], page: 1, size: 100, total: 0 } }
    }
    throw new Error(`unexpected request ${request.path}`)
  })
  const wrapper = mount(VerificationItemDrawer, {
    props: { itemId: item.id, pid: "p1", taskStatus, retrievalKind },
    global: {
      stubs: {
        "el-drawer": ElDrawerStub,
        "el-button": true,
        "el-input": true,
        "el-select": true,
        "el-option": true,
        "el-alert": true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe("VerificationItemDrawer 自动检索状态一致性", () => {
  afterEach(() => {
    vi.clearAllMocks()
  })

  it("queued 时详情抽屉显示已授权等待自动检索，不显示未检索到相关条款", async () => {
    const wrapper = await mountDrawer(makeItem(), "queued")
    expect(wrapper.find('[data-testid="verification-item-retrieval-result"]').text()).toBe(
      "已授权，等待自动检索",
    )
    expect(wrapper.text()).toContain("自动检索已授权，等待自动检索完成后再查看合同摘录；你也可以手动填写。")
    expect(wrapper.text()).not.toContain("未检索到相关条款")
    expect(wrapper.text()).not.toContain("未检索到相关条款时不提供摘录。")
  })

  it("未授权 queued 时详情抽屉显示等待授权自动检索", async () => {
    const wrapper = await mountDrawer(makeItem(), "unauthorized")
    expect(wrapper.find('[data-testid="verification-item-retrieval-result"]').text()).toBe(
      "等待授权自动检索",
    )
    expect(wrapper.text()).toContain("自动检索尚未授权")
    expect(wrapper.text()).not.toContain("未检索到相关条款")
  })

  it("已完成任务只读抽屉空摘录不再提示手动填写", async () => {
    const wrapper = await mountDrawer(makeItem(), "queued", "completed")
    expect(wrapper.text()).toContain("等待自动检索完成后再查看")
    expect(wrapper.text()).not.toContain("手动填写")
    expect(wrapper.text()).not.toContain("你也可以手动填写")
  })

  it("succeeded + found=false 时详情抽屉与列表一致显示未检索到相关条款", async () => {
    const wrapper = await mountDrawer(makeItem(), "succeeded")
    expect(wrapper.find('[data-testid="verification-item-retrieval-result"]').text()).toBe(
      "未检索到相关条款",
    )
    expect(wrapper.text()).toContain("未检索到相关条款时不提供摘录。")
    expect(wrapper.text()).not.toContain("等待自动检索")
  })

  it("人工修改与自动检索排队并存：保留人工状态和手填摘录", async () => {
    const wrapper = await mountDrawer(
      makeItem({
        disposition: "modified",
        manual_excerpt: "手填合同条款",
        display_hint: "未检索到相关条款",
      }),
      "queued",
    )
    const text = wrapper.text()
    expect(text).toContain("已修改")
    expect(text).toContain("手填摘录：手填合同条款")
    expect(text).toContain("等待自动检索")
    expect(text).not.toContain("未检索到相关条款")
  })
})
