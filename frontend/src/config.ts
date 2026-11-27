function readApiBase(): string {
  const value = import.meta.env.VITE_API_BASE
  if (typeof value !== "string") {
    return ""
  }
  return value.trim().replace(/\/$/, "")
}

export const apiBase = readApiBase()
