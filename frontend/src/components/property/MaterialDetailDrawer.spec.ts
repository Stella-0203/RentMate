import { mount } from "@vue/test-utils"
import { describe, expect, it } from "vitest"
import { defineComponent, h } from "vue"
import MaterialDetailDrawer from "./MaterialDetailDrawer.vue"
import type { Material } from "../../types/api"

const ElDrawerStub = defineComponent({
  name: "ElDrawer",
  props: { modelValue: Boolean },
  setup(props, { slots }) {
    return () => (props.modelValue ? h("div", { class: "drawer-stub" }, slots.default?.()) : null)
  },
})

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
    latest_job: {
      id: "job-1",
      task_type: "extract_material",
      status: "queued",
      attempt: 0,
      max_attempts: 3,
      target_type: "material",
      target_id: "m-1",
      replayed: false,
      authorized: false,
    },
    created_at: "2026-12-28T00:00:00+08:00",
    ...overrides,
  }
}

function mountDrawer(material: Material) {
  return mount(MaterialDetailDrawer, {
    props: { material, propertyName: "测试房源" },
    global: {
      stubs: {
        "el-drawer": ElDrawerStub,
        "el-button": true,
        MaterialContentPanel: true,
        MaterialClaimsPanel: true,
      },
    },
  })
}

describe("MaterialDetailDrawer 解析与智能识别分离展示", () => {
  it("文本已解析但任务未授权时，分别展示解析状态、等待授权与确认提示", () => {
    const wrapper = mountDrawer(makeMaterial())
    expect(wrapper.find('[data-testid="detail-parse-status"]').text()).toBe("已解析")
    expect(wrapper.find('[data-testid="detail-recognition-status"]').text()).toBe("等待授权")
    const hint = wrapper.find('[data-testid="detail-recognition-hint"]').text()
    expect(hint).toContain("尚未获得你的授权")
    expect(hint).toContain("确认后才会调用外部模型")
  })

  it("已授权等待时展示已授权等待识别，不误写成正在识别", () => {
    const material = makeMaterial()
    material.latest_job = { ...material.latest_job!, authorized: true }
    const wrapper = mountDrawer(material)
    expect(wrapper.find('[data-testid="detail-recognition-status"]').text()).toBe("已授权，等待识别")
    const hint = wrapper.find('[data-testid="detail-recognition-hint"]').text()
    expect(hint).toContain("已授权")
  })

  it("解析失败时不展示 parse_failed / INTERNAL_ERROR / 堆栈", () => {
    const wrapper = mountDrawer(
      makeMaterial({
        parse_status: "parse_failed",
        parse_error: "parse_failed",
        latest_job: null,
      }),
    )
    expect(wrapper.find('[data-testid="detail-parse-status"]').text()).toBe("解析失败")
    expect(wrapper.find('[data-testid="detail-parse-failure"]').text()).toBe(
      "文件解析失败，请检查文件内容或格式后重试。",
    )
    expect(wrapper.text()).not.toContain("parse_failed")
    expect(wrapper.text()).not.toContain("INTERNAL_ERROR")
  })

  it("图片仅保存：不展示等待识别或识别入口", () => {
    const wrapper = mountDrawer(
      makeMaterial({
        material_type: "image",
        mime_type: "image/jpeg",
        parse_status: "stored",
        latest_job: null,
      }),
    )
    expect(wrapper.find('[data-testid="detail-parse-status"]').text()).toBe("已保存（图片不解析）")
    expect(wrapper.find('[data-testid="detail-recognition-status"]').text()).toContain("不进行智能识别")
    expect(wrapper.text()).not.toContain("等待智能识别")
  })
})
