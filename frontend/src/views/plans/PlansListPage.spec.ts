import { flushPromises, mount } from "@vue/test-utils"
import { afterEach, describe, expect, it, vi } from "vitest"
import { defineComponent, h } from "vue"
import { createMemoryHistory, createRouter } from "vue-router"
import PlansListPage from "./PlansListPage.vue"
import type { Plan } from "../../types/api"

const { apiRequestMock } = vi.hoisted(() => ({ apiRequestMock: vi.fn() }))
vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>()
  return { ...actual, apiRequest: apiRequestMock }
})

const AppShellStub = defineComponent({
  name: "AppShell",
  setup(_, { slots }) {
    return () => h("div", { class: "shell-stub" }, [slots.default?.(), slots.actions?.()])
  },
})

const ElCardStub = defineComponent({
  name: "ElCard",
  emits: ["click"],
  setup(_, { slots, emit }) {
    return () => h("div", { class: "el-card-stub", onClick: () => emit("click") }, slots.default?.())
  },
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

function makePlan(overrides: Partial<Plan> = {}): Plan {
  return {
    id: "plan-own",
    name: "通勤租住",
    city: "上海",
    area: "徐汇",
    note: null,
    is_demo: false,
    requirement_count: 2,
    property_count: 1,
    created_at: "2026-12-28T00:00:00+08:00",
    updated_at: "2026-12-28T00:00:00+08:00",
    ...overrides,
  }
}

async function mountPage(items: Plan[], total = items.length) {
  apiRequestMock.mockResolvedValue({
    status: 200,
    body: { items, page: 1, size: 20, total },
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/plans", component: { template: "<div />" } },
      { path: "/plans/:planId", component: { template: "<div />" } },
    ],
  })
  await router.push("/plans")
  await router.isReady()
  const wrapper = mount(PlansListPage, {
    global: {
      plugins: [router],
      stubs: {
        AppShell: AppShellStub,
        "el-card": ElCardStub,
        "el-button": ElButtonStub,
        "el-dialog": true,
        "el-form": true,
        "el-form-item": true,
        "el-input": true,
        "el-pagination": true,
        "el-alert": true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe("PlansListPage 演示计划分区", () => {
  afterEach(() => {
    vi.clearAllMocks()
  })

  it("普通用户只有自有计划时隐藏空演示分区与空提示", async () => {
    const wrapper = await mountPage([makePlan()])
    expect(wrapper.text()).toContain("通勤租住")
    expect(wrapper.find('[data-testid="own-plans-section"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="demo-plans-section"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain("演示计划")
    expect(wrapper.text()).not.toContain("当前页暂无演示计划")
  })

  it("已有真实演示计划时仍按既有规则展示", async () => {
    const wrapper = await mountPage([
      makePlan(),
      makePlan({ id: "plan-demo", name: "春季实习租房（演示）", is_demo: true }),
    ])
    expect(wrapper.text()).toContain("通勤租住")
    expect(wrapper.text()).toContain("演示计划")
    expect(wrapper.text()).toContain("春季实习租房（演示）")
    expect(wrapper.find('[data-testid="demo-plans-section"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="demo-plans-section"]').text()).toContain("演示")
  })

  it("新用户无任何计划时保留空状态引导且不出现演示分区", async () => {
    const wrapper = await mountPage([], 0)
    expect(wrapper.text()).toContain("还没有租房计划")
    expect(wrapper.text()).toContain("新建计划")
    expect(wrapper.find('[data-testid="demo-plans-section"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain("演示计划")
  })
})
