export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public requestId?: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/v1${path}`, {
      ...options,
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Markov-Client': 'web', ...options.headers },
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(
      0,
      'NETWORK_ERROR',
      'Cannot reach Markov. Check your connection and try again.',
    )
  }
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    throw new ApiError(
      response.status,
      data?.error?.code ?? 'REQUEST_FAILED',
      data?.error?.message ?? `Request failed (${response.status}).`,
      data?.error?.request_id,
    )
  }
  return data as T
}

export function post<T>(
  path: string,
  body: unknown = {},
  headers: Record<string, string> = {},
): Promise<T> {
  return api<T>(path, { method: 'POST', body: JSON.stringify(body), headers })
}

export function patch<T>(path: string, body: unknown, version?: number): Promise<T> {
  return api<T>(path, {
    method: 'PATCH',
    body: JSON.stringify(body),
    headers: version === undefined ? {} : { 'If-Match': String(version) },
  })
}

export function put<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, { method: 'PUT', body: JSON.stringify(body) })
}

export const idempotency = () => ({ 'Idempotency-Key': crypto.randomUUID() })

export function timeAgo(timestamp: number): string {
  const seconds = Math.max(0, Date.now() / 1000 - timestamp)
  if (seconds < 60) return 'just now'
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`
  if (seconds < 86400 * 7) return `${Math.floor(seconds / 86400)}d ago`
  return new Date(timestamp * 1000).toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
  })
}

export const fullDate = (timestamp: number) => new Date(timestamp * 1000).toLocaleString()
export const bytes = (size: number) =>
  size < 1024
    ? `${size} B`
    : size < 1024 ** 2
      ? `${(size / 1024).toFixed(1)} KB`
      : `${(size / 1024 ** 2).toFixed(1)} MB`

export function personName(id: string, people: { id: string; name: string }[]): string {
  return people.find((person) => person.id === id)?.name ?? 'Team member'
}

export function formatCommentLines(
  comment: { line_start?: number | null; line_end?: number | null } | null | undefined,
): string {
  if (!comment || comment.line_start == null) return ''
  if (comment.line_end == null || comment.line_end === comment.line_start) {
    return `L${comment.line_start}`
  }
  return `L${comment.line_start}–L${comment.line_end}`
}

export function splitArtifactLines(content: string | undefined): string[] {
  if (!content) return []
  return content.replace(/(?:\r\n|\r|\n)$/, '').split(/\r\n|\r|\n/)
}

export function applySectionReplacement(
  content: string,
  lineStart: number,
  lineEnd: number,
  replacement: string,
): string {
  const lines = splitArtifactLines(content)
  if (!lines.length || lineStart < 1 || lineEnd < lineStart || lineEnd > lines.length) {
    return content
  }
  const replacementLines = splitArtifactLines(replacement)
  const merged = [...lines.slice(0, lineStart - 1), ...replacementLines, ...lines.slice(lineEnd)]
  if (!merged.length) return ''
  const eol = content.includes('\r\n')
    ? '\r\n'
    : content.includes('\r') && !content.includes('\n')
      ? '\r'
      : '\n'
  const trailingMatch = /(?:\r\n|\r|\n)$/.exec(content)
  const trailing = trailingMatch ? trailingMatch[0] : ''
  return merged.join(eol) + trailing
}
