import type { Message } from './types'

export const MAX_VISUAL_INDENT_DEPTH = 4

export interface MessageTreeNode {
  message: Message
  children: MessageTreeNode[]
  /** Total count of descendant replies in this subtree (recursive). */
  descendantCount: number
  /** True when parent_message_id points outside the currently loaded message window. */
  parentMissing: boolean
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

/**
 * Group messages into chronological trees by parent_message_id (with fallback to legacy reply_to).
 * Handles orphaned / earlier-page parents gracefully at root level and guards against cycles.
 */
export function buildMessageTree(messages: Message[]): MessageTreeNode[] {
  if (!messages.length) return []
  const ordered = [...messages].sort(
    (a, b) => a.created_at - b.created_at || a.id.localeCompare(b.id),
  )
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
    return { message, children, descendantCount, parentMissing }
  }

  return roots.map((root) => buildNode(root, new Set()))
}
