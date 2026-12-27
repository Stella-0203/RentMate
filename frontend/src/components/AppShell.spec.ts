import { flushPromises, mount } from "@vue/test-utils"
import { createPinia, setActivePinia } from "pinia"
import { createMemoryHistory, createRouter } from "vue-router"
import { describe, expect, it } from "vitest"
import AppShell from "./AppShell.vue"
import { useAuthStore } from "../stores/auth"
import type { User, UserRole } from "../types/api"

const ElDropdownStub = {
  name: "ElDropdown",
  emits: ["command"],
  template: "<div><slot /><slot name='dropdown' /></div>",
}

const ElDropdownMenuStub = {
  name: "ElDropdownMenu",
  template: "<div><slot /></div>",
}

const ElDropdownItemStub = {
  name: "ElDropdownItem",
  props: {
    command: { type: [String, Number, Object], default: undefined },
    divided: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  template: "<div><slot /></div>",
}

function makeUser(role: UserRole): User {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    email: `${role}@example.com`,
    display_name: role === "admin" ? "Admin User" : "Normal User",
    role,
    created_at: "2026-12-07T00:00:00+08:00",
  }
}

async function mountShell(role: UserRole) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuthStore()
  auth.$patch({ user: makeUser(role) })

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: { template: "<div />" } },
      { path: "/plans", component: { template: "<div />" } },
      { path: "/admin", component: { template: "<div />" } },
    ],
  })
  await router.push("/plans")
  await router.isReady()

  const wrapper = mount(AppShell, {
    props: { title: "我的租房计划" },
    global: {
      plugins: [pinia, router],
      stubs: {
        PrivacyDialog: true,
        "el-dropdown": ElDropdownStub,
        "el-dropdown-menu": ElDropdownMenuStub,
        "el-dropdown-item": ElDropdownItemStub,
      },
    },
  })
  return { wrapper, router }
}

describe("AppShell admin entry", () => {
  it("shows the admin entry only for an admin", async () => {
    const { wrapper } = await mountShell("admin")
    expect(wrapper.text()).toContain("后台管理")
    expect(wrapper.find('[data-testid="admin-entry"]').exists()).toBe(true)
    expect(wrapper.text()).toContain("隐私说明")
    expect(wrapper.text()).toContain("退出登录")
  })

  it("does not show the admin entry for an ordinary user", async () => {
    const { wrapper } = await mountShell("user")
    expect(wrapper.text()).not.toContain("后台管理")
    expect(wrapper.find('[data-testid="admin-entry"]').exists()).toBe(false)
    expect(wrapper.text()).toContain("隐私说明")
    expect(wrapper.text()).toContain("退出登录")
  })

  it("shows the AI binding entry only for ordinary users", async () => {
    const normal = await mountShell("user")
    expect(normal.wrapper.find('[data-testid="ai-binding-entry"]').exists()).toBe(true)
    const admin = await mountShell("admin")
    expect(admin.wrapper.find('[data-testid="ai-binding-entry"]').exists()).toBe(false)
  })

  it("navigates to /admin when an admin chooses the entry", async () => {
    const { wrapper, router } = await mountShell("admin")
    const dropdown = wrapper.findComponent({ name: "ElDropdown" })
    expect(dropdown.exists()).toBe(true)
    dropdown.vm.$emit("command", "admin")
    await flushPromises()
    expect(router.currentRoute.value.path).toBe("/admin")
  })
})
