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
 * Handles orphaned / earlier-page parents gracefully at root level, guards against cycles, and
 * uses strictly iterative traversal so deep chains (2,500+ messages) never overflow the call stack.
 */
export function buildMessageTree(messages: Message[]): MessageTreeNode[] {
  if (!messages.length) return []
  const ordered = sortMessagesChronological(messages, 'oldest')
  const byId = new Map<string, Message>()
  for (const msg of ordered) byId.set(msg.id, msg)

  const resolvedParent = new Map<string, string | null>()
  // Maps a node id to its confirmed root id when every edge from it to the root is already resolved.
  const resolvedRoot = new Map<string, string>()

  for (const msg of ordered) {
    const raw = rawParentId(msg)
    if (!raw || !byId.has(raw)) {
      resolvedParent.set(msg.id, null)
      resolvedRoot.set(msg.id, msg.id)
      continue
    }
    const visited = new Set<string>([msg.id])
    let cursor: string | null = raw
    let hasCycle = false
    while (cursor && byId.has(cursor)) {
      if (resolvedRoot.has(cursor)) {
        break
      }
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
    const parentId = hasCycle ? null : raw
    resolvedParent.set(msg.id, parentId)
    if (parentId === null) {
      resolvedRoot.set(msg.id, msg.id)
    } else if (resolvedRoot.has(parentId)) {
      resolvedRoot.set(msg.id, resolvedRoot.get(parentId)!)
    }
  }

  const nodeById = new Map<string, MessageTreeNode>()
  for (const msg of ordered) {
    const raw = rawParentId(msg)
    nodeById.set(msg.id, {
      message: msg,
      children: [],
      descendantCount: 0,
      parentMissing: Boolean(raw && !byId.has(raw)),
      latestActivityAt: msg.created_at,
      latestActivityId: msg.id,
    })
  }

  const rootNodes: MessageTreeNode[] = []
  for (const msg of ordered) {
    const node = nodeById.get(msg.id)!
    const parentId = resolvedParent.get(msg.id) ?? null
    if (!parentId) {
      rootNodes.push(node)
    } else {
      nodeById.get(parentId)!.children.push(node)
    }
  }

  // Iterative postorder aggregation of descendantCount, latestActivityAt, and latestActivityId.
  const traversalOrder: MessageTreeNode[] = []
  const stack: MessageTreeNode[] = [...rootNodes]
  while (stack.length > 0) {
    const current = stack.pop()!
    traversalOrder.push(current)
    for (const child of current.children) {
      stack.push(child)
    }
  }
  for (let i = traversalOrder.length - 1; i >= 0; i -= 1) {
    const node = traversalOrder[i]
    let descendantCount = 0
    let latestActivityAt = node.message.created_at
    let latestActivityId = node.message.id
    for (const child of node.children) {
      descendantCount += 1 + child.descendantCount
      if (
        child.latestActivityAt > latestActivityAt ||
        (child.latestActivityAt === latestActivityAt &&
          child.latestActivityId.localeCompare(latestActivityId) > 0)
      ) {
        latestActivityAt = child.latestActivityAt
        latestActivityId = child.latestActivityId
      }
    }
    node.descendantCount = descendantCount
    node.latestActivityAt = latestActivityAt
    node.latestActivityId = latestActivityId
  }

  return rootNodes
}
