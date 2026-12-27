import type { Message } from './types'

export const MAX_VISUAL_INDENT_DEPTH = 4
export const LONG_MESSAGE_CHAR_THRESHOLD = 520
export const LONG_MESSAGE_LINE_THRESHOLD = 9

export type DiscussionSortOrder = 'oldest' | 'newest'

export interface MessageTreeNode {
  message: Message
  children: MessageTreeNode[]
  /** Total count of descendant replies in this subtree (recursive). */
  descendantCount: number
  /** True when parent_message_id points outside the currently loaded message window. */
  parentMissing: boolean
  /** Latest created_at timestamp across this message and all its descendants. */
  latestActivityAt: number
  /** Deterministic tie-breaker message id achieving latestActivityAt. */
  latestActivityId: string
}

export function rawParentId(message: Message): string | null {
  const candidate =
    message.parent_message_id === undefined ? (message.reply_to ?? null) : message.parent_message_id
  return candidate && candidate !== message.id ? candidate : null
}

export function messageSnippet(body: string, maxLength = 90): string {
  const normalized = body.replace(/\s+/g, ' ').trim()
  if (normalized.length <= maxLength) return normalized
  return `${normalized.slice(0, maxLength - 1)}…`
}

export function countMessageLines(body: string): number {
  const normalized = body.replace(/\r\n/g, '\n').trimEnd()
  if (!normalized) return 0
  return normalized.split('\n').length
}

export function isLongMessageBody(body: string): boolean {
  const normalized = body.replace(/\r\n/g, '\n').trim()
  return (
    normalized.length > LONG_MESSAGE_CHAR_THRESHOLD ||
    countMessageLines(normalized) > LONG_MESSAGE_LINE_THRESHOLD
  )
}

export function sortMessagesChronological(
  messages: Message[],
  sortOrder: DiscussionSortOrder = 'oldest',
): Message[] {
  const sorted = [...messages].sort(
    (a, b) => a.created_at - b.created_at || a.id.localeCompare(b.id),
  )
  return sortOrder === 'newest' ? sorted.reverse() : sorted
}

/**
 * Order top-level thread roots while preserving chronological order inside every thread.
 * - `oldest`: roots ordered by root creation time ascending.
 * - `newest`: roots ordered by latest subtree activity descending so active threads bubble up.
 */
export function sortMessageTree(
  roots: MessageTreeNode[],
  sortOrder: DiscussionSortOrder = 'oldest',
): MessageTreeNode[] {
  if (roots.length <= 1) return [...roots]
  if (sortOrder === 'oldest') {
    return [...roots].sort(
      (a, b) =>
        a.message.created_at - b.message.created_at || a.message.id.localeCompare(b.message.id),
    )
  }
  return [...roots].sort(
    (a, b) =>
      b.latestActivityAt - a.latestActivityAt ||
      b.latestActivityId.localeCompare(a.latestActivityId) ||
      b.message.created_at - a.message.created_at ||
      b.message.id.localeCompare(a.message.id),
  )
}

/**
 * Group messages into chronological trees by parent_message_id (with fallback to legacy reply_to).
 * Handles orphaned / earlier-page parents gracefully at root level and guards against cycles.
 */
export function buildMessageTree(messages: Message[]): MessageTreeNode[] {
  if (!messages.length) return []
  const ordered = sortMessagesChronological(messages, 'oldest')
  const byId = new Map<string, Message>()
  for (const msg of ordered) byId.set(msg.id, msg)

  const resolvedParent = new Map<string, string | null>()
  for (const msg of ordered) {
    const raw = rawParentId(msg)
    if (!raw || !byId.has(raw)) {
      resolvedParent.set(msg.id, null)
      continue
    }
    const visited = new Set<string>([msg.id])
    let cursor: string | null = raw
    let hasCycle = false
    while (cursor && byId.has(cursor)) {
      if (visited.has(cursor)) {
        hasCycle = true
        break
      }
      visited.add(cursor)
      if (resolvedParent.has(cursor)) {
        cursor = resolvedParent.get(cursor) ?? null
      } else {
        const parentMsg = byId.get(cursor)
        cursor = parentMsg ? rawParentId(parentMsg) : null
      }
    }
    resolvedParent.set(msg.id, hasCycle ? null : raw)
  }

  const childrenByParent = new Map<string, Message[]>()
  const roots: Message[] = []
  for (const msg of ordered) {
    const parentId = resolvedParent.get(msg.id) ?? null
    if (!parentId) {
      roots.push(msg)
    } else {
      const existing = childrenByParent.get(parentId)
      if (existing) existing.push(msg)
      else childrenByParent.set(parentId, [msg])
    }
  }

  const buildNode = (message: Message, ancestors: Set<string>): MessageTreeNode => {
    const nextAncestors = new Set(ancestors)
    nextAncestors.add(message.id)
    const raw = rawParentId(message)
    const parentMissing = Boolean(raw && !byId.has(raw))
    const childMessages = (childrenByParent.get(message.id) ?? []).filter(
      (child) => !nextAncestors.has(child.id),
    )
    const children = childMessages.map((child) => buildNode(child, nextAncestors))
    const descendantCount = children.reduce((sum, child) => sum + 1 + child.descendantCount, 0)
    let latestActivityAt = message.created_at
    let latestActivityId = message.id
    for (const child of children) {
      if (
        child.latestActivityAt > latestActivityAt ||
        (child.latestActivityAt === latestActivityAt &&
          child.latestActivityId.localeCompare(latestActivityId) > 0)
      ) {
        latestActivityAt = child.latestActivityAt
        latestActivityId = child.latestActivityId
      }
    }
    return {
      message,
      children,
      descendantCount,
      parentMissing,
      latestActivityAt,
      latestActivityId,
    }
  }

  return roots.map((root) => buildNode(root, new Set()))
}
