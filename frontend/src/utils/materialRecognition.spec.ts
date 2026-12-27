import { describe, expect, it } from "vitest"
import {
  PARSE_FAILURE_FALLBACK_TEXT,
  PARSE_TIMEOUT_TEXT,
  RECOGNITION_QUEUED_EXPLANATION,
  RECOGNITION_UNAUTHORIZED_EXPLANATION,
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

  it("未授权 queued 任务显示等待授权且不轮询；确认授权后才显示已授权等待", () => {
    const unauthorized = makeMaterial({
      latest_job: makeJob({ status: "queued", authorized: false }),
    })
    const unauthorizedView = materialRecognition(unauthorized)
    expect(unauthorizedView?.kind).toBe("unauthorized")
    expect(unauthorizedView?.label).toBe("等待授权")
    expect(unauthorizedView?.hint).toBe(RECOGNITION_UNAUTHORIZED_EXPLANATION)
    expect(unauthorizedView?.hint).toContain("尚未获得你的授权")
    expect(unauthorizedView?.hint).not.toContain("Worker")
    expect(unauthorizedView?.hint).not.toContain("LLM_ENABLED")
    expect(unauthorizedView?.pollable).toBe(false)
    expect(shouldPollMaterialList([unauthorized])).toBe(false)
    expect(materialUploadFeedback(unauthorized)).toContain("尚未授权")

    const authorized = makeMaterial({
      latest_job: makeJob({
        status: "queued",
        authorized: true,
        authorization_generation: "gen-1",
      }),
    })
    const authorizedView = materialRecognition(authorized)
    expect(authorizedView?.kind).toBe("authorized_waiting")
    expect(authorizedView?.label).toBe("已授权，等待识别")
    expect(authorizedView?.hint).toBe(RECOGNITION_QUEUED_EXPLANATION)
    expect(authorizedView?.pollable).toBe(true)
    expect(shouldPollMaterialList([authorized])).toBe(true)
    expect(materialUploadFeedback(authorized)).toContain("已授权")
  })

  it("已授权但配置变化/未就绪时显示准确状态，不误报等待识别", () => {
    const job = makeJob({
      status: "queued",
      authorized: true,
      authorization_generation: "gen-old",
    })
    const baseStatus = {
      configured: true,
      enabled: true,
      provider: "deepseek",
      model: "deepseek-flash",
      key_configured: true,
      installation_id: "inst",
      bound: true,
      bound_to_current_user: true,
      bound_user: { display_name: "u", email: "u@example.com" },
      state: "ready" as const,
      config_generation: "gen-new",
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
    expect(materialRecognition(makeMaterial({ latest_job: job }), baseStatus)?.label).toBe(
      "授权已失效，需重新授权",
    )
    expect(
      materialRecognition(makeMaterial({ latest_job: job }), {
        ...baseStatus,
        config_generation: "gen-old",
        state: "disabled",
        enabled: false,
      })?.label,
    ).toBe("智能识别已关闭")
    expect(
      materialRecognition(makeMaterial({ latest_job: job }), {
        ...baseStatus,
        config_generation: "gen-old",
        state: "worker_unavailable",
      })?.label,
    ).toBe("识别服务不可用")
    expect(
      materialRecognition(makeMaterial({ latest_job: job }), {
        ...baseStatus,
        config_generation: "gen-old",
        state: "unauthorized",
      })?.label,
    ).toBe("当前账号未绑定智能识别")
    const mismatch = makeMaterial({
      latest_job: makeJob({
        status: "failed",
        error_code: "authorization_mismatch",
      }),
    })
    expect(materialRecognition(mismatch)?.hint).toContain("重新授权")
    const tooLarge = makeMaterial({
      latest_job: makeJob({ status: "failed", error_code: "input_too_large" }),
    })
    expect(materialRecognition(tooLarge)?.hint).toContain("长度限制")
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
