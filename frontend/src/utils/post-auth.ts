/**
 * Post-login navigation policy.
 *
 * `AuthPage` keeps the redirect validation here so both the rule and its tests
 * use the same implementation. A valid internal redirect always wins; when no
 * redirect is present, admins land on the admin console and every other role
 * keeps the existing `/plans` default.
 */

/** Accept only same-site absolute paths such as `/plans` or `/admin?tab=jobs`. */
export function sanitizeRedirectTarget(raw: unknown): string | null {
  const candidate = Array.isArray(raw) ? raw[0] : raw
  if (typeof candidate !== "string" || candidate === "") {
    return null
  }
  // Reject protocol-relative URLs and explicit schemes; the router only ever
  // receives a relative in-app path.
  if (!candidate.startsWith("/") || candidate.startsWith("//") || candidate.includes("://")) {
    return null
  }
  return candidate
}

/**
 * Choose the destination after a successful authentication.
 *
 * A sanitized redirect target takes precedence so a user who was sent to
 * `/auth?redirect=...` returns to the page they originally requested. Only
 * when there is no target does the role-specific default apply.
 */
export function resolvePostAuthPath(
  role: string | null | undefined,
  redirectTarget: string | null | undefined,
): string {
  if (typeof redirectTarget === "string" && redirectTarget !== "") {
    return redirectTarget
  }
  return role === "admin" ? "/admin" : "/plans"
}
