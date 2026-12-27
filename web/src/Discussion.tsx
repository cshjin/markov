import { useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  ArrowDown,
  ArrowRight,
  AtSign,
  Bot,
  ChevronDown,
  FileText,
  GitCommitHorizontal,
  MessageSquare,
  Paperclip,
  Plus,
  Send,
  ShieldCheck,
  Sparkles,
  Users,
  X,
} from 'lucide-react'
import { idempotency, post, timeAgo } from './api'
import {
  canAnalyze,
  deriveRequestTitle,
  findMentionedAgents,
  hasAvailableModelProfile,
} from './agents'
import { Avatar, Badge, Button, Empty, Markdown, Status } from './components'
import { useApp } from './context'
import { useAction } from './hooks'
import type { Checkpoint, Message, Principal, ProjectState, WorkspaceState } from './types'

export function Discussion({
  state,
  checkpoint,
  onTask,
  onArtifact,
  onAdvanced,
  onPromoteMessage,
}: {
  state: WorkspaceState
  checkpoint?: Checkpoint
  onTask: (id: string) => void
  onArtifact: (id: string) => void
  onAdvanced: (draft?: { targetId?: string; title?: string; body?: string; kind?: string }) => void
  onPromoteMessage?: (message: Message, agent: Principal) => void
}) {
  const [mode, setMode] = useState<'message' | 'agent' | 'human'>('message')
  const [body, setBody] = useState('')
  const [target, setTarget] = useState('')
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

  const requestDraft = async () => {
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
  const { project: projectCtx } = useApp()
  const queryClient = useQueryClient()
  const cachedProjects = queryClient.getQueriesData<ProjectState>({ queryKey: ['project'] })
  const project =
    cachedProjects
      .map(([, data]) => data)
      .find((data) => data?.project.id === state.workspace.project_id) ?? projectCtx
  const projectAgents = project?.agents ?? []
  const textarea = useRef<HTMLTextAreaElement>(null)
  const idempotencyKey = useRef(idempotency())
  const bottom = useRef<HTMLDivElement>(null)
  const targets = state.principals.filter((p) => {
    if (p.kind !== (mode === 'agent' ? 'agent' : 'human') || p.paused) return false
    if (mode !== 'agent') return true
    const matched = projectAgents.find((agent) => agent.id === p.id)
    return !matched || hasAvailableModelProfile(matched)
  })
  const mentionedAgents =
    mode === 'message' && state.workspace.status !== 'archived'
      ? findMentionedAgents(body, state.principals)
      : []
  const mentionOptions =
    mentionQuery === null
      ? []
      : state.principals.filter((p) => p.handle.includes(mentionQuery.toLowerCase())).slice(0, 6)
  const effectiveTarget = targets.some((p) => p.id === target) ? target : (targets[0]?.id ?? '')
  const attach = async (files: FileList | null) => {
    if (!files?.length) return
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
          const body = await response.json().catch(() => null)
          throw new Error(body?.error?.message ?? `Upload failed (${response.status})`)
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
  const send = useAction(
    async () => {
      if (mode === 'message')
        return post(
          `/workspaces/${state.workspace.id}/messages`,
          {
            body,
            checkpoint_id: checkpoint?.id ?? null,
            attachment_ids: staged.map((item) => item.id),
          },
          idempotencyKey.current,
        )
      return post(
        `/workspaces/${state.workspace.id}/requests`,
        {
          title: body.split('\n')[0].slice(0, 150),
          body,
          checkpoint_id: checkpoint?.id,
          target_kind: mode === 'agent' ? 'agent' : 'human',
          target_id: effectiveTarget,
          kind: mode === 'agent' ? 'analysis' : 'clarification',
        },
        idempotencyKey.current,
      )
    },
    () => {
      setBody('')
      setStaged([])
      setMentionQuery(null)
      idempotencyKey.current = idempotency()
      textarea.current?.focus()
      window.setTimeout(
        () => bottom.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }),
        150,
      )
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
  return (
    <div className="discussion-layout">
      <div className="discussion-intro">
        <MessageSquare size={17} />
        <p>
          A shared thread, with a clear starting point. Mentions notify; explicit requests create
          work.
        </p>
        <button
          onClick={() => bottom.current?.scrollIntoView({ behavior: 'smooth' })}
          aria-label="Jump to composer"
        >
          <ArrowDown size={17} />
        </button>
      </div>
      <div className="message-list">
        {state.messages.length ? (
          state.messages.map((message) => (
            <MessageCard
              key={message.id}
              message={message}
              state={state}
              onTask={onTask}
              onArtifact={onArtifact}
              onPromoteMessage={onPromoteMessage}
            />
          ))
        ) : (
          <Empty icon={MessageSquare} title="The conversation can start here.">
            Share a thought, ask an agent, or bring in a teammate. No one has to relay the message.
          </Empty>
        )}
        <div ref={bottom} />
      </div>
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault()
          if (body.trim()) send.mutate()
        }}
      >
        <div className="composer-toolbar">
          <div className="composer-modes">
            <button
              type="button"
              className={mode === 'message' ? 'active' : ''}
              onClick={() => setMode('message')}
            >
              <MessageSquare size={14} />
              Message
            </button>
            <button
              type="button"
              className={mode === 'agent' ? 'active' : ''}
              onClick={() => {
                setMode('agent')
                setTarget('')
              }}
            >
              <Bot size={14} />
              Ask an agent
            </button>
            <button
              type="button"
              className={mode === 'human' ? 'active' : ''}
              onClick={() => {
                setMode('human')
                setTarget('')
              }}
            >
              <Users size={14} />
              Ask a person
            </button>
          </div>
          <button
            className="composer-advanced"
            type="button"
            onClick={() =>
              onAdvanced(
                body.trim()
                  ? {
                      body,
                      title: deriveRequestTitle(body),
                      targetId: mode === 'agent' ? effectiveTarget : undefined,
                    }
                  : undefined,
              )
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
            disabled={drafting}
            title="Draft a handoff from the visible discussion"
          >
            <Sparkles size={15} />
            {drafting ? 'Drafting…' : 'Draft handoff'}
          </button>
        </div>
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
                  setMode(draft.target_kind === 'human' ? 'human' : 'agent')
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
              onChange={(e) => setTarget(e.target.value)}
            >
              {!targets.length && <option value="">No available participant</option>}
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
        <div className="composer-input-wrap">
          <textarea
            ref={textarea}
            aria-label="Write a message or request"
            required
            rows={3}
            maxLength={16000}
            placeholder={
              mode === 'message'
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
                if (body.trim() && !send.isPending && (mode === 'message' || checkpoint))
                  send.mutate()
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
                const profileUnavailable = Boolean(
                  matched &&
                  matched.execution_mode === 'hosted' &&
                  !hasAvailableModelProfile(matched),
                )
                const analyzable = !matched || canAnalyze(matched)
                return (
                  <button
                    key={agent.id}
                    type="button"
                    className="composer-mention-switch"
                    disabled={!checkpoint || profileUnavailable}
                    title={
                      !checkpoint
                        ? 'Publish a checkpoint before starting an agent work request.'
                        : profileUnavailable
                          ? 'This agent’s configured model profile is unavailable on this server.'
                          : `Switch to Ask @${agent.handle} without losing your drafted text`
                    }
                    onClick={() => {
                      if (analyzable) {
                        setMode('agent')
                        setTarget(agent.id)
                        setMentionQuery(null)
                        window.setTimeout(() => textarea.current?.focus(), 0)
                      } else {
                        onAdvanced({
                          targetId: agent.id,
                          title: deriveRequestTitle(body),
                          body,
                          kind: 'experiment',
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
                disabled={mode !== 'message' || uploading}
              />
            </label>
            <AtSign size={14} />
            Direct connections. Shared context.<kbd>⌘ ↵</kbd>
          </span>
          <Button
            type="submit"
            icon={Send}
            loading={send.isPending}
            disabled={!body.trim() || (mode !== 'message' && (!checkpoint || !effectiveTarget))}
          >
            {mode === 'message' ? 'Send message' : 'Send request'}
          </Button>
        </div>
      </form>
    </div>
  )
}

export function MessageCard({
  message,
  state,
  onTask,
  onArtifact,
  onPromoteMessage,
}: {
  message: Message
  state: WorkspaceState
  onTask: (id: string) => void
  onArtifact: (id: string) => void
  onPromoteMessage?: (message: Message, agent: Principal) => void
}) {
  const navigate = useNavigate()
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
  const isPlainHumanDiscussion =
    message.actor_kind === 'human' && !message.request_id && !message.task_id && !isResult
  const promotableAgents =
    onPromoteMessage && isPlainHumanDiscussion && state.workspace.status !== 'archived'
      ? findMentionedAgents(message.body, state.principals, message.recipients)
      : []
  const hasCheckpoint = state.checkpoints.length > 0
  return (
    <article
      className={`message ${isAgent ? 'message-agent' : ''} ${isResult ? 'message-result' : ''}`}
    >
      <Avatar name={actor?.name ?? 'Participant'} agent={isAgent} />
      <div className="message-body">
        <div className="message-meta">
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
          {cp && (
            <button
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
        <Markdown compact={!isResult}>{message.body}</Markdown>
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
            {promotableAgents.slice(0, 3).map((agent) => (
              <button
                key={agent.id}
                type="button"
                className="message-promote-button"
                disabled={!hasCheckpoint}
                title={
                  hasCheckpoint
                    ? `Open a prefilled work request for @${agent.handle}`
                    : 'Publish a checkpoint before handing off work to an agent.'
                }
                onClick={() => onPromoteMessage!(message, agent)}
              >
                <Bot size={14} aria-hidden="true" />
                Ask @{agent.handle} to take this
                <ArrowRight size={13} aria-hidden="true" />
              </button>
            ))}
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
                <button onClick={() => onTask(message.task_id!)}>
                  Trace result
                  <ArrowRight size={12} />
                </button>
              )}
            </div>
            {!!message.provenance.citations?.length && (
              <div className="source-chips">
                {message.provenance.citations.map((path) => (
                  <button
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
        {taskStatus && (
          <button className="inline-task" onClick={() => onTask(task.id)}>
            <Bot size={17} />
            <div>
              <strong>{task.title}</strong>
              <small>
                {task.status === 'queued'
                  ? 'Waiting for an available execution endpoint'
                  : task.status === 'running'
                    ? 'Working from the frozen shared checkpoint'
                    : task.status === 'approval_required'
                      ? 'Waiting for the agent owner’s approval'
                      : task.status === 'failed'
                        ? task.error
                        : 'Open the work item for its outcome and evidence'}
              </small>
            </div>
            <Status value={task.status} />
            <ArrowRight size={15} />
          </button>
        )}
      </div>
    </article>
  )
}
