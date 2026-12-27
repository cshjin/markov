import { useEffect, useId, useMemo, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  ArrowDown,
  ArrowDownWideNarrow,
  ArrowRight,
  ArrowUp,
  ArrowUpNarrowWide,
  AtSign,
  Bot,
  ChevronDown,
  ChevronUp,
  ChevronsDownUp,
  ChevronsUpDown,
  CornerDownRight,
  FileText,
  GitBranch,
  GitCommitHorizontal,
  List,
  MessageSquare,
  Paperclip,
  Plus,
  Reply,
  Send,
  ShieldCheck,
  Sparkles,
  Users,
  X,
} from 'lucide-react'
import { api, idempotency, post, timeAgo } from './api'
import {
  deriveRequestTitle,
  findMentionedAgents,
  findPostedMessageAgents,
  resolveAgentRequestRoute,
} from './agents'
import { Avatar, Badge, Button, Empty, Markdown, Status } from './components'
import { useApp } from './context'
import { useAction } from './hooks'
import {
  buildMessageTree,
  countMessageLines,
  isLongMessageBody,
  LONG_MESSAGE_LINE_THRESHOLD,
  MAX_VISUAL_INDENT_DEPTH,
  messageSnippet,
  rawParentId,
  sortMessagesChronological,
  sortMessageTree,
  type DiscussionSortOrder,
  type MessageTreeNode,
} from './messageTree'
import type { Agent, Checkpoint, Message, Principal, ProjectState, WorkspaceState } from './types'

type PageSizeOption = 10 | 25 | 50 | 'all'
const SERVER_INITIAL_MESSAGE_WINDOW = 300
const SERVER_OLDER_BATCH_LIMIT = 100

export function Discussion({
  state,
  checkpoint,
  clearSeq = 0,
  replyTo,
  onReplyChange,
  onTask,
  onArtifact,
  onAdvanced,
  onPromoteMessage,
  onOpenMessage,
}: {
  state: WorkspaceState
  checkpoint?: Checkpoint
  clearSeq?: number
  replyTo: Message | null
  onReplyChange: (message: Message | null) => void
  onTask: (id: string) => void
  onArtifact: (id: string) => void
  onAdvanced: (draft?: {
    targetId?: string
    title?: string
    body?: string
    kind?: string
    fromComposer?: boolean
    parentMessageId?: string
  }) => void
  onPromoteMessage?: (message: Message, agent: Principal, kind: 'analysis' | 'experiment') => void
  onOpenMessage?: (id: string) => void
}) {
  const [viewMode, setViewMode] = useState<'threaded' | 'chronological'>('threaded')
  const [sortOrder, setSortOrder] = useState<DiscussionSortOrder>('oldest')
  const [pageSize, setPageSize] = useState<PageSizeOption>(10)
  const [visibleCount, setVisibleCount] = useState<number>(10)
  const [folded, setFolded] = useState<Set<string>>(() => new Set())
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set())
  const [expandedBodies, setExpandedBodies] = useState<Set<string>>(() => new Set())
  const [olderMessages, setOlderMessages] = useState<Message[]>([])
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [olderExhausted, setOlderExhausted] = useState(false)
  const [olderError, setOlderError] = useState<string | null>(null)
  const [mode, setMode] = useState<'message' | 'agent' | 'human'>('message')
  const [body, setBody] = useState('')
  const [selectedTarget, setSelectedTarget] = useState<{ id: string; handle: string } | null>(null)
  const [mentionQuery, setMentionQuery] = useState<string | null>(null)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [staged, setStaged] = useState<{ id: string; filename: string; size: number }[]>([])
  const [uploading, setUploading] = useState(false)
  const [drafting, setDrafting] = useState(false)
  const [draft, setDraft] = useState<{
    title: string
    body: string
    kind: string
    target_kind: 'agent' | 'human'
    acceptance_criteria: string[]
    rationale: string
  } | null>(null)
  const [draftError, setDraftError] = useState<string | null>(null)

  const { project: projectCtx } = useApp()
  const queryClient = useQueryClient()
  const cachedProjects = queryClient.getQueriesData<ProjectState>({ queryKey: ['project'] })
  const project =
    cachedProjects
      .map(([, data]) => data)
      .find((data) => data?.project.id === state.workspace.project_id) ??
    (projectCtx?.project.id === state.workspace.project_id ? projectCtx : undefined)
  const agentsLoading = !project
  const projectAgents = project?.agents ?? []
  const isArchived = state.workspace.status === 'archived'
  const hasCheckpoint = Boolean(checkpoint)

  const topRef = useRef<HTMLDivElement>(null)
  const textarea = useRef<HTMLTextAreaElement>(null)
  const composerRef = useRef<HTMLFormElement>(null)
  const idempotencyKey = useRef(idempotency())
  const bottom = useRef<HTMLDivElement>(null)
  const lastClearSeq = useRef(clearSeq)
  const totalItemsRef = useRef(0)

  const allMessages = useMemo(() => {
    if (!olderMessages.length) return state.messages
    const byId = new Map<string, Message>()
    for (const msg of olderMessages) byId.set(msg.id, msg)
    for (const msg of state.messages) byId.set(msg.id, msg)
    return Array.from(byId.values())
  }, [olderMessages, state.messages])

  const baseTree = useMemo(() => buildMessageTree(allMessages), [allMessages])
  const sortedTree = useMemo(() => sortMessageTree(baseTree, sortOrder), [baseTree, sortOrder])
  const orderedMessages = useMemo(
    () => sortMessagesChronological(allMessages, sortOrder),
    [allMessages, sortOrder],
  )
  const messagesById = useMemo(
    () => new Map(allMessages.map((message) => [message.id, message])),
    [allMessages],
  )

  const totalItems = viewMode === 'threaded' ? sortedTree.length : orderedMessages.length
  totalItemsRef.current = totalItems

  const effectiveLimit = pageSize === 'all' ? totalItems : Math.min(visibleCount, totalItems)
  const visibleTree = useMemo(
    () => (viewMode === 'threaded' ? sortedTree.slice(0, effectiveLimit) : []),
    [viewMode, sortedTree, effectiveLimit],
  )
  const visibleChronological = useMemo(
    () => (viewMode === 'chronological' ? orderedMessages.slice(0, effectiveLimit) : []),
    [viewMode, orderedMessages, effectiveLimit],
  )
  const visibleItemCount =
    viewMode === 'threaded' ? visibleTree.length : visibleChronological.length
  const hasMoreLocal = totalItems > visibleItemCount
  const pageStep = pageSize === 'all' ? 10 : pageSize
  const itemNoun =
    viewMode === 'threaded'
      ? totalItems === 1
        ? 'conversation'
        : 'conversations'
      : totalItems === 1
        ? 'message'
        : 'messages'
  const canLoadOlderServerMessages =
    state.messages.length >= SERVER_INITIAL_MESSAGE_WINDOW && !olderExhausted

  const foldableIds = useMemo(
    () =>
      viewMode === 'threaded'
        ? sortedTree.map((node) => node.message.id)
        : orderedMessages.map((message) => message.id),
    [viewMode, sortedTree, orderedMessages],
  )
  const allFolded =
    foldableIds.length > 0 && foldableIds.every((messageId) => folded.has(messageId))
  const hasAnyFoldedOrCollapsed = folded.size > 0 || collapsed.size > 0

  // Clear originating composer draft only after a confirmed NewRequestModal submission.
  useEffect(() => {
    if (clearSeq !== lastClearSeq.current) {
      lastClearSeq.current = clearSeq
      setBody('')
      setStaged([])
      setMentionQuery(null)
      setDraft(null)
      idempotencyKey.current = idempotency()
      if (sortOrder === 'oldest' && pageSize !== 'all') {
        setVisibleCount((current) => Math.max(current, totalItemsRef.current + 1))
      }
    }
  }, [clearSeq, sortOrder, pageSize])

  const toggleFold = (messageId: string) => {
    setFolded((current) => {
      const next = new Set(current)
      if (next.has(messageId)) next.delete(messageId)
      else next.add(messageId)
      return next
    })
  }

  const foldAll = () => {
    setFolded(new Set(foldableIds))
  }

  const expandAll = () => {
    setFolded(new Set())
    setCollapsed(new Set())
  }

  const toggleCollapse = (messageId: string) => {
    setCollapsed((current) => {
      const next = new Set(current)
      if (next.has(messageId)) next.delete(messageId)
      else next.add(messageId)
      return next
    })
  }

  const toggleBodyExpand = (messageId: string) => {
    setExpandedBodies((current) => {
      const next = new Set(current)
      if (next.has(messageId)) next.delete(messageId)
      else next.add(messageId)
      return next
    })
  }

  const loadOlderMessages = async () => {
    if (loadingOlder || !allMessages.length) return
    const oldest = allMessages.reduce((acc, msg) =>
      msg.created_at < acc.created_at ||
      (msg.created_at === acc.created_at && msg.id.localeCompare(acc.id) < 0)
        ? msg
        : acc,
    )
    setLoadingOlder(true)
    setOlderError(null)
    try {
      const batch = await api<Message[]>(
        `/workspaces/${state.workspace.id}/messages?before=${encodeURIComponent(String(oldest.created_at))}&before_id=${encodeURIComponent(oldest.id)}&limit=${SERVER_OLDER_BATCH_LIMIT}`,
      )
      if (!batch.length) {
        setOlderExhausted(true)
      } else {
        setOlderMessages((current) => {
          const seen = new Set(current.map((item) => item.id))
          const fresh = batch.filter((item) => !seen.has(item.id))
          return [...fresh, ...current]
        })
        if (batch.length < SERVER_OLDER_BATCH_LIMIT) {
          setOlderExhausted(true)
        }
      }
    } catch (error) {
      setOlderError(error instanceof Error ? error.message : 'Could not load older messages.')
    } finally {
      setLoadingOlder(false)
    }
  }

  const handleReply = (message: Message) => {
    onReplyChange(message)
    window.setTimeout(() => {
      composerRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
      textarea.current?.focus()
    }, 0)
  }

  const getEligibleTargets = (forMode: 'agent' | 'human') =>
    state.principals.filter((p) => {
      if (p.kind !== forMode || p.paused) return false
      if (forMode !== 'agent') return true
      if (agentsLoading) return true
      const matched = projectAgents.find((agent) => agent.id === p.id)
      const route = resolveAgentRequestRoute(p, matched, {
        agentsLoading: false,
        hasCheckpoint: true,
        isArchived: false,
      })
      return route.eligible && route.route === 'inline_analysis'
    })

  const targets = mode === 'message' ? [] : getEligibleTargets(mode)
  const hasExplicitTarget = selectedTarget !== null
  const selectedValid = hasExplicitTarget && targets.some((p) => p.id === selectedTarget.id)
  // Never silently redirect work to another recipient when the selected participant becomes unavailable.
  const targetInvalidated = mode !== 'message' && hasExplicitTarget && !selectedValid
  const effectiveTarget =
    mode === 'message'
      ? ''
      : hasExplicitTarget
        ? selectedValid
          ? selectedTarget.id
          : ''
        : (targets[0]?.id ?? '')

  const mentionedAgents =
    mode === 'message' && !isArchived ? findMentionedAgents(body, state.principals) : []

  const mentionOptions =
    mentionQuery === null
      ? []
      : state.principals.filter((p) => p.handle.includes(mentionQuery.toLowerCase())).slice(0, 6)

  const selectMode = (nextMode: 'message' | 'agent' | 'human') => {
    setMode(nextMode)
    if (nextMode === 'message') {
      setSelectedTarget(null)
      return
    }
    const nextTargets = getEligibleTargets(nextMode)
    setSelectedTarget(
      nextTargets[0] ? { id: nextTargets[0].id, handle: nextTargets[0].handle } : null,
    )
  }

  const requestDraft = async () => {
    if (isArchived) return
    setDrafting(true)
    setDraftError(null)
    setDraft(null)
    try {
      const response = await fetch(`/v1/workspaces/${state.workspace.id}/request-draft`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-Markov-Client': 'web', 'Content-Type': 'application/json' },
        body: JSON.stringify({ checkpoint_id: checkpoint?.id ?? null }),
      })
      const payload = await response.json().catch(() => null)
      if (!response.ok) {
        throw new Error(payload?.error?.message ?? `Draft failed (${response.status})`)
      }
      setDraft(payload)
    } catch (error) {
      setDraftError(error instanceof Error ? error.message : 'Could not draft a request.')
    } finally {
      setDrafting(false)
    }
  }

  const attach = async (files: FileList | null) => {
    if (!files?.length || isArchived) return
    setUploading(true)
    try {
      for (const file of Array.from(files).slice(0, 8 - staged.length)) {
        const form = new FormData()
        form.append('file', file)
        const response = await fetch(`/v1/workspaces/${state.workspace.id}/attachments`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'X-Markov-Client': 'web' },
          body: form,
        })
        if (!response.ok) {
          const payload = await response.json().catch(() => null)
          throw new Error(payload?.error?.message ?? `Upload failed (${response.status})`)
        }
        const attachment = (await response.json()) as { id: string; filename: string; size: number }
        setStaged((current) => [...current, attachment])
      }
    } catch (error) {
      window.alert(error instanceof Error ? error.message : 'Upload failed')
    } finally {
      setUploading(false)
    }
  }

  const canSubmit =
    !isArchived &&
    Boolean(body.trim()) &&
    (mode === 'message' ||
      (hasCheckpoint &&
        Boolean(effectiveTarget) &&
        !targetInvalidated &&
        (mode !== 'agent' || !agentsLoading)))

  const send = useAction(
    async () => {
      if (isArchived) throw new Error('This exploration is archived.')
      const parentId = replyTo?.id
      if (mode === 'message')
        return post(
          `/workspaces/${state.workspace.id}/messages`,
          {
            body,
            checkpoint_id: checkpoint?.id ?? null,
            attachment_ids: staged.map((item) => item.id),
            ...(parentId ? { parent_message_id: parentId } : {}),
          },
          idempotencyKey.current,
        )
      if (!effectiveTarget || targetInvalidated) {
        throw new Error('Choose an available recipient before sending this request.')
      }
      return post(
        `/workspaces/${state.workspace.id}/requests`,
        {
          title: deriveRequestTitle(body),
          body,
          checkpoint_id: checkpoint?.id,
          target_kind: mode === 'agent' ? 'agent' : 'human',
          target_id: effectiveTarget,
          kind: mode === 'agent' ? 'analysis' : 'clarification',
          ...(parentId ? { parent_message_id: parentId } : {}),
        },
        idempotencyKey.current,
      )
    },
    () => {
      const repliedId = replyTo?.id
      if (repliedId) {
        const ancestors = new Set<string>()
        let cursor: string | null = repliedId
        while (cursor && !ancestors.has(cursor)) {
          ancestors.add(cursor)
          const msg = messagesById.get(cursor)
          cursor = msg ? rawParentId(msg) : null
        }
        setCollapsed((current) => {
          let changed = false
          const next = new Set(current)
          for (const id of ancestors) {
            if (next.delete(id)) changed = true
          }
          return changed ? next : current
        })
        setFolded((current) => {
          let changed = false
          const next = new Set(current)
          for (const id of ancestors) {
            if (next.delete(id)) changed = true
          }
          return changed ? next : current
        })
      } else if (sortOrder === 'oldest' && pageSize !== 'all') {
        setVisibleCount((current) => Math.max(current, totalItems + 1))
      }
      setBody('')
      if (mode === 'message') setStaged([])
      onReplyChange(null)
      if (mode !== 'message') {
        setMode('message')
        setSelectedTarget(null)
      }
      setMentionQuery(null)
      idempotencyKey.current = idempotency()
      textarea.current?.focus()
      if (sortOrder === 'oldest') {
        window.setTimeout(
          () => bottom.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }),
          150,
        )
      }
    },
    mode === 'message' ? 'Message shared.' : 'Request delivered, with its context attached.',
  )

  const insertMention = (principal: Principal) => {
    const node = textarea.current
    const cursor = node?.selectionStart ?? body.length
    const before = body.slice(0, cursor).replace(/@[a-zA-Z0-9_-]*$/, `@${principal.handle} `)
    setBody(before + body.slice(cursor))
    setMentionQuery(null)
    window.setTimeout(() => {
      node?.focus()
      node?.setSelectionRange(before.length, before.length)
    }, 0)
  }

  const replyActor = replyTo
    ? state.principals.find((principal) => principal.id === replyTo.actor_id)
    : undefined

  return (
    <div className="discussion-layout">
      <div ref={topRef} className="discussion-intro">
        <div className="discussion-intro-head">
          <MessageSquare size={17} aria-hidden="true" />
          <p>
            A shared thread, with a clear starting point. Mentions notify; explicit requests create
            work.
          </p>
          <button
            type="button"
            className="discussion-jump"
            onClick={() => {
              bottom.current?.scrollIntoView({ behavior: 'smooth' })
              textarea.current?.focus()
            }}
            aria-label="Jump to composer"
            title="Jump to composer"
          >
            <ArrowDown size={17} />
          </button>
        </div>
        <div className="discussion-toolbar">
          <div
            className="discussion-view-toggle segmented"
            role="group"
            aria-label="Discussion layout"
          >
            <button
              type="button"
              className={viewMode === 'threaded' ? 'active' : ''}
              aria-pressed={viewMode === 'threaded'}
              onClick={() => {
                setViewMode('threaded')
                if (pageSize !== 'all') setVisibleCount(pageSize)
              }}
            >
              <GitBranch size={13} aria-hidden="true" />
              Threaded
            </button>
            <button
              type="button"
              className={viewMode === 'chronological' ? 'active' : ''}
              aria-pressed={viewMode === 'chronological'}
              onClick={() => {
                setViewMode('chronological')
                if (pageSize !== 'all') setVisibleCount(pageSize)
              }}
            >
              <List size={13} aria-hidden="true" />
              Chronological
            </button>
          </div>
          <div
            className="discussion-sort-toggle segmented"
            role="group"
            aria-label="Sort discussion"
          >
            <button
              type="button"
              className={sortOrder === 'oldest' ? 'active' : ''}
              aria-pressed={sortOrder === 'oldest'}
              onClick={() => {
                setSortOrder('oldest')
                if (pageSize !== 'all') setVisibleCount(pageSize)
              }}
            >
              <ArrowUpNarrowWide size={13} aria-hidden="true" />
              Oldest first
            </button>
            <button
              type="button"
              className={sortOrder === 'newest' ? 'active' : ''}
              aria-pressed={sortOrder === 'newest'}
              onClick={() => {
                setSortOrder('newest')
                if (pageSize !== 'all') setVisibleCount(pageSize)
              }}
            >
              <ArrowDownWideNarrow size={13} aria-hidden="true" />
              Newest first
            </button>
          </div>
          {allMessages.length > 0 && (
            <div className="discussion-fold-controls" role="group" aria-label="Fold conversations">
              <button
                type="button"
                className="discussion-fold-btn"
                disabled={allFolded}
                onClick={foldAll}
              >
                <ChevronsDownUp size={13} aria-hidden="true" />
                Fold all
              </button>
              <button
                type="button"
                className="discussion-fold-btn"
                disabled={!hasAnyFoldedOrCollapsed}
                onClick={expandAll}
              >
                <ChevronsUpDown size={13} aria-hidden="true" />
                Expand all
              </button>
            </div>
          )}
          <label className="discussion-page-size">
            <span>Per page</span>
            <select
              aria-label="Conversations per page"
              value={String(pageSize)}
              onChange={(e) => {
                const val = e.target.value
                if (val === 'all') {
                  setPageSize('all')
                  setVisibleCount(Number.POSITIVE_INFINITY)
                } else {
                  const num = Number(val) as 10 | 25 | 50
                  setPageSize(num)
                  setVisibleCount(num)
                }
              }}
            >
              <option value="10">10</option>
              <option value="25">25</option>
              <option value="50">50</option>
              <option value="all">All</option>
            </select>
          </label>
        </div>
      </div>
      <div className={`message-list message-list-${viewMode}`}>
        {allMessages.length ? (
          viewMode === 'threaded' ? (
            visibleTree.map((node) => (
              <ThreadBranch
                key={node.message.id}
                node={node}
                depth={0}
                state={state}
                projectAgents={projectAgents}
                agentsLoading={agentsLoading}
                folded={folded}
                onToggleFold={toggleFold}
                collapsed={collapsed}
                onToggleCollapse={toggleCollapse}
                expandedBodies={expandedBodies}
                onToggleBodyExpand={toggleBodyExpand}
                replyTargetId={replyTo?.id}
                onReply={handleReply}
                onTask={onTask}
                onArtifact={onArtifact}
                onPromoteMessage={onPromoteMessage}
                onOpenMessage={onOpenMessage}
              />
            ))
          ) : (
            visibleChronological.map((message) => {
              const parentId = rawParentId(message)
              const parentMessage = parentId ? messagesById.get(parentId) : undefined
              return (
                <ChronologicalItem
                  key={message.id}
                  message={message}
                  parentId={parentId}
                  parentMessage={parentMessage}
                  state={state}
                  projectAgents={projectAgents}
                  agentsLoading={agentsLoading}
                  isFolded={folded.has(message.id)}
                  onToggleFold={toggleFold}
                  bodyExpanded={expandedBodies.has(message.id)}
                  onToggleBodyExpand={toggleBodyExpand}
                  isReplyTarget={replyTo?.id === message.id}
                  onReply={handleReply}
                  onTask={onTask}
                  onArtifact={onArtifact}
                  onPromoteMessage={onPromoteMessage}
                  onOpenMessage={onOpenMessage}
                />
              )
            })
          )
        ) : (
          <Empty icon={MessageSquare} title="The conversation can start here.">
            Share a thought, ask an agent, or bring in a teammate. No one has to relay the message.
          </Empty>
        )}
        {(hasMoreLocal ||
          canLoadOlderServerMessages ||
          (totalItems > pageStep && visibleItemCount > pageStep)) && (
          <nav className="discussion-pagination" aria-label="Discussion pagination">
            <span className="discussion-pagination-status">
              {hasMoreLocal
                ? `Showing 1–${visibleItemCount} of ${totalItems} ${itemNoun}`
                : `Showing all ${totalItems} ${itemNoun}`}
            </span>
            <div className="discussion-pagination-actions">
              {hasMoreLocal && (
                <>
                  <button
                    type="button"
                    className="discussion-page-btn discussion-page-btn-primary"
                    onClick={() => setVisibleCount((current) => current + pageStep)}
                  >
                    Show next {pageStep}
                  </button>
                  <button
                    type="button"
                    className="discussion-page-btn"
                    onClick={() => setVisibleCount(Number.POSITIVE_INFINITY)}
                  >
                    Show all ({totalItems})
                  </button>
                </>
              )}
              {canLoadOlderServerMessages && (
                <button
                  type="button"
                  className="discussion-page-btn"
                  disabled={loadingOlder}
                  onClick={() => void loadOlderMessages()}
                >
                  {loadingOlder ? 'Loading older messages…' : 'Load older messages'}
                </button>
              )}
              {(visibleItemCount > pageStep || hasMoreLocal) && (
                <button
                  type="button"
                  className="discussion-page-btn"
                  onClick={() => {
                    topRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                  }}
                >
                  <ArrowUp size={13} aria-hidden="true" />
                  Back to top
                </button>
              )}
            </div>
            {olderError && (
              <div className="inline-error" role="alert">
                {olderError}
              </div>
            )}
          </nav>
        )}
        <div ref={bottom} />
      </div>
      <form
        ref={composerRef}
        className="composer"
        onSubmit={(e) => {
          e.preventDefault()
          if (canSubmit && !send.isPending) send.mutate()
        }}
      >
        {replyTo && (
          <div className="composer-reply-banner" role="status">
            <Reply size={14} />
            <span>
              Replying to <strong>@{replyActor?.handle ?? 'participant'}</strong>:{' '}
              <span className="composer-reply-snippet">{messageSnippet(replyTo.body)}</span>
            </span>
            <button
              type="button"
              className="composer-reply-dismiss"
              onClick={() => {
                onReplyChange(null)
                textarea.current?.focus()
              }}
              aria-label="Cancel reply"
            >
              <X size={14} />
            </button>
          </div>
        )}
        <div className="composer-toolbar">
          <div className="composer-modes">
            <button
              type="button"
              className={mode === 'message' ? 'active' : ''}
              onClick={() => selectMode('message')}
              disabled={isArchived}
            >
              <MessageSquare size={14} />
              Message
            </button>
            <button
              type="button"
              className={mode === 'agent' ? 'active' : ''}
              onClick={() => selectMode('agent')}
              disabled={isArchived}
            >
              <Bot size={14} />
              Ask an agent
            </button>
            <button
              type="button"
              className={mode === 'human' ? 'active' : ''}
              onClick={() => selectMode('human')}
              disabled={isArchived}
            >
              <Users size={14} />
              Ask a person
            </button>
          </div>
          <button
            className="composer-advanced"
            type="button"
            disabled={isArchived}
            onClick={() =>
              onAdvanced({
                body,
                title: body.trim() ? deriveRequestTitle(body) : undefined,
                targetId: mode === 'message' ? undefined : effectiveTarget || undefined,
                kind: mode === 'human' ? 'clarification' : 'analysis',
                fromComposer: Boolean(body.trim()),
                parentMessageId: replyTo?.id,
              })
            }
            title="Create a structured work request"
          >
            <Plus size={15} />
            More options
          </button>
          <button
            className="composer-advanced"
            type="button"
            onClick={() => void requestDraft()}
            disabled={drafting || isArchived}
            title="Draft a handoff from the visible discussion"
          >
            <Sparkles size={15} />
            {drafting ? 'Drafting…' : 'Draft handoff'}
          </button>
        </div>
        {isArchived && (
          <div className="composer-warning" role="status">
            This exploration is archived. New messages and work requests are disabled.
          </div>
        )}
        {draftError && (
          <div className="inline-error" role="alert">
            {draftError}
          </div>
        )}
        {draft && (
          <div className="draft-panel" role="status">
            <div className="draft-panel-head">
              <strong>Suggested handoff</strong>
              <button type="button" onClick={() => setDraft(null)} aria-label="Dismiss suggestion">
                <X size={14} />
              </button>
            </div>
            <p className="draft-title">{draft.title}</p>
            <p className="draft-body">{draft.body}</p>
            {draft.acceptance_criteria.length > 0 && (
              <ul className="draft-criteria">
                {draft.acceptance_criteria.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            )}
            {draft.rationale && <p className="draft-rationale">{draft.rationale}</p>}
            <div className="draft-actions">
              <span className="draft-kind">
                {draft.target_kind === 'human' ? 'For a person' : 'For an agent'} · {draft.kind}
              </span>
              <button
                type="button"
                className="draft-use"
                onClick={() => {
                  selectMode(draft.target_kind === 'human' ? 'human' : 'agent')
                  setBody(`${draft.title}\n\n${draft.body}`)
                  setDraft(null)
                  textarea.current?.focus()
                }}
              >
                Use this draft
              </button>
            </div>
          </div>
        )}
        {mode !== 'message' && (
          <div className="composer-routing">
            <span>To</span>
            <select
              required
              aria-label="Request recipient"
              value={effectiveTarget}
              disabled={isArchived}
              onChange={(e) => {
                const picked = targets.find((p) => p.id === e.target.value)
                setSelectedTarget(picked ? { id: picked.id, handle: picked.handle } : null)
              }}
            >
              {(!targets.length || targetInvalidated) && (
                <option value="" disabled>
                  {targets.length ? 'Choose an available participant' : 'No available participant'}
                </option>
              )}
              {targets.map((p) => (
                <option value={p.id} key={p.id}>
                  @{p.handle}
                </option>
              ))}
            </select>
            <span>based on</span>
            <Badge tone="sage">
              {checkpoint ? `c${checkpoint.sequence}` : 'Publish a checkpoint first'}
            </Badge>
            <span className="composer-scope">
              {mode === 'agent' ? 'Shared sources only' : 'Human clarification'}
            </span>
          </div>
        )}
        {targetInvalidated && selectedTarget && (
          <div className="composer-warning composer-warning-alert" role="alert">
            <AlertTriangle size={15} aria-hidden="true" />
            <span>
              @{selectedTarget.handle} is no longer available — pick another recipient before
              sending.
            </span>
          </div>
        )}
        {mode !== 'message' && staged.length > 0 && (
          <div className="composer-warning" role="status">
            <span>
              Staged attachments stay on discussion messages and are not included in work requests.
            </span>
            <button type="button" className="composer-warning-action" onClick={() => setStaged([])}>
              Clear attachments
            </button>
          </div>
        )}
        <div className="composer-input-wrap">
          <textarea
            ref={textarea}
            aria-label="Write a message or request"
            required
            disabled={isArchived}
            rows={3}
            maxLength={16000}
            placeholder={
              isArchived
                ? 'This exploration is archived.'
                : replyTo
                  ? mode === 'message'
                    ? `Reply to @${replyActor?.handle ?? 'participant'}…`
                    : mode === 'agent'
                      ? `Ask an agent in reply to @${replyActor?.handle ?? 'participant'}…`
                      : `Ask a teammate in reply to @${replyActor?.handle ?? 'participant'}…`
                  : mode === 'message'
                    ? 'Share a thought. @mention a person or an agent…'
                    : mode === 'agent'
                      ? 'What would you like the agent to examine in this checkpoint?'
                      : 'What specific answer do you need from your teammate?'
            }
            value={body}
            onChange={(e) => {
              setBody(e.target.value)
              const match = e.target.value
                .slice(0, e.target.selectionStart)
                .match(/(?:^|\s)@([a-zA-Z0-9_-]*)$/)
              setMentionQuery(match ? match[1] : null)
              setMentionIndex(0)
            }}
            onKeyDown={(e) => {
              if (mentionOptions.length && mentionQuery !== null) {
                if (e.key === 'ArrowDown') {
                  e.preventDefault()
                  setMentionIndex((i) => (i + 1) % mentionOptions.length)
                } else if (e.key === 'ArrowUp') {
                  e.preventDefault()
                  setMentionIndex((i) => (i - 1 + mentionOptions.length) % mentionOptions.length)
                } else if (e.key === 'Enter' && !e.metaKey && !e.ctrlKey) {
                  e.preventDefault()
                  insertMention(mentionOptions[mentionIndex])
                } else if (e.key === 'Escape') setMentionQuery(null)
              }
              if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
                e.preventDefault()
                if (canSubmit && !send.isPending) send.mutate()
              }
            }}
          />
          {mentionOptions.length > 0 && (
            <div className="mention-menu" role="listbox" aria-label="Mention a participant">
              {mentionOptions.map((principal, i) => (
                <button
                  type="button"
                  key={principal.id}
                  role="option"
                  aria-selected={i === mentionIndex}
                  className={i === mentionIndex ? 'selected' : ''}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => insertMention(principal)}
                >
                  <Avatar name={principal.name} agent={principal.kind === 'agent'} size="small" />
                  <span>
                    <b>{principal.name}</b>
                    <small>
                      @{principal.handle}
                      {principal.tagline ? ` · ${principal.tagline}` : ''}
                    </small>
                    {!!principal.capabilities?.length && (
                      <small className="mention-capabilities">
                        {principal.capabilities.slice(0, 4).join(' · ')}
                      </small>
                    )}
                  </span>
                  <Badge>{principal.kind}</Badge>
                </button>
              ))}
            </div>
          )}
        </div>
        {mentionedAgents.length > 0 && (
          <div className="composer-mention-assist" role="status">
            <div className="composer-mention-assist-copy">
              <Bot size={16} aria-hidden="true" />
              <span>
                @mentions stay discussion and do not start{' '}
                {mentionedAgents.map((agent) => `@${agent.handle}`).join(', ')}.
              </span>
            </div>
            <div className="composer-mention-actions">
              {mentionedAgents.slice(0, 3).map((agent) => {
                const matched = projectAgents.find((item) => item.id === agent.id)
                const route = resolveAgentRequestRoute(agent, matched, {
                  agentsLoading,
                  hasCheckpoint,
                  isArchived,
                })
                return (
                  <button
                    key={agent.id}
                    type="button"
                    className="composer-mention-switch"
                    disabled={!route.eligible}
                    title={
                      !route.eligible
                        ? route.reason
                        : `Switch to Ask @${agent.handle} without losing your drafted text`
                    }
                    onClick={() => {
                      if (!route.eligible) return
                      if (route.route === 'inline_analysis') {
                        setMode('agent')
                        setSelectedTarget({ id: agent.id, handle: agent.handle })
                        setMentionQuery(null)
                        window.setTimeout(() => textarea.current?.focus(), 0)
                      } else {
                        onAdvanced({
                          targetId: agent.id,
                          title: deriveRequestTitle(body),
                          body,
                          kind: route.kind,
                          fromComposer: true,
                          parentMessageId: replyTo?.id,
                        })
                      }
                    }}
                  >
                    Switch to Ask @{agent.handle}
                    <ArrowRight size={14} aria-hidden="true" />
                  </button>
                )
              })}
            </div>
          </div>
        )}
        {staged.length > 0 && (
          <ul className="staged-attachments" aria-label="Attached files">
            {staged.map((item) => (
              <li key={item.id}>
                <FileText size={13} />
                <span>{item.filename}</span>
                <small>{Math.max(1, Math.round(item.size / 1024))} KB</small>
                <button
                  type="button"
                  aria-label={`Remove ${item.filename}`}
                  onClick={() =>
                    setStaged((current) => current.filter((entry) => entry.id !== item.id))
                  }
                >
                  <X size={13} />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="composer-footer">
          <span>
            <label className="attach-button" title="Attach up to 8 files (images, PDF, text)">
              <Paperclip size={15} />
              <input
                type="file"
                multiple
                hidden
                accept="image/png,image/jpeg,image/gif,image/webp,image/avif,application/pdf,.txt,.md,.csv,.json,.py,.ts,.zip"
                onChange={(event) => {
                  void attach(event.target.files)
                  event.target.value = ''
                }}
                disabled={mode !== 'message' || uploading || isArchived}
              />
            </label>
            <AtSign size={14} />
            Direct connections. Shared context.<kbd>⌘ ↵</kbd>
          </span>
          <Button type="submit" icon={Send} loading={send.isPending} disabled={!canSubmit}>
            {mode === 'message'
              ? replyTo
                ? 'Send reply'
                : 'Send message'
              : replyTo
                ? 'Send threaded request'
                : 'Send request'}
          </Button>
        </div>
      </form>
    </div>
  )
}

function FoldedStrip({
  buttonRef,
  actorHandle,
  createdAt,
  body,
  replyCount = 0,
  onExpand,
}: {
  buttonRef: RefObject<HTMLButtonElement | null>
  actorHandle: string
  createdAt: number
  body: string
  replyCount?: number
  onExpand: () => void
}) {
  const summaryId = useId()
  const replyLabel = `${replyCount} ${replyCount === 1 ? 'reply' : 'replies'}`
  return (
    <div className="thread-folded-strip">
      <button
        ref={buttonRef}
        type="button"
        className="thread-folded-expand-btn"
        aria-expanded={false}
        aria-label="Expand conversation"
        aria-describedby={summaryId}
        title="Expand conversation"
        onClick={onExpand}
      >
        [+]
      </button>
      <span id={summaryId} className="thread-folded-summary">
        <span className="thread-folded-author">@{actorHandle}</span>
        <span className="thread-folded-sep" aria-hidden="true">
          ·
        </span>
        <span className="thread-folded-time">{timeAgo(createdAt)}</span>
        <span className="thread-folded-sep" aria-hidden="true">
          ·
        </span>
        <span className="thread-folded-snippet">&ldquo;{messageSnippet(body, 88)}&rdquo;</span>
        {replyCount > 0 && (
          <>
            <span className="thread-folded-sep" aria-hidden="true">
              ·
            </span>
            <span className="thread-folded-replies">({replyLabel})</span>
          </>
        )}
      </span>
    </div>
  )
}

function ChronologicalItem({
  message,
  parentId,
  parentMessage,
  state,
  projectAgents,
  agentsLoading,
  isFolded,
  onToggleFold,
  bodyExpanded,
  onToggleBodyExpand,
  isReplyTarget,
  onReply,
  onTask,
  onArtifact,
  onPromoteMessage,
  onOpenMessage,
}: {
  message: Message
  parentId: string | null
  parentMessage?: Message
  state: WorkspaceState
  projectAgents: Agent[]
  agentsLoading: boolean
  isFolded: boolean
  onToggleFold: (id: string) => void
  bodyExpanded: boolean
  onToggleBodyExpand: (id: string) => void
  isReplyTarget: boolean
  onReply: (message: Message) => void
  onTask: (id: string) => void
  onArtifact: (id: string) => void
  onPromoteMessage?: (message: Message, agent: Principal, kind: 'analysis' | 'experiment') => void
  onOpenMessage?: (id: string) => void
}) {
  const actor = state.principals.find((p) => p.id === message.actor_id)
  const parentActor = parentMessage
    ? state.principals.find((p) => p.id === parentMessage.actor_id)
    : undefined
  const foldBtnRef = useRef<HTMLButtonElement>(null)
  const focusFoldAfterChangeRef = useRef(false)

  useEffect(() => {
    if (focusFoldAfterChangeRef.current) {
      focusFoldAfterChangeRef.current = false
      foldBtnRef.current?.focus()
    }
  }, [isFolded])

  const handleToggleFold = () => {
    focusFoldAfterChangeRef.current = true
    onToggleFold(message.id)
  }

  return (
    <div
      className={`chronological-item ${isFolded ? 'thread-folded' : ''}`}
      data-message-id={message.id}
      data-folded={isFolded ? 'true' : undefined}
    >
      {isFolded ? (
        <FoldedStrip
          buttonRef={foldBtnRef}
          actorHandle={actor?.handle ?? 'participant'}
          createdAt={message.created_at}
          body={message.body}
          onExpand={handleToggleFold}
        />
      ) : (
        <>
          {parentId && (
            <div className="message-parent-note">
              <CornerDownRight size={13} />
              {parentMessage ? (
                <span>
                  Replying to <strong>@{parentActor?.handle ?? 'participant'}</strong>:{' '}
                  {messageSnippet(parentMessage.body, 72)}
                </span>
              ) : onOpenMessage ? (
                <button
                  type="button"
                  className="message-parent-link"
                  onClick={() => onOpenMessage(parentId)}
                >
                  Replying to earlier message
                </button>
              ) : (
                <span>Replying to earlier message</span>
              )}
            </div>
          )}
          <MessageCard
            message={message}
            state={state}
            projectAgents={projectAgents}
            agentsLoading={agentsLoading}
            onTask={onTask}
            onArtifact={onArtifact}
            onPromoteMessage={onPromoteMessage}
            onReply={onReply}
            isReplyTarget={isReplyTarget}
            clampLongBody
            bodyExpanded={bodyExpanded}
            onToggleBodyExpand={() => onToggleBodyExpand(message.id)}
            foldButtonRef={foldBtnRef}
            onToggleFold={handleToggleFold}
          />
        </>
      )}
    </div>
  )
}

function ThreadBranch({
  node,
  depth,
  state,
  projectAgents,
  agentsLoading,
  folded,
  onToggleFold,
  collapsed,
  onToggleCollapse,
  expandedBodies,
  onToggleBodyExpand,
  replyTargetId,
  onReply,
  onTask,
  onArtifact,
  onPromoteMessage,
  onOpenMessage,
}: {
  node: MessageTreeNode
  depth: number
  state: WorkspaceState
  projectAgents: Agent[]
  agentsLoading: boolean
  folded: Set<string>
  onToggleFold: (id: string) => void
  collapsed: Set<string>
  onToggleCollapse: (id: string) => void
  expandedBodies: Set<string>
  onToggleBodyExpand: (id: string) => void
  replyTargetId?: string
  onReply: (message: Message) => void
  onTask: (id: string) => void
  onArtifact: (id: string) => void
  onPromoteMessage?: (message: Message, agent: Principal, kind: 'analysis' | 'experiment') => void
  onOpenMessage?: (id: string) => void
}) {
  const isFolded = folded.has(node.message.id)
  const isCollapsed = collapsed.has(node.message.id)
  const hasChildren = node.children.length > 0
  const replyLabel = `${node.descendantCount} ${node.descendantCount === 1 ? 'reply' : 'replies'}`
  const indentCapped = depth >= MAX_VISUAL_INDENT_DEPTH
  const parentId = rawParentId(node.message)
  const actor = state.principals.find((p) => p.id === node.message.actor_id)
  const toggleBtnRef = useRef<HTMLButtonElement>(null)
  const foldBtnRef = useRef<HTMLButtonElement>(null)
  const focusFoldAfterChangeRef = useRef(false)

  useEffect(() => {
    if (focusFoldAfterChangeRef.current) {
      focusFoldAfterChangeRef.current = false
      foldBtnRef.current?.focus()
    }
  }, [isFolded])

  const handleToggleFold = () => {
    focusFoldAfterChangeRef.current = true
    onToggleFold(node.message.id)
  }

  const handleRailCollapse = () => {
    onToggleCollapse(node.message.id)
    window.setTimeout(() => toggleBtnRef.current?.focus(), 0)
  }

  if (isFolded) {
    return (
      <div
        className={`thread-branch ${depth === 0 ? 'thread-root' : 'thread-nested'} ${indentCapped ? 'thread-depth-capped' : ''} thread-folded`}
        data-message-id={node.message.id}
        data-depth={depth}
        data-folded="true"
      >
        <FoldedStrip
          buttonRef={foldBtnRef}
          actorHandle={actor?.handle ?? 'participant'}
          createdAt={node.message.created_at}
          body={node.message.body}
          replyCount={node.descendantCount}
          onExpand={handleToggleFold}
        />
      </div>
    )
  }

  return (
    <div
      className={`thread-branch ${depth === 0 ? 'thread-root' : 'thread-nested'} ${indentCapped ? 'thread-depth-capped' : ''}`}
      data-message-id={node.message.id}
      data-depth={depth}
    >
      {node.parentMissing && (
        <div className="message-parent-note">
          <CornerDownRight size={13} />
          {parentId && onOpenMessage ? (
            <button
              type="button"
              className="message-parent-link"
              onClick={() => onOpenMessage(parentId)}
            >
              Replying to earlier message
            </button>
          ) : (
            <span>Replying to earlier message</span>
          )}
        </div>
      )}
      <MessageCard
        message={node.message}
        state={state}
        projectAgents={projectAgents}
        agentsLoading={agentsLoading}
        onTask={onTask}
        onArtifact={onArtifact}
        onPromoteMessage={onPromoteMessage}
        onReply={onReply}
        isReplyTarget={replyTargetId === node.message.id}
        depth={depth}
        clampLongBody
        bodyExpanded={expandedBodies.has(node.message.id)}
        onToggleBodyExpand={() => onToggleBodyExpand(node.message.id)}
        foldButtonRef={foldBtnRef}
        onToggleFold={handleToggleFold}
      />
      {hasChildren && (
        <div className="thread-controls">
          <button
            ref={toggleBtnRef}
            type="button"
            className={`thread-toggle ${isCollapsed ? 'thread-toggle-collapsed' : ''}`}
            aria-expanded={!isCollapsed}
            aria-controls={!isCollapsed ? `thread-children-${node.message.id}` : undefined}
            onClick={() => onToggleCollapse(node.message.id)}
          >
            {isCollapsed ? `+ ${replyLabel}` : `− Collapse thread (${replyLabel})`}
          </button>
        </div>
      )}
      {hasChildren &&
        !isCollapsed &&
        (indentCapped ? (
          <div id={`thread-children-${node.message.id}`} className="thread-children-flat">
            {node.children.map((child) => (
              <ThreadBranch
                key={child.message.id}
                node={child}
                depth={depth + 1}
                state={state}
                projectAgents={projectAgents}
                agentsLoading={agentsLoading}
                folded={folded}
                onToggleFold={onToggleFold}
                collapsed={collapsed}
                onToggleCollapse={onToggleCollapse}
                expandedBodies={expandedBodies}
                onToggleBodyExpand={onToggleBodyExpand}
                replyTargetId={replyTargetId}
                onReply={onReply}
                onTask={onTask}
                onArtifact={onArtifact}
                onPromoteMessage={onPromoteMessage}
                onOpenMessage={onOpenMessage}
              />
            ))}
          </div>
        ) : (
          <div id={`thread-children-${node.message.id}`} className="thread-children">
            <button
              type="button"
              className="thread-rail"
              onClick={handleRailCollapse}
              aria-label={`Collapse ${replyLabel}`}
              title="Collapse thread"
            />
            <div className="thread-children-list">
              {node.children.map((child) => (
                <ThreadBranch
                  key={child.message.id}
                  node={child}
                  depth={depth + 1}
                  state={state}
                  projectAgents={projectAgents}
                  agentsLoading={agentsLoading}
                  folded={folded}
                  onToggleFold={onToggleFold}
                  collapsed={collapsed}
                  onToggleCollapse={onToggleCollapse}
                  expandedBodies={expandedBodies}
                  onToggleBodyExpand={onToggleBodyExpand}
                  replyTargetId={replyTargetId}
                  onReply={onReply}
                  onTask={onTask}
                  onArtifact={onArtifact}
                  onPromoteMessage={onPromoteMessage}
                  onOpenMessage={onOpenMessage}
                />
              ))}
            </div>
          </div>
        ))}
    </div>
  )
}

export function MessageCard({
  message,
  state,
  projectAgents = [],
  agentsLoading = false,
  onTask,
  onArtifact,
  onPromoteMessage,
  onReply,
  isReplyTarget = false,
  depth,
  clampLongBody = false,
  bodyExpanded,
  onToggleBodyExpand,
  foldButtonRef,
  onToggleFold,
}: {
  message: Message
  state: WorkspaceState
  projectAgents?: Agent[]
  agentsLoading?: boolean
  onTask: (id: string) => void
  onArtifact: (id: string) => void
  onPromoteMessage?: (message: Message, agent: Principal, kind: 'analysis' | 'experiment') => void
  onReply?: (message: Message) => void
  isReplyTarget?: boolean
  depth?: number
  clampLongBody?: boolean
  bodyExpanded?: boolean
  onToggleBodyExpand?: () => void
  foldButtonRef?: RefObject<HTMLButtonElement | null>
  onToggleFold?: () => void
}) {
  const navigate = useNavigate()
  const bodyWrapId = useId()
  const [localBodyExpanded, setLocalBodyExpanded] = useState(false)
  const actor = state.principals.find((p) => p.id === message.actor_id)
  const cp = state.checkpoints.find((c) => c.id === message.checkpoint_id)
  const task = state.tasks.find((t) => t.id === message.task_id)
  const isAgent = message.actor_kind === 'agent'
  const attachments = message.attachments ?? []
  const recipients = message.recipients
    .map((r) => state.principals.find((p) => p.id === r.id))
    .filter(Boolean)
  const isResult = message.intent === 'result'
  const source = (path: string) => cp?.artifacts.find((a) => a.path === path)
  const taskStatus = task && !isResult && ['question', 'experiment'].includes(message.intent)
  const isArchived = state.workspace.status === 'archived'
  const isPlainHumanDiscussion =
    message.actor_kind === 'human' && !message.request_id && !message.task_id && !isResult
  const promotableAgents =
    onPromoteMessage && isPlainHumanDiscussion && !isArchived
      ? findPostedMessageAgents(message, state.principals)
      : []
  const hasCheckpoint = state.checkpoints.length > 0
  const isLongBody = clampLongBody && isLongMessageBody(message.body)
  const isBodyExpanded = bodyExpanded ?? localBodyExpanded
  const isBodyClamped = isLongBody && !isBodyExpanded
  const lineCount = isLongBody ? countMessageLines(message.body) : 0
  const handleToggleBody = () => {
    if (onToggleBodyExpand) onToggleBodyExpand()
    else setLocalBodyExpanded((current) => !current)
  }
  return (
    <article
      className={`message ${isAgent ? 'message-agent' : ''} ${isResult ? 'message-result' : ''} ${isReplyTarget ? 'message-reply-target' : ''}`}
      data-message-id={message.id}
    >
      <Avatar name={actor?.name ?? 'Participant'} agent={isAgent} />
      <div className="message-body">
        <div className="message-meta">
          {onToggleFold && (
            <button
              ref={foldButtonRef}
              type="button"
              className="thread-fold-btn"
              aria-expanded={true}
              aria-label="Fold conversation"
              title="Fold conversation"
              onClick={onToggleFold}
            >
              [−]
            </button>
          )}
          <strong>{actor?.name ?? 'Participant'}</strong>
          {isAgent && <Badge tone="sage">agent</Badge>}
          {!isAgent &&
            message.provenance.client &&
            message.provenance.client !== 'web' &&
            message.provenance.client !== 'standing' && (
              <Badge tone="blue">via {message.provenance.client.toUpperCase()}</Badge>
            )}
          {message.provenance.standing_request && (
            <Badge tone="blue">
              standing request
              {message.provenance.standing_request.sequence
                ? ` · v${message.provenance.standing_request.sequence}`
                : ''}
            </Badge>
          )}
          <span>{timeAgo(message.created_at)}</span>
          {depth !== undefined && depth > MAX_VISUAL_INDENT_DEPTH && <Badge>depth {depth}</Badge>}
          {cp && (
            <button
              type="button"
              onClick={() =>
                navigate(`/explorations/${state.workspace.id}?tab=checkpoints&checkpoint=${cp.id}`)
              }
              className={`checkpoint-chip ${cp.id !== state.workspace.current_checkpoint_id ? 'old-checkpoint' : ''}`}
              title={
                cp.id !== state.workspace.current_checkpoint_id
                  ? 'This message refers to an earlier checkpoint.'
                  : 'Current shared checkpoint'
              }
            >
              <GitCommitHorizontal size={12} />c{cp.sequence}
            </button>
          )}
          {message.intent.startsWith('peer_') && (
            <Badge tone="blue">
              {message.provenance?.role === 'gap_finder'
                ? 'gap-finder'
                : message.provenance?.role === 'challenger'
                  ? 'challenger'
                  : 'peer review'}
            </Badge>
          )}
          {message.intent.startsWith('roundtable_') && <Badge tone="blue">roundtable</Badge>}
          {isAgent &&
            (() => {
              const modelProfile =
                typeof message.provenance?.model_profile === 'string' &&
                message.provenance.model_profile
                  ? message.provenance.model_profile
                  : ''
              const modelName =
                typeof message.provenance?.model === 'string' && message.provenance.model
                  ? message.provenance.model
                  : ''
              if (!modelProfile && !modelName) return null
              return (
                <Badge>
                  {modelProfile
                    ? `${modelProfile}${modelName ? ` · ${modelName}` : ''}`
                    : modelName}
                </Badge>
              )
            })()}
        </div>
        {recipients.length > 0 && (
          <div className="message-to">
            <ArrowRight size={12} />
            {recipients.map((p) => `@${p!.handle}`).join(', ')}
          </div>
        )}
        {isLongBody ? (
          <>
            <div
              id={bodyWrapId}
              className={`message-markdown-wrap ${isBodyClamped ? 'message-markdown-clamped' : ''}`}
            >
              <Markdown compact={!isResult}>{message.body}</Markdown>
            </div>
            <div className="message-expand-row">
              <button
                type="button"
                className="message-expand-btn"
                aria-expanded={isBodyExpanded}
                aria-controls={bodyWrapId}
                onClick={handleToggleBody}
              >
                {isBodyExpanded ? (
                  <>
                    <ChevronUp size={13} aria-hidden="true" />
                    Show less
                  </>
                ) : (
                  <>
                    <ChevronDown size={13} aria-hidden="true" />
                    {lineCount > LONG_MESSAGE_LINE_THRESHOLD
                      ? `Show more · ${lineCount} lines`
                      : 'Show more'}
                  </>
                )}
              </button>
            </div>
          </>
        ) : (
          <Markdown compact={!isResult}>{message.body}</Markdown>
        )}
        {attachments.length > 0 && (
          <ul className="attachment-list">
            {attachments.map((attachment) => (
              <li key={attachment.id}>
                {attachment.content_type.startsWith('image/') ? (
                  <a
                    href={`/v1/messages/${message.id}/attachments/${attachment.id}`}
                    target="_blank"
                    rel="noreferrer"
                    className="attachment-image"
                  >
                    <img
                      src={`/v1/messages/${message.id}/attachments/${attachment.id}`}
                      alt={attachment.filename}
                    />
                  </a>
                ) : (
                  <a
                    href={`/v1/messages/${message.id}/attachments/${attachment.id}`}
                    className="attachment-file"
                  >
                    <FileText size={14} />
                    <span>{attachment.filename}</span>
                    <small>{Math.max(1, Math.round(attachment.size / 1024))} KB</small>
                  </a>
                )}
              </li>
            ))}
          </ul>
        )}
        {promotableAgents.length > 0 && (
          <div className="message-promote-actions">
            {promotableAgents.slice(0, 3).map((agent) => {
              const matched = projectAgents.find((item) => item.id === agent.id)
              const route = resolveAgentRequestRoute(agent, matched, {
                agentsLoading,
                hasCheckpoint,
                isArchived,
              })
              return (
                <button
                  key={agent.id}
                  type="button"
                  className="message-promote-button"
                  disabled={!route.eligible}
                  title={
                    route.eligible
                      ? `Open a prefilled work request for @${agent.handle}`
                      : route.reason
                  }
                  onClick={() => {
                    if (!route.eligible) return
                    onPromoteMessage!(message, agent, route.kind)
                  }}
                >
                  <Bot size={14} aria-hidden="true" />
                  Ask @{agent.handle} to take this
                  <ArrowRight size={13} aria-hidden="true" />
                </button>
              )
            })}
          </div>
        )}
        {isResult && (
          <div className="message-provenance">
            <div>
              <ShieldCheck size={14} />
              <b>
                {message.provenance.trust === 'synthetic'
                  ? 'Deterministic mock fixture'
                  : message.provenance.rerun
                    ? 'Owner-managed execution · self-reported'
                    : 'Shared-context analysis · no experiment run'}
              </b>
              {message.task_id && (
                <button type="button" onClick={() => onTask(message.task_id!)}>
                  Trace result
                  <ArrowRight size={12} />
                </button>
              )}
            </div>
            {!!message.provenance.citations?.length && (
              <div className="source-chips">
                {message.provenance.citations.map((path) => (
                  <button
                    type="button"
                    key={path}
                    disabled={!source(path)}
                    onClick={() => {
                      const artifact = source(path)
                      if (artifact) onArtifact(artifact.id)
                    }}
                  >
                    <FileText size={12} />
                    {path}
                  </button>
                ))}
              </div>
            )}
            {!!message.provenance.unknowns?.length && (
              <details>
                <summary>
                  {message.provenance.unknowns.length} open{' '}
                  {message.provenance.unknowns.length === 1 ? 'question' : 'questions'} &
                  limitations
                  <ChevronDown size={12} />
                </summary>
                <ul>
                  {message.provenance.unknowns.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        )}
        {taskStatus &&
          (() => {
            const approvalExpired = Boolean(
              task.status === 'approval_required' &&
              task.approval &&
              task.approval.expires_at * 1000 <= Date.now(),
            )
            return (
              <button type="button" className="inline-task" onClick={() => onTask(task.id)}>
                <Bot size={17} />
                <div>
                  <strong>{task.title}</strong>
                  <small>
                    {task.status === 'queued'
                      ? 'Waiting for an available execution endpoint'
                      : task.status === 'running'
                        ? 'Working from the frozen shared checkpoint'
                        : task.status === 'approval_required'
                          ? approvalExpired
                            ? 'Approval expired — open to create a fresh request'
                            : 'Waiting for the agent owner’s approval'
                          : task.status === 'failed'
                            ? task.error
                            : 'Open the work item for its outcome and evidence'}
                  </small>
                </div>
                {approvalExpired ? (
                  <Badge tone="amber">Approval expired</Badge>
                ) : (
                  <Status value={task.status} />
                )}
                <ArrowRight size={15} />
              </button>
            )
          })()}
        {onReply && !isArchived && (
          <div className="message-actions">
            <button
              type="button"
              className={`message-reply-btn ${isReplyTarget ? 'active' : ''}`}
              onClick={() => onReply(message)}
              title={`Reply to ${actor?.name ?? 'Participant'}`}
            >
              <Reply size={13} />
              Reply
            </button>
          </div>
        )}
      </div>
    </article>
  )
}
