import { flushPromises, mount } from "@vue/test-utils"
import { createPinia, setActivePinia } from "pinia"
import { afterEach, describe, expect, it, vi } from "vitest"
import { defineComponent, h } from "vue"
import { createMemoryHistory, createRouter } from "vue-router"
import AdminPage from "./AdminPage.vue"
import { useAuthStore } from "../../stores/auth"
import type { AdminJobPage, AdminJobSummary, AdminOverview, JobStatus } from "../../types/api"

const { apiRequestMock } = vi.hoisted(() => ({ apiRequestMock: vi.fn() }))
vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>()
  return { ...actual, apiRequest: apiRequestMock }
})
vi.mock("../../config", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../config")>()
  return { ...actual, useMock: false }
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

const ElSelectStub = defineComponent({
  name: "ElSelect",
  props: { modelValue: { type: String, default: "" } },
  emits: ["update:modelValue", "change"],
  setup(props, { slots, emit }) {
    return () =>
      h(
        "select",
        {
          value: props.modelValue,
          onChange: (event: Event) => {
            const value = (event.target as HTMLSelectElement).value
            emit("update:modelValue", value)
            emit("change", value)
          },
        },
        slots.default?.(),
      )
  },
})

const ElOptionStub = defineComponent({
  name: "ElOption",
  props: { value: { type: String, default: "" }, label: { type: String, default: "" } },
  setup(props) {
    return () => h("option", { value: props.value }, props.label)
  },
})

const overviewResponse: AdminOverview = {
  plans: 1,
  properties: 2,
  materials: { pending: 0, failed: 0 },
  jobs: { queued: 1, running: 0, failed: 0, needs_manual: 0 },
}

function makeJobSummary(index: number, status: JobStatus = "queued"): AdminJobSummary {
  return {
    id: `job-${String(index).padStart(3, "0")}`,
    task_type: "extract_material",
    status,
    target_type: "material",
    target_id: `target-${String(index).padStart(3, "0")}`,
    attempt: 0,
    max_attempts: 3,
    error_code: null,
    error_summary: null,
    queued_at: "2026-12-28T00:00:00+08:00",
    started_at: null,
    finished_at: null,
  }
}

function pageResponse(
  items: AdminJobSummary[],
  page: number,
  size: number,
  total: number,
): { status: number; body: AdminJobPage } {
  return { status: 200, body: { items, page, size, total } }
}

async function mountAdmin() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuthStore()
  auth.$patch({
    user: {
      id: "00000000-0000-0000-0000-000000000001",
      email: "admin@example.com",
      display_name: "管理员",
      role: "admin",
      created_at: "2026-12-28T00:00:00+08:00",
    },
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/admin", component: { template: "<div />" } },
      { path: "/auth", component: { template: "<div />" } },
    ],
  })
  await router.push("/admin")
  await router.isReady()
  const wrapper = mount(AdminPage, {
    global: {
      plugins: [pinia, router],
      stubs: {
        "el-button": ElButtonStub,
        "el-select": ElSelectStub,
        "el-option": ElOptionStub,
        DemoResetDialog: true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

function jobsTabButton(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAll("button.admin-tab").find((button) => button.text() === "任务监控")!
}

describe("AdminPage 任务分页（只读）", () => {
  afterEach(() => {
    vi.clearAllMocks()
  })

  it("默认每页 20 条、只请求当前页、展示总数与上一页/下一页", async () => {
    const jobRequests: Record<string, string>[] = []
    apiRequestMock.mockImplementation(async (request: { path: string; query?: Record<string, string> }) => {
      if (request.path === "/admin/overview") {
        return { status: 200, body: overviewResponse }
      }
      if (request.path === "/admin/jobs") {
        const query = request.query ?? {}
        jobRequests.push(query)
        const page = Number(query.page ?? "1")
        if (page === 1) {
          return pageResponse(
            Array.from({ length: 20 }, (_, index) => makeJobSummary(index + 1)),
            1,
            20,
            45,
          )
        }
        if (page === 2) {
          return pageResponse(
            Array.from({ length: 20 }, (_, index) => makeJobSummary(index + 21)),
            2,
            20,
            45,
          )
        }
        return pageResponse(
          Array.from({ length: 5 }, (_, index) => makeJobSummary(index + 41)),
          3,
          20,
          45,
        )
      }
      throw new Error(`unexpected request ${request.path}`)
    })

    const wrapper = await mountAdmin()
    await jobsTabButton(wrapper).trigger("click")
    await flushPromises()

    expect(jobRequests).toHaveLength(1)
    expect(jobRequests[0]).toEqual({ page: "1", size: "20" })
    expect(wrapper.findAll(".job-item")).toHaveLength(20)
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 1 / 3 页 · 共 45 条")

    const buttonByText = (text: string) =>
      wrapper.findAll("button").find((button) => button.text() === text)!
    expect(buttonByText("上一页").attributes("disabled")).toBeDefined()
    expect(buttonByText("下一页").attributes("disabled")).toBeUndefined()

    await buttonByText("下一页").trigger("click")
    await flushPromises()
    expect(jobRequests[jobRequests.length - 1]).toEqual({ page: "2", size: "20" })
    expect(wrapper.findAll(".job-item")).toHaveLength(20)
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 2 / 3 页 · 共 45 条")
    expect(buttonByText("上一页").attributes("disabled")).toBeUndefined()

    await buttonByText("下一页").trigger("click")
    await flushPromises()
    expect(wrapper.findAll(".job-item")).toHaveLength(5)
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 3 / 3 页 · 共 45 条")
    expect(buttonByText("下一页").attributes("disabled")).toBeDefined()
  })

  it("改变状态筛选时回到第一页，并正确展示空结果", async () => {
    const jobRequests: Record<string, string>[] = []
    apiRequestMock.mockImplementation(async (request: { path: string; query?: Record<string, string> }) => {
      if (request.path === "/admin/overview") {
        return { status: 200, body: overviewResponse }
      }
      if (request.path === "/admin/jobs") {
        const query = request.query ?? {}
        jobRequests.push(query)
        if (query.status === "failed") {
          return pageResponse([], 1, 20, 0)
        }
        const page = Number(query.page ?? "1")
        return pageResponse(
          Array.from({ length: 20 }, (_, index) => makeJobSummary(page * 100 + index)),
          page,
          20,
          45,
        )
      }
      throw new Error(`unexpected request ${request.path}`)
    })

    const wrapper = await mountAdmin()
    await jobsTabButton(wrapper).trigger("click")
    await flushPromises()
    const nextButton = wrapper.findAll("button").find((button) => button.text() === "下一页")!
    await nextButton.trigger("click")
    await flushPromises()
    expect(jobRequests[jobRequests.length - 1]?.page).toBe("2")

    const select = wrapper.find("select")
    await select.setValue("failed")
    await flushPromises()
    expect(jobRequests[jobRequests.length - 1]).toEqual({
      page: "1",
      size: "20",
      status: "failed",
    })
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 1 / 1 页 · 共 0 条")
    expect(wrapper.text()).toContain("暂无符合条件的任务")
    expect(wrapper.findAll("button").find((button) => button.text() === "上一页")!.attributes("disabled")).toBeDefined()
    expect(wrapper.findAll("button").find((button) => button.text() === "下一页")!.attributes("disabled")).toBeDefined()
  })

  it("刷新后页码失效时自动回退到最后一个有效页", async () => {
    const jobRequests: Record<string, string>[] = []
    let jobsCall = 0
    apiRequestMock.mockImplementation(async (request: { path: string; query?: Record<string, string> }) => {
      if (request.path === "/admin/overview") {
        return { status: 200, body: overviewResponse }
      }
      if (request.path === "/admin/jobs") {
        const query = request.query ?? {}
        jobRequests.push(query)
        jobsCall += 1
        const page = Number(query.page ?? "1")
        if (jobsCall === 1) {
          return pageResponse(Array.from({ length: 20 }, (_, index) => makeJobSummary(index + 1)), 1, 20, 45)
        }
        if (jobsCall === 2) {
          return pageResponse(Array.from({ length: 20 }, (_, index) => makeJobSummary(index + 21)), 2, 20, 45)
        }
        if (jobsCall === 3) {
          // 刷新第 2 页后数据只剩 20 条：该页已失效
          return pageResponse([], 2, 20, 20)
        }
        return pageResponse(
          Array.from({ length: 20 }, (_, index) => makeJobSummary(index + 1)),
          page,
          20,
          20,
        )
      }
      throw new Error(`unexpected request ${request.path}`)
    })

    const wrapper = await mountAdmin()
    await jobsTabButton(wrapper).trigger("click")
    await flushPromises()
    const nextButton = wrapper.findAll("button").find((button) => button.text() === "下一页")!
    await nextButton.trigger("click")
    await flushPromises()
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 2 / 3 页 · 共 45 条")

    const refreshButton = wrapper.findAll("button").find((button) => button.text() === "刷新")!
    await refreshButton.trigger("click")
    await flushPromises()

    expect(jobRequests.map((query) => query.page)).toEqual(["1", "2", "2", "1"])
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 1 / 1 页 · 共 20 条")
    expect(wrapper.findAll(".job-item")).toHaveLength(20)
  })

  it("并发筛选请求乱序返回时，旧响应不会覆盖新结果", async () => {
    const jobRequests: Record<string, string>[] = []
    const pendingResolvers: Array<(value: { status: number; body: AdminJobPage }) => void> = []
    let jobsCall = 0
    apiRequestMock.mockImplementation((request: { path: string; query?: Record<string, string> }) => {
      if (request.path === "/admin/overview") {
        return Promise.resolve({ status: 200, body: overviewResponse })
      }
      if (request.path === "/admin/jobs") {
        const query = request.query ?? {}
        jobRequests.push(query)
        jobsCall += 1
        return new Promise<{ status: number; body: AdminJobPage }>((resolve) => {
          pendingResolvers.push(resolve)
        })
      }
      return Promise.reject(new Error(`unexpected request ${request.path}`))
    })

    const wrapper = await mountAdmin()
    await jobsTabButton(wrapper).trigger("click")
    await flushPromises()
    expect(jobRequests).toHaveLength(1)
    expect(jobsCall).toBe(1)

    const select = wrapper.find("select")
    await select.setValue("failed")
    await flushPromises()
    expect(jobRequests).toHaveLength(2)
    expect(jobRequests[1]).toEqual({ page: "1", size: "20", status: "failed" })

    pendingResolvers[1]?.(pageResponse([makeJobSummary(99, "failed")], 1, 20, 1))
    await flushPromises()
    expect(wrapper.text()).toContain("已失败")
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 1 / 1 页 · 共 1 条")

    // 更早的“全部状态”响应迟到：必须被忽略
    pendingResolvers[0]?.(
      pageResponse(
        Array.from({ length: 20 }, (_, index) => makeJobSummary(index + 1, "queued")),
        1,
        20,
        45,
      ),
    )
    await flushPromises()
    expect(wrapper.find('[data-testid="admin-jobs-page-info"]').text()).toBe("第 1 / 1 页 · 共 1 条")
    expect(wrapper.text()).toContain("已失败")
    expect(wrapper.text()).not.toContain("共 45 条")
  })
})
