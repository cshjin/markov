/**
 * Narrow Electron permission policy for MarkovStudio's embedded workspace view:
 * allows ONLY sanitized clipboard writes originating strictly from the bound hub origin.
 */
export function allowEmbeddedPermission(
  permission: string,
  requestingUrl: string | undefined,
  pageUrl: string,
  allowedOrigin: string,
): boolean {
  if (permission !== "clipboard-sanitized-write") return false
  const candidate = requestingUrl || pageUrl
  if (!candidate) return false
  try {
    return new URL(candidate).origin === allowedOrigin
  } catch {
    return false
  }
}
