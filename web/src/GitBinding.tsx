import { useState } from 'react'
import {
  AlertTriangle,
  ExternalLink,
  FolderTree,
  GitBranch,
  GitCommitHorizontal,
  Pencil,
  Trash2,
} from 'lucide-react'
import { formatCommentLines, patch } from './api'
import { Badge, Button, CopyButton, Dialog, Field, Form } from './components'
import {
  buildWebBlobUrl,
  buildWebBranchUrl,
  buildWebCommitUrl,
  formatGitRefLabel,
  gitProviderLabel,
} from './gitRefs'
import type { ResolvedGitContext } from './gitRefs'
import { useAction } from './hooks'
import { GIT_BRANCH_PATTERN, GIT_COMMIT_PATTERN, GIT_SUBDIR_PATTERN } from './patterns'
import type { Workspace } from './types'

export function GitHeaderBar({
  workspace,
  gitContext,
  canManage,
  onEdit,
}: {
  workspace: Workspace
  gitContext: ResolvedGitContext | null
  canManage: boolean
  onEdit: () => void
}) {
  if (!gitContext) {
    if (!canManage) return null
    return (
      <div
        className="git-header-bar git-header-bar-empty"
        role="region"
        aria-label="Git repository"
      >
        <span className="git-header-empty-note">
          <GitBranch size={14} />
          No Git repository bound to this exploration yet.
        </span>
        <Button
          type="button"
          variant="secondary"
          className="button-small"
          icon={GitBranch}
          onClick={onEdit}
        >
          Bind Git repo
        </Button>
      </div>
    )
  }

  const providerLabel = gitProviderLabel(gitContext.provider)
  const commitUrl = buildWebCommitUrl(gitContext)
  const branchUrl = buildWebBranchUrl(gitContext)
  const copyRefValue = [
    gitContext.repoUrl ? gitContext.displayName : '',
    gitContext.commit ? gitContext.commit.slice(0, 7) : gitContext.branch,
  ]
    .filter(Boolean)
    .join('@')

  return (
    <div className="git-header-bar" role="region" aria-label="Git repository binding">
      <div className="git-header-items">
        <Badge
          tone={
            gitContext.provider === 'github'
              ? 'blue'
              : gitContext.provider === 'gitlab'
                ? 'amber'
                : 'neutral'
          }
        >
          <GitBranch size={11} />
          {providerLabel}
        </Badge>
        {gitContext.webBaseUrl ? (
          <a
            className="git-external-link git-repo-link"
            href={gitContext.webBaseUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            <span>{gitContext.displayName}</span>
            <ExternalLink size={12} aria-hidden="true" />
          </a>
        ) : (
          <code className="git-repo-code" title={gitContext.repoUrl || gitContext.displayName}>
            {gitContext.displayName}
          </code>
        )}
        {gitContext.branch &&
          (branchUrl ? (
            <a
              className="git-ref-chip git-external-link"
              href={branchUrl}
              target="_blank"
              rel="noopener noreferrer"
              title={`Open branch ${gitContext.branch} on ${providerLabel}`}
            >
              <GitBranch size={12} aria-hidden="true" />
              <span>{gitContext.branch}</span>
              <ExternalLink size={11} aria-hidden="true" />
            </a>
          ) : (
            <span className="git-ref-chip">
              <GitBranch size={12} aria-hidden="true" />
              <code>{gitContext.branch}</code>
            </span>
          ))}
        {gitContext.commit &&
          (commitUrl ? (
            <a
              className="git-ref-chip git-external-link"
              href={commitUrl}
              target="_blank"
              rel="noopener noreferrer"
              title={`Open commit ${gitContext.commit} on ${providerLabel}`}
            >
              <GitCommitHorizontal size={12} aria-hidden="true" />
              <code>{gitContext.commit.slice(0, 7)}</code>
              <ExternalLink size={11} aria-hidden="true" />
            </a>
          ) : (
            <span className="git-ref-chip">
              <GitCommitHorizontal size={12} aria-hidden="true" />
              <code>{gitContext.commit.slice(0, 7)}</code>
            </span>
          ))}
        {gitContext.subdir && (
          <span className="git-ref-chip" title="Bound subdirectory">
            <FolderTree size={12} aria-hidden="true" />
            <code>{gitContext.subdir}</code>
          </span>
        )}
        {gitContext.checkpointRepoNote && (
          <Badge tone="amber">Selected checkpoint from {gitContext.checkpointRepoNote}</Badge>
        )}
        {gitContext.gitDirty && (
          <Badge tone="amber">
            <AlertTriangle size={11} aria-hidden="true" />
            Snapshot files may differ from remote commit
          </Badge>
        )}
      </div>
      <div className="git-header-actions">
        {copyRefValue && <CopyButton value={copyRefValue} label="Copy git ref" />}
        {canManage && (
          <Button
            type="button"
            variant="secondary"
            className="button-small"
            icon={workspace.git_binding ? Pencil : GitBranch}
            onClick={onEdit}
          >
            {workspace.git_binding ? 'Edit Git' : 'Bind Git repo'}
          </Button>
        )}
      </div>
    </div>
  )
}

export function GitFileLinkBar({
  gitContext,
  path,
  commit,
  branch,
  lineStart,
  lineEnd,
  compact = false,
  linkStyle = 'file',
  showDirtyNote = false,
  onClearLines,
}: {
  gitContext: ResolvedGitContext | null
  path: string
  commit?: string | null
  branch?: string | null
  lineStart?: number | null
  lineEnd?: number | null
  compact?: boolean
  linkStyle?: 'file' | 'comment'
  showDirtyNote?: boolean
  onClearLines?: () => void
}) {
  if (!gitContext) return null
  const effectiveCommit = commit ?? gitContext.commit
  const effectiveBranch = branch ?? gitContext.branch
  const refLabel = formatGitRefLabel(path, {
    commit: effectiveCommit,
    branch: effectiveBranch,
    lineStart,
    lineEnd,
    subdir: gitContext.subdir,
  })
  const blobUrl = buildWebBlobUrl(gitContext, path, {
    commit: effectiveCommit,
    branch: effectiveBranch,
    lineStart,
    lineEnd,
  })
  const providerLabel = gitProviderLabel(gitContext.provider)
  const rangeText = formatCommentLines({ line_start: lineStart, line_end: lineEnd })
  const externalLabel =
    linkStyle === 'comment' && rangeText
      ? `${providerLabel} ${rangeText}`
      : rangeText
        ? `View on ${providerLabel} (${rangeText})`
        : `View on ${providerLabel}`

  return (
    <div
      className={`git-file-bar ${compact ? 'git-file-bar-compact' : ''}`}
      role="group"
      aria-label="Git source reference"
    >
      <code className="git-file-ref">{refLabel}</code>
      <CopyButton value={refLabel} label="Copy git ref" />
      {blobUrl && (
        <a
          className="git-external-link git-blob-link"
          href={blobUrl}
          target="_blank"
          rel="noopener noreferrer"
        >
          <span>{externalLabel}</span>
          <ExternalLink size={12} aria-hidden="true" />
        </a>
      )}
      {gitContext.repoMismatch && (
        <Badge tone="neutral">Checkpoint repo: {gitContext.displayName}</Badge>
      )}
      {rangeText && onClearLines && (
        <button type="button" className="git-clear-lines" onClick={onClearLines}>
          Clear {rangeText}
        </button>
      )}
      {showDirtyNote && gitContext.gitDirty && (
        <Badge tone="amber">
          <AlertTriangle size={11} aria-hidden="true" />
          Snapshot files may differ from remote commit
        </Badge>
      )}
    </div>
  )
}

export function GitBindingDialog({
  workspace,
  defaultRepoUrl,
  onClose,
}: {
  workspace: Workspace
  defaultRepoUrl?: string
  onClose: () => void
}) {
  const existing = workspace.git_binding
  const [repoUrl, setRepoUrl] = useState(existing?.repo_url ?? defaultRepoUrl ?? '')
  const [branch, setBranch] = useState(existing?.branch ?? '')
  const [commit, setCommit] = useState(existing?.commit ?? '')
  const [subdir, setSubdir] = useState(existing?.subdir ?? '')
  const archived = workspace.status === 'archived'

  const save = useAction(
    () =>
      patch<Workspace>(
        `/workspaces/${workspace.id}/git-binding`,
        {
          repo_url: repoUrl.trim(),
          branch: branch.trim() || null,
          commit: commit.trim() || null,
          subdir: subdir.trim() || null,
        },
        workspace.version,
      ),
    onClose,
    'Git repository binding saved.',
  )

  const clearBinding = useAction(
    () =>
      patch<Workspace>(
        `/workspaces/${workspace.id}/git-binding`,
        { clear: true },
        workspace.version,
      ),
    onClose,
    'Git repository unbound from this exploration.',
  )

  return (
    <Dialog
      title={existing ? 'Edit Git repository' : 'Bind Git repository'}
      description="Link a Git, GitHub, or GitLab repository to generate branch, commit, and line-level references. Markov never stores Git credentials and never writes to your repository."
      onClose={onClose}
    >
      {archived ? (
        <div className="form-stack">
          <div className="warning-callout" role="note">
            <p>Reopen this exploration before changing its Git repository binding.</p>
          </div>
          <div className="dialog-actions">
            <Button type="button" variant="secondary" onClick={onClose}>
              Close
            </Button>
          </div>
        </div>
      ) : (
        <Form
          onSubmit={(event) => {
            event.preventDefault()
            save.mutate()
          }}
        >
          <Field
            label="Repository URL"
            hint="Use https://github.com/owner/repo, https://gitlab.com/group/repo, ssh://…, or git@host:team/repo.git without embedded credentials."
          >
            <input
              autoFocus
              required
              maxLength={500}
              placeholder="https://github.com/owner/repo"
              value={repoUrl}
              onChange={(event) => setRepoUrl(event.target.value)}
            />
          </Field>
          <div className="form-row">
            <Field
              label="Branch (optional)"
              hint="Safe Git branch name, e.g. main or feat/scheduler."
            >
              <input
                maxLength={200}
                pattern={GIT_BRANCH_PATTERN}
                placeholder="main"
                value={branch}
                onChange={(event) => setBranch(event.target.value)}
              />
            </Field>
            <Field
              label="Commit SHA (optional)"
              hint="7–64 hexadecimal characters (SHA-1 or SHA-256)."
            >
              <input
                maxLength={64}
                pattern={GIT_COMMIT_PATTERN}
                placeholder="a1b2c3d"
                value={commit}
                onChange={(event) => setCommit(event.target.value)}
              />
            </Field>
          </div>
          <Field
            label="Subdirectory (optional)"
            hint="Relative POSIX path inside a monorepo, e.g. packages/scheduler."
          >
            <input
              maxLength={300}
              pattern={GIT_SUBDIR_PATTERN}
              placeholder="packages/scheduler"
              value={subdir}
              onChange={(event) => setSubdir(event.target.value)}
            />
          </Field>
          <div className="dialog-actions git-dialog-actions">
            {existing && (
              <Button
                type="button"
                variant="danger"
                icon={Trash2}
                loading={clearBinding.isPending}
                onClick={() => clearBinding.mutate()}
              >
                Unbind
              </Button>
            )}
            <div className="git-dialog-actions-right">
              <Button type="button" variant="secondary" onClick={onClose}>
                Cancel
              </Button>
              <Button
                type="submit"
                icon={GitBranch}
                loading={save.isPending}
                disabled={!repoUrl.trim()}
              >
                Save Git binding
              </Button>
            </div>
          </div>
        </Form>
      )}
    </Dialog>
  )
}
