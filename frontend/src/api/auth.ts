import { requestJson } from "./http"

export type CurrentUser = {
  id: string
  email: string
  display_name: string
  role: "user" | "admin"
  created_at: string
}

export function getCurrentUser(): Promise<CurrentUser> {
  return requestJson<CurrentUser>("/api/v1/auth/me")
}
