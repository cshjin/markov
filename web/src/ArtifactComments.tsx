import { useRef, useState } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { ArrowRight, Check, MessageSquare } from 'lucide-react'
import {
  api,
  formatCommentLines,
  idempotency,
  personName,
  post,
  splitArtifactLines,
  timeAgo,
} from './api'
import {
  Avatar,
  Badge,
  Button,
  ErrorState,
  Field,
  Form,
  Loading,
  Markdown,
  SectionHeading,
} from './components'
import { useApp } from './context'
import { GitFileLinkBar } from './GitBinding'
import type { ResolvedGitContext } from './gitRefs'
import { useAction } from './hooks'
import type { Artifact, ArtifactComment, WorkspaceState } from './types'

const PAGE_SIZE = 50

export function ArtifactComments({
  artifact,
  state,
  gitContext,
  lineStart: controlledLineStart,
  lineEnd: controlledLineEnd,
  onLineStartChange,
  onLineEndChange,
  onClearLineRange,
  onPromote,
  onOpenTask,
  onOpenRequest,
}: {
  artifact: Artifact
  state: WorkspaceState
  gitContext?: ResolvedGitContext | null
  lineStart?: string
  lineEnd?: string
  onLineStartChange?: (value: string) => void
  onLineEndChange?: (value: string) => void
  onClearLineRange?: () => void
  onPromote: (comment: ArtifactComment) => void
  onOpenTask: (taskId: string) => void
  onOpenRequest: (requestId: string) => void
}) {
  const { me } = useApp()
  const [filter, setFilter] = useState<'all' | 'open' | 'resolved'>('all')
  const [localLineStart, setLocalLineStart] = useState('')
  const [localLineEnd, setLocalLineEnd] = useState('')
  const [body, setBody] = useState('')
  const submitKey = useRef(idempotency())

  const isControlled = controlledLineStart !== undefined && controlledLineEnd !== undefined
  const lineStart = isControlled ? controlledLineStart : localLineStart
  const lineEnd = isControlled ? controlledLineEnd : localLineEnd

  const updateLineStart = (value: string) => {
    if (onLineStartChange) onLineStartChange(value)
    else setLocalLineStart(value)
    submitKey.current = idempotency()
  }

  const updateLineEnd = (value: string) => {
    if (onLineEndChange) onLineEndChange(value)
    else setLocalLineEnd(value)
    submitKey.current = idempotency()
  }

  const query = useInfiniteQuery({
    queryKey: ['artifact-comments', artifact.id, filter],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({
        limit: String(PAGE_SIZE + 1),
        offset: String(pageParam),
      })
      if (filter !== 'all') params.set('status', filter)
      return api<ArtifactComment[]>(`/artifacts/${artifact.id}/comments?${params.toString()}`)
    },
    getNextPageParam: (lastPage, _allPages, lastPageParam) =>
      lastPage.length > PAGE_SIZE ? lastPageParam + PAGE_SIZE : undefined,
  })

  const totalLines = splitArtifactLines(artifact.content).length
  const isArchived = state.workspace.status === 'archived'
  const canPromoteCheckpoint = Boolean(
    artifact.checkpoint_id ?? state.workspace.current_checkpoint_id,
  )

  const create = useAction(
    () => {
      const payload: { body: string; line_start?: number; line_end?: number } = { body }
      const startTrim = lineStart.trim()
      const endTrim = lineEnd.trim()
      if (startTrim !== '') payload.line_start = Number.parseInt(startTrim, 10)
      if (endTrim !== '') payload.line_end = Number.parseInt(endTrim, 10)
      return post<ArtifactComment>(`/artifacts/${artifact.id}/comments`, payload, submitKey.current)
    },
    () => {
      setBody('')
      if (onClearLineRange) {
        onClearLineRange()
      } else {
        setLocalLineStart('')
        setLocalLineEnd('')
      }
      submitKey.current = idempotency()
    },
    'Comment posted. No work request was created.',
  )

  const resolve = useAction(
    (commentId: string) => post<ArtifactComment>(`/artifact-comments/${commentId}/resolve`, {}),
    undefined,
    'Comment resolved.',
  )

  const visible = (query.data?.pages ?? []).flatMap((page) => page.slice(0, PAGE_SIZE))

  return (
    <section className="artifact-comments" aria-label="Artifact comments">
      <SectionHeading
        title="Anchored comments"
        count={visible.length}
        action={
          <div className="segmented" role="group" aria-label="Filter artifact comments">
            {(
              [
                ['all', 'All'],
                ['open', 'Open'],
                ['resolved', 'Resolved'],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                className={filter === value ? 'active' : ''}
                aria-pressed={filter === value}
                onClick={() => setFilter(value)}
              >
                {label}
              </button>
            ))}
          </div>
        }
      />

      {query.isPending ? (
        <Loading text="Loading comments…" />
      ) : query.error ? (
        <ErrorState error={query.error} retry={() => void query.refetch()} />
      ) : visible.length ? (
        <>
          <ul className="artifact-comment-list">
            {visible.map((comment) => {
              const range = formatCommentLines(comment)
              const canResolve =
                comment.status === 'open' &&
                !isArchived &&
                (comment.can_resolve ??
                  (comment.author_id === me.user.id || state.workspace.owner_id === me.user.id))
              const promoted = comment.promoted_requests ?? []
              return (
                <li
                  key={comment.id}
                  className={`artifact-comment-card ${comment.status === 'resolved' ? 'resolved' : ''}`}
                >
                  <div className="artifact-comment-head">
                    <Avatar name={personName(comment.author_id, state.principals)} size="small" />
                    <strong>{personName(comment.author_id, state.principals)}</strong>
                    <span className="muted text-small">{timeAgo(comment.created_at)}</span>
                    {range && <Badge tone="blue">{range}</Badge>}
                    <Badge tone={comment.status === 'resolved' ? 'sage' : 'neutral'}>
                      {comment.status === 'resolved' ? 'Resolved' : 'Open'}
                    </Badge>
                  </div>

                  {gitContext && comment.line_start != null && (
                    <GitFileLinkBar
                      gitContext={gitContext}
                      path={artifact.path}
                      lineStart={comment.line_start}
                      lineEnd={comment.line_end}
                      compact
                      linkStyle="comment"
                    />
                  )}

                  {comment.quote && (
                    <blockquote className="artifact-comment-quote">
                      <pre>{comment.quote}</pre>
                    </blockquote>
                  )}

                  <div className="artifact-comment-body">
                    <Markdown>{comment.body}</Markdown>
                  </div>

                  {comment.status === 'resolved' && comment.resolved_by && (
                    <p className="artifact-comment-resolved muted text-small">
                      Resolved by {personName(comment.resolved_by, state.principals)}
                      {comment.resolved_at ? ` · ${timeAgo(comment.resolved_at)}` : ''}
                    </p>
                  )}

                  {promoted.length > 0 && (
                    <div className="artifact-comment-promoted">
                      <span className="muted text-small">Promoted work:</span>
                      {promoted.map((item) => (
                        <button
                          key={item.request_id}
                          type="button"
                          className="artifact-comment-link"
                          onClick={() =>
                            item.task_id ? onOpenTask(item.task_id) : onOpenRequest(item.request_id)
                          }
                        >
                          {item.task_id ? 'Task' : 'Request'}: {item.title}
                          <ArrowRight size={12} />
                        </button>
                      ))}
                    </div>
                  )}

                  <div className="artifact-comment-actions">
                    <Button
                      type="button"
                      variant="secondary"
                      className="button-small"
                      icon={ArrowRight}
                      disabled={isArchived || !canPromoteCheckpoint}
                      onClick={() => onPromote(comment)}
                    >
                      Turn into work request…
                    </Button>
                    {canResolve && (
                      <Button
                        type="button"
                        variant="ghost"
                        className="button-small"
                        icon={Check}
                        loading={resolve.isPending && resolve.variables === comment.id}
                        onClick={() => resolve.mutate(comment.id)}
                      >
                        Resolve
                      </Button>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
          {query.hasNextPage && (
            <div className="artifact-comment-more">
              <Button
                type="button"
                variant="secondary"
                className="button-small"
                loading={query.isFetchingNextPage}
                onClick={() => void query.fetchNextPage()}
              >
                Load more comments
              </Button>
            </div>
          )}
        </>
      ) : (
        <p className="muted text-small artifact-comment-empty">
          {filter !== 'all'
            ? `No ${filter} comments on this artifact version.`
            : 'No comments on this artifact version yet. Comments notify collaborators and never start work unless explicitly turned into a work request.'}
        </p>
      )}

      {isArchived ? (
        <p className="muted text-small">Reopen this exploration to add or resolve comments.</p>
      ) : (
        <div className="artifact-comment-form">
          <Form
            onSubmit={(event) => {
              event.preventDefault()
              create.mutate()
            }}
          >
            {totalLines > 0 && (
              <div className="form-row">
                <Field
                  label="Start line (optional)"
                  hint={`1–${totalLines} · leave blank for a file-level comment`}
                >
                  <input
                    type="number"
                    min={1}
                    max={totalLines}
                    step={1}
                    inputMode="numeric"
                    placeholder="e.g. 1"
                    value={lineStart}
                    onChange={(event) => updateLineStart(event.target.value)}
                  />
                </Field>
                <Field
                  label="End line (optional)"
                  hint="Leave blank to anchor to the start line only"
                >
                  <input
                    type="number"
                    min={lineStart ? Math.max(1, Number.parseInt(lineStart, 10) || 1) : 1}
                    max={totalLines}
                    step={1}
                    inputMode="numeric"
                    placeholder={lineStart || 'e.g. 2'}
                    value={lineEnd}
                    onChange={(event) => updateLineEnd(event.target.value)}
                  />
                </Field>
              </div>
            )}
            <Field
              label="Add a comment"
              hint="Anchored to this immutable artifact version. Comments and @mentions never create tasks."
            >
              <textarea
                required
                rows={3}
                maxLength={16000}
                placeholder="Note a question, assumption, or issue on this version…"
                value={body}
                onChange={(event) => {
                  setBody(event.target.value)
                  submitKey.current = idempotency()
                }}
              />
            </Field>
            <div className="artifact-comment-submit">
              <Button
                type="submit"
                icon={MessageSquare}
                loading={create.isPending}
                disabled={!body.trim()}
              >
                Post comment
              </Button>
            </div>
          </Form>
        </div>
      )}
    </section>
  )
}
