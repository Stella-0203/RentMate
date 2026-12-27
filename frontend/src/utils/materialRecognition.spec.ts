import { describe, expect, it } from "vitest"
import {
  PARSE_FAILURE_FALLBACK_TEXT,
  PARSE_TIMEOUT_TEXT,
  RECOGNITION_QUEUED_EXPLANATION,
  cardRecognition,
  materialRecognition,
  materialUploadFeedback,
  safeParseFailureText,
  shouldPollMaterialList,
} from "./materialRecognition"
import type { Job, Material } from "../types/api"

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

describe("materialRecognition", () => {
  it("图片仅保存：不进入等待识别、不提供轮询", () => {
    const material = makeMaterial({
      material_type: "image",
      mime_type: "image/png",
      parse_status: "stored",
      latest_job: null,
    })
    const view = materialRecognition(material)
    expect(view?.kind).toBe("stored")
    expect(view?.label).toContain("不进行智能识别")
    expect(view?.pollable).toBe(false)
    expect(cardRecognition(material)).toBeNull()
    expect(shouldPollMaterialList([material])).toBe(false)
    expect(materialUploadFeedback(material)).toContain("图片已保存（不解析）")
  })

  it("文本已解析但智能识别排队：分别保留解析状态与任务提示", () => {
    const material = makeMaterial({
      latest_job: makeJob({ status: "queued", queued_at: "2020-01-01T00:00:00+08:00" }),
    })
    const view = materialRecognition(material)
    expect(view?.kind).toBe("queued")
    expect(view?.label).toBe("等待智能识别")
    expect(view?.hint).toBe(RECOGNITION_QUEUED_EXPLANATION)
    expect(view?.hint).toContain("识别服务未运行时，任务将保留在队列中")
    expect(view?.hint).not.toContain("Worker")
    expect(view?.hint).not.toContain("LLM_ENABLED")
    expect(view?.pollable).toBe(true)
    expect(shouldPollMaterialList([material])).toBe(true)
    expect(materialUploadFeedback(material)).toContain("智能识别任务已进入等待队列")
  })

  it("识别任务成功、失败、取消、运行中与需人工分别展示准确提示", () => {
    expect(materialRecognition(makeMaterial({ latest_job: makeJob({ status: "succeeded" }) }))?.label).toBe(
      "识别完成，待查看",
    )
    expect(materialRecognition(makeMaterial({ latest_job: makeJob({ status: "running" }) }))?.label).toBe(
      "正在识别",
    )
    expect(materialRecognition(makeMaterial({ latest_job: makeJob({ status: "failed" }) }))?.label).toBe(
      "识别失败",
    )
    expect(materialRecognition(makeMaterial({ latest_job: makeJob({ status: "cancelled" }) }))?.label).toBe(
      "识别已取消",
    )
    expect(
      materialRecognition(makeMaterial({ latest_job: makeJob({ status: "needs_manual" }) }))?.label,
    ).toBe("识别需人工处理")
    expect(shouldPollMaterialList([makeMaterial({ latest_job: makeJob({ status: "failed" }) })])).toBe(
      false,
    )
    expect(
      shouldPollMaterialList([makeMaterial({ latest_job: makeJob({ status: "succeeded" }) })]),
    ).toBe(false)
  })

  it("非 extract_material 的 Job 不当作材料智能识别任务", () => {
    const contractMaterial = makeMaterial({
      origin: "contract",
      material_type: "word",
      mime_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      latest_job: makeJob({ task_type: "extract_contract_items", status: "needs_manual" }),
    })
    const view = materialRecognition(contractMaterial)
    expect(view?.kind).toBe("none")
    expect(view?.pollable).toBe(false)
    expect(shouldPollMaterialList([contractMaterial])).toBe(false)
  })

  it("解析失败提示转换：不展示 parse_failed / INTERNAL_ERROR / 堆栈或内部错误", () => {
    expect(safeParseFailureText("parse_failed")).toBe(PARSE_FAILURE_FALLBACK_TEXT)
    expect(safeParseFailureText("parse_timeout")).toBe(PARSE_TIMEOUT_TEXT)
    expect(safeParseFailureText("INTERNAL_ERROR")).toBe(PARSE_FAILURE_FALLBACK_TEXT)
    expect(safeParseFailureText("Traceback (most recent call last):\n  File \"parse.py\", line 3")).toBe(
      PARSE_FAILURE_FALLBACK_TEXT,
    )
    expect(safeParseFailureText("500 Internal Server Error: socket read failed")).toBe(
      PARSE_FAILURE_FALLBACK_TEXT,
    )
    expect(safeParseFailureText(null)).toBe(PARSE_FAILURE_FALLBACK_TEXT)
    // 已有安全可理解的中文业务提示可保留
    expect(safeParseFailureText("扫描版无文本层，需手动录入")).toBe("扫描版无文本层，需手动录入")

    const failed = makeMaterial({ parse_status: "parse_failed", parse_error: "parse_failed" })
    expect(materialUploadFeedback(failed)).toContain("解析失败")
    expect(materialUploadFeedback(failed)).not.toContain("parse_failed")
    const timeout = makeMaterial({ parse_status: "parse_failed", parse_error: "parse_timeout" })
    expect(materialUploadFeedback(timeout)).toContain("解析超时")
    expect(materialUploadFeedback(timeout)).not.toContain("parse_timeout")
  })
})
