import type { Checkpoint, CheckpointGitSummary, GitBinding, GitProvider } from './types'

export interface ResolvedGitContext {
  repoUrl: string
  provider: GitProvider
  ownerRepo: string | null
  displayName: string
  webBaseUrl: string | null
  branch: string | null
  commit: string | null
  subdir: string | null
  gitDirty: boolean
  source: 'binding' | 'checkpoint'
}

interface ParsedRepoRef {
  repoUrl: string
  provider: GitProvider
  ownerRepo: string | null
  webBaseUrl: string | null
  displayName: string
}

const HOST_LABEL_RE = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/
const SCP_GIT_RE = /^([A-Za-z][A-Za-z0-9._-]{0,31})@([A-Za-z0-9.-]+):([^:@\s?#]+)$/
const PATH_SEG_RE = /^[A-Za-z0-9._+-]+$/
const COMMIT_RE = /^[0-9a-fA-F]{7,40}$/

function isValidHost(host: string): boolean {
  if (
    !host ||
    host.length > 253 ||
    host.startsWith('.') ||
    host.endsWith('.') ||
    host.includes('..')
  )
    return false
  return host.split('.').every((label) => HOST_LABEL_RE.test(label))
}

function parseSegments(rawPath: string): { segments: string[]; hadGitSuffix: boolean } | null {
  if (!rawPath || rawPath.includes('\\') || rawPath.includes('%')) return null
  const trimmed = rawPath.replace(/^\/+|\/+$/g, '')
  if (!trimmed) return null
  const parts = trimmed.split('/')
  for (const part of parts) {
    if (!part || part === '.' || part === '..' || !PATH_SEG_RE.test(part)) return null
  }
  const last = parts[parts.length - 1]
  const hadGitSuffix = last.endsWith('.git')
  if (hadGitSuffix) {
    const clean = last.slice(0, -4)
    if (!clean || clean === '.' || clean === '..') return null
    parts[parts.length - 1] = clean
  }
  return { segments: parts, hadGitSuffix }
}

export function parseGitRepoRef(rawUrl: string | null | undefined): ParsedRepoRef | null {
  if (!rawUrl || typeof rawUrl !== 'string') return null
  if (rawUrl.length > 500 || /[\s?#]/.test(rawUrl)) return null
  for (let i = 0; i < rawUrl.length; i++) {
    const code = rawUrl.charCodeAt(i)
    if (code < 32 || code === 127) return null
  }

  if (rawUrl.includes('://')) {
    const lower = rawUrl.toLowerCase()
    const isHttps = lower.startsWith('https://')
    const isSsh = lower.startsWith('ssh://')
    if (!isHttps && !isSsh) return null
    let parsed: URL
    try {
      parsed = new URL(rawUrl)
    } catch {
      return null
    }
    if (parsed.search || parsed.hash) return null
    if (
      isHttps &&
      (parsed.username || parsed.password || rawUrl.slice(8).split('/')[0].includes('@'))
    )
      return null
    if (isSsh && parsed.password) return null
    const host = parsed.hostname.toLowerCase()
    if (!isValidHost(host)) return null
    const segResult = parseSegments(parsed.pathname)
    if (!segResult) return null
    const { segments, hadGitSuffix } = segResult
    const port = parsed.port ? Number.parseInt(parsed.port, 10) : null
    if (
      host === 'github.com' &&
      segments.length === 2 &&
      (port === null || port === (isHttps ? 443 : 22))
    ) {
      const ownerRepo = `${segments[0]}/${segments[1]}`
      const webBase = `https://github.com/${ownerRepo}`
      return {
        repoUrl: webBase,
        provider: 'github',
        ownerRepo,
        webBaseUrl: webBase,
        displayName: ownerRepo,
      }
    }
    if (
      host === 'gitlab.com' &&
      segments.length >= 2 &&
      (port === null || port === (isHttps ? 443 : 22))
    ) {
      const ownerRepo = segments.join('/')
      const webBase = `https://gitlab.com/${ownerRepo}`
      return {
        repoUrl: webBase,
        provider: 'gitlab',
        ownerRepo,
        webBaseUrl: webBase,
        displayName: ownerRepo,
      }
    }
    const cleanPath = segments.join('/')
    if (isHttps) {
      const portPart = port && port !== 443 ? `:${port}` : ''
      const canonical = `https://${host}${portPart}/${cleanPath}`
      return {
        repoUrl: canonical,
        provider: 'generic',
        ownerRepo: cleanPath,
        webBaseUrl: canonical,
        displayName: cleanPath,
      }
    }
    const userPart = parsed.username ? `${parsed.username}@` : ''
    const portPart = port && port !== 22 ? `:${port}` : ''
    const suffix = hadGitSuffix ? '.git' : ''
    return {
      repoUrl: `ssh://${userPart}${host}${portPart}/${cleanPath}${suffix}`,
      provider: 'generic',
      ownerRepo: cleanPath,
      webBaseUrl: null,
      displayName: cleanPath,
    }
  }

  const scp = SCP_GIT_RE.exec(rawUrl)
  if (!scp) return null
  const [, user, rawHost, rawPath] = scp
  if (rawPath.startsWith('/')) return null
  const host = rawHost.toLowerCase()
  if (!isValidHost(host)) return null
  const segResult = parseSegments(rawPath)
  if (!segResult) return null
  const { segments, hadGitSuffix } = segResult
  if (host === 'github.com' && segments.length === 2) {
    const ownerRepo = `${segments[0]}/${segments[1]}`
    const webBase = `https://github.com/${ownerRepo}`
    return {
      repoUrl: webBase,
      provider: 'github',
      ownerRepo,
      webBaseUrl: webBase,
      displayName: ownerRepo,
    }
  }
  if (host === 'gitlab.com' && segments.length >= 2) {
    const ownerRepo = segments.join('/')
    const webBase = `https://gitlab.com/${ownerRepo}`
    return {
      repoUrl: webBase,
      provider: 'gitlab',
      ownerRepo,
      webBaseUrl: webBase,
      displayName: ownerRepo,
    }
  }
  const cleanPath = segments.join('/')
  return {
    repoUrl: `${user}@${host}:${cleanPath}${hadGitSuffix ? '.git' : ''}`,
    provider: 'generic',
    ownerRepo: cleanPath,
    webBaseUrl: null,
    displayName: cleanPath,
  }
}

function extractCheckpointGit(
  checkpointOrGit?: Checkpoint | CheckpointGitSummary | null,
): CheckpointGitSummary | null {
  if (!checkpointOrGit) return null
  if ('manifest' in checkpointOrGit) {
    const m = checkpointOrGit.manifest
    return {
      repository: m.repository || '',
      base_commit: m.base_commit || '',
      git_branch: m.git_branch ?? null,
      git_dirty: m.git_dirty ?? null,
    }
  }
  return checkpointOrGit
}

export function resolveEffectiveGitContext(
  workspaceBinding?: GitBinding | null,
  checkpointOrGit?: Checkpoint | CheckpointGitSummary | null,
): ResolvedGitContext | null {
  const cpGit = extractCheckpointGit(checkpointOrGit)
  const cpCommit =
    cpGit?.base_commit && COMMIT_RE.test(cpGit.base_commit) ? cpGit.base_commit.toLowerCase() : null
  const cpBranch = cpGit?.git_branch || null
  const gitDirty = Boolean(cpGit?.git_dirty)

  if (workspaceBinding?.repo_url) {
    const parsed = parseGitRepoRef(workspaceBinding.repo_url)
    const provider = workspaceBinding.provider ?? parsed?.provider ?? 'generic'
    const ownerRepo = workspaceBinding.owner_repo ?? parsed?.ownerRepo ?? null
    const webBaseUrl =
      workspaceBinding.web_base_url !== undefined
        ? workspaceBinding.web_base_url
        : (parsed?.webBaseUrl ?? null)
    const displayName =
      workspaceBinding.display_name || ownerRepo || parsed?.displayName || workspaceBinding.repo_url
    const bindingCommit =
      workspaceBinding.commit && COMMIT_RE.test(workspaceBinding.commit)
        ? workspaceBinding.commit.toLowerCase()
        : null
    return {
      repoUrl: workspaceBinding.repo_url,
      provider,
      ownerRepo,
      displayName,
      webBaseUrl,
      // Prefer the checkpoint's own commit when present; else exploration git_binding.
      commit: cpCommit ?? bindingCommit,
      branch: workspaceBinding.branch ?? cpBranch,
      subdir: workspaceBinding.subdir ?? null,
      gitDirty,
      source: 'binding',
    }
  }

  if (cpGit?.repository) {
    const parsed = parseGitRepoRef(cpGit.repository)
    if (parsed) {
      return {
        repoUrl: parsed.repoUrl,
        provider: parsed.provider,
        ownerRepo: parsed.ownerRepo,
        displayName: parsed.displayName,
        webBaseUrl: parsed.webBaseUrl,
        commit: cpCommit,
        branch: cpBranch,
        subdir: null,
        gitDirty,
        source: 'checkpoint',
      }
    }
  }

  return null
}

export function gitProviderLabel(provider: GitProvider): string {
  if (provider === 'github') return 'GitHub'
  if (provider === 'gitlab') return 'GitLab'
  return 'Git'
}

function joinRepoPath(path: string, subdir?: string | null): string {
  const cleanPath = path.replace(/\\/g, '/').replace(/^\/+/, '')
  const cleanSub = (subdir || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
  return cleanSub ? `${cleanSub}/${cleanPath}` : cleanPath
}

function encodePathSegments(path: string): string {
  return path
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/')
}

export function formatGitRefLabel(
  path: string,
  options?: {
    commit?: string | null
    branch?: string | null
    lineStart?: number | null
    lineEnd?: number | null
    subdir?: string | null
  },
): string {
  const fullPath = joinRepoPath(path, options?.subdir)
  const commit =
    options?.commit && COMMIT_RE.test(options.commit)
      ? options.commit.slice(0, 7).toLowerCase()
      : null
  const ref = commit || options?.branch || null
  let label = ref ? `${fullPath}@${ref}` : fullPath
  const start = options?.lineStart
  const end = options?.lineEnd
  if (start != null && start >= 1) {
    if (end != null && end > start) {
      label += `#L${start}-L${end}`
    } else {
      label += `#L${start}`
    }
  }
  return label
}

export function buildWebBlobUrl(
  ctx: ResolvedGitContext | null | undefined,
  path: string,
  options?: {
    commit?: string | null
    branch?: string | null
    lineStart?: number | null
    lineEnd?: number | null
  },
): string | null {
  if (!ctx || (ctx.provider !== 'github' && ctx.provider !== 'gitlab') || !ctx.webBaseUrl) {
    return null
  }
  const fullPath = joinRepoPath(path, ctx.subdir)
  if (!fullPath) return null
  const overrideCommit =
    options?.commit && COMMIT_RE.test(options.commit) ? options.commit.toLowerCase() : null
  const ref = overrideCommit || ctx.commit || options?.branch || ctx.branch || 'HEAD'
  const encodedRef = encodePathSegments(ref)
  const encodedPath = encodePathSegments(fullPath)
  const start = options?.lineStart
  const end = options?.lineEnd
  if (ctx.provider === 'github') {
    let url = `${ctx.webBaseUrl}/blob/${encodedRef}/${encodedPath}`
    if (start != null && start >= 1) {
      url += end != null && end > start ? `#L${start}-L${end}` : `#L${start}`
    }
    return url
  }
  let url = `${ctx.webBaseUrl}/-/blob/${encodedRef}/${encodedPath}`
  if (start != null && start >= 1) {
    url += end != null && end > start ? `#L${start}-${end}` : `#L${start}`
  }
  return url
}

export function buildWebCommitUrl(
  ctx: ResolvedGitContext | null | undefined,
  commit?: string | null,
): string | null {
  if (!ctx || (ctx.provider !== 'github' && ctx.provider !== 'gitlab') || !ctx.webBaseUrl) {
    return null
  }
  const raw = commit ?? ctx.commit
  if (!raw || !COMMIT_RE.test(raw)) return null
  const sha = raw.toLowerCase()
  return ctx.provider === 'github'
    ? `${ctx.webBaseUrl}/commit/${sha}`
    : `${ctx.webBaseUrl}/-/commit/${sha}`
}

export function buildWebBranchUrl(
  ctx: ResolvedGitContext | null | undefined,
  branch?: string | null,
): string | null {
  if (!ctx || (ctx.provider !== 'github' && ctx.provider !== 'gitlab') || !ctx.webBaseUrl) {
    return null
  }
  const raw = branch ?? ctx.branch
  if (!raw) return null
  const encoded = encodePathSegments(raw)
  return ctx.provider === 'github'
    ? `${ctx.webBaseUrl}/tree/${encoded}`
    : `${ctx.webBaseUrl}/-/tree/${encoded}`
}
