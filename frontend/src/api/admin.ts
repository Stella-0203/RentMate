import { requestJson } from "./http"

export type JobStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "needs_manual"
  | "cancelled"

export type JobTaskType =
  | "extract_material"
  | "extract_commitments"
  | "organize_observation"
  | "extract_contract_items"
  | "summarize_comparison"
  | "cleanup_material_file"
  | "suggest_issues"

export type AdminOverview = {
  plans: number
  properties: number
  materials: {
    pending: number
    failed: number
  }
  jobs: {
    queued: number
    running: number
    failed: number
    needs_manual: number
  }
}

export type AdminJobSummary = {
  id: string
  task_type: JobTaskType
  status: JobStatus
  target_type: string
  target_id: string
  attempt: number
  max_attempts: number
  error_code: string | null
  error_summary: string | null
  queued_at: string
  started_at: string | null
  finished_at: string | null
}

export type AdminJobPage = {
  items: AdminJobSummary[]
  page: number
  size: number
  total: number
}

export type AdminJobFilters = {
  status?: JobStatus | ""
  task_type?: JobTaskType | ""
  page?: number
  size?: number
}

export function getAdminOverview(): Promise<AdminOverview> {
  return requestJson<AdminOverview>("/api/v1/admin/overview")
}

export function getAdminJobs(filters: AdminJobFilters = {}): Promise<AdminJobPage> {
  const params = new URLSearchParams()
  if (filters.status) {
    params.set("status", filters.status)
  }
  if (filters.task_type) {
    params.set("task_type", filters.task_type)
  }
  params.set("page", String(filters.page ?? 1))
  params.set("size", String(filters.size ?? 20))
  return requestJson<AdminJobPage>(`/api/v1/admin/jobs?${params.toString()}`)
}
