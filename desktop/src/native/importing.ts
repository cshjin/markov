import {
  appendFileSync,
  chmodSync,
  copyFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
} from "node:fs"
import { randomUUID } from "node:crypto"
import { basename, isAbsolute, join, resolve } from "node:path"
import { DatabaseSync } from "node:sqlite"
import { fileURLToPath } from "node:url"
import { Option, Schema } from "effect"

export type ImportSource = "opencode" | "claude" | "antigravity"

export type ScannedProject = {
  readonly source: ImportSource
  readonly directory: string
  readonly name: string
  readonly lastUsed?: number
  readonly sessions?: number
}

export type ScannedConfig = { readonly path: string; readonly format: "json" | "jsonc" }

export type SourceScan = {
  readonly source: ImportSource
  readonly label: string
  readonly detected: boolean
  readonly config?: ScannedConfig
  readonly projects: readonly ScannedProject[]
  readonly note?: string
}

export type ImportScan = {
  /** MarkovStudio's own home: where configuration and import history are written. */
  readonly home: string
  /** A MarkovStudio configuration already exists and would be backed up and replaced. */
  readonly targetConfigExists: boolean
  readonly sources: readonly SourceScan[]
}

export type ImportRequest = {
  readonly config?: boolean
  readonly projects?: readonly { readonly source: string; readonly directory: string }[]
}

export type ImportResult = {
  readonly config?: { readonly path: string; readonly backup?: string }
  readonly projects: readonly { readonly source: ImportSource; readonly directory: string }[]
  readonly ledger: string
}

export const ImportRequestSchema = Schema.Struct({
  config: Schema.optional(Schema.Boolean),
  projects: Schema.optional(
    Schema.Array(
      Schema.Struct({
        source: Schema.String.check(Schema.isMaxLength(40)),
        directory: Schema.String.check(Schema.isMinLength(1), Schema.isMaxLength(4000)),
      }),
    ).check(Schema.isMaxLength(500)),
  ),
})

const LIMIT = 500

const ANTIGRAVITY_LIMIT = 2000

const MAX_JSON = 20 * 1024 * 1024

const MAX_CONFIG = 2 * 1024 * 1024

const SKIP_LABEL = "No project database was found."

const LABELS: Record<ImportSource, string> = {
  opencode: "OpenCode",
  claude: "Claude Code",
  antigravity: "Antigravity",
}

const ProjectRow = Schema.Struct({
  worktree: Schema.String,
  name: Schema.NullOr(Schema.String),
  time_active: Schema.NullOr(Schema.Number),
})

function directoryExists(value: string): boolean {
  try {
    return statSync(value).isDirectory()
  } catch {
    return false
  }
}

function readJson(file: string): typeof Schema.Json.Type | undefined {
  try {
    if (statSync(file).size > MAX_JSON) return undefined

    return Option.getOrUndefined(Schema.decodeUnknownOption(Schema.Json)(JSON.parse(readFileSync(file, "utf8"))))
  } catch {
    return undefined
  }
}

function record(value: typeof Schema.Json.Type | undefined) {
  return Option.getOrUndefined(Schema.decodeUnknownOption(Schema.Record(Schema.String, Schema.Json))(value))
}

function nameOf(directory: string): string {
  return basename(directory) || directory
}

function homeOf(env: NodeJS.ProcessEnv, home: string): string {
  return env.HOME || env.USERPROFILE || home
}

/** OpenCode's configuration file is imported explicitly; its project list is read from its database. */
export function opencodeConfig(env: NodeJS.ProcessEnv, home: string): ScannedConfig | undefined {
  const configHome = env.XDG_CONFIG_HOME || join(home, ".config")
  const configured = env.MARKOV_IMPORT_OPENCODE_CONFIG ?? env.OPENCODE_CONFIG
  const configDir = env.MARKOV_IMPORT_OPENCODE_CONFIG_DIR ?? env.OPENCODE_CONFIG_DIR ?? join(configHome, "opencode")

  const candidates = [configured, join(configDir, "opencode.jsonc"), join(configDir, "opencode.json")].filter(
    (value): value is string => !!value,
  )

  for (const candidate of candidates) {
    try {
      if (!statSync(candidate).isFile() || statSync(candidate).size > MAX_CONFIG) continue
    } catch {
      continue
    }

    return { path: candidate, format: candidate.toLowerCase().endsWith(".jsonc") ? "jsonc" : "json" }
  }

  return undefined
}

function opencodeData(env: NodeJS.ProcessEnv, home: string): string {
  const dataHome = env.XDG_DATA_HOME || join(home, ".local", "share")

  return join(dataHome, "opencode")
}

/** Deduplicate and match directories the way the host platform compares them, while keeping display paths. */
export function projectKey(directory: string, platform: NodeJS.Platform = process.platform): string {
  const resolved = resolve(directory)

  return platform === "win32" ? resolved.toLowerCase() : resolved
}

function engineConfigTarget(home: string): string | undefined {
  const directory = join(home, "engine", "config", "opencode")

  return ["opencode.json", "opencode.jsonc"].map((name) => join(directory, name)).find((file) => existsSync(file))
}

function opencodeDatabases(env: NodeJS.ProcessEnv, home: string): string[] {
  const dataDir = opencodeData(env, home)
  const custom = env.MARKOV_IMPORT_OPENCODE_DB

  const names = [
    "opencode.db",
    "opencode-next.db",
    "opencode-dev.db",
    "opencode-beta.db",
    "opencode-latest.db",
    "opencode-prod.db",
  ]

  const files = names.map((name) => join(dataDir, name))

  if (custom && custom !== ":memory:")
    files.unshift(isAbsolute(custom) ? custom : resolve(dataDir, custom))

  return [...new Set(files)]
    .filter((file) => existsSync(file))
    .sort((left, right) => {
      try {
        return statSync(right).mtimeMs - statSync(left).mtimeMs
      } catch {
        return 0
      }
    })
}

/** A running agent may hold its database; read a private copy and remove it before returning. */
function queryWithCopy<T>(
  file: string,
  cache: string,
  query: (file: string) => T | undefined,
): T | undefined {
  const direct = query(file)

  if (direct !== undefined) return direct

  let copy: string | undefined

  try {
    mkdirSync(cache, { recursive: true })
    copy = join(cache, `import-${randomUUID()}.db`)
    copyFileSync(file, copy)

    for (const suffix of ["-wal", "-shm"]) if (existsSync(file + suffix)) copyFileSync(file + suffix, copy + suffix)

    return query(copy)
  } catch {
    return undefined
  } finally {
    if (copy)
      for (const suffix of ["", "-wal", "-shm"]) {
        try {
          rmSync(copy + suffix, { force: true })
        } catch {
          // A copy that another process still holds is left to the operating system.
        }
      }
  }
}

function queryProjects(file: string): readonly ScannedProject[] | undefined {
  let database: DatabaseSync | undefined

  try {
    database = new DatabaseSync(file, { readOnly: true })

    const table = database.prepare("select name from sqlite_master where type = 'table' and name = 'project'").get()

    if (!table) return undefined

    const rows = Schema.decodeUnknownSync(Schema.Array(ProjectRow))(
      database
        .prepare(
          "select worktree, name, time_active from project where time_archived is null order by time_active desc limit ?",
        )
        .all(LIMIT),
    )

    return rows
      .filter((row) => directoryExists(row.worktree))
      .map((row) => ({
        source: "opencode" as const,
        directory: row.worktree,
        name: row.name || nameOf(row.worktree),
        lastUsed: row.time_active ?? undefined,
      }))
  } catch {
    return undefined
  } finally {
    database?.close()
  }
}

function sqliteProjects(env: NodeJS.ProcessEnv, home: string, cache: string): readonly ScannedProject[] {
  for (const candidate of opencodeDatabases(env, home)) {
    const found = queryWithCopy(candidate, cache, queryProjects)

    if (found) return found
  }

  return []
}

function readOpenCode(env: NodeJS.ProcessEnv, home: string, cache: string): SourceScan {
  const config = opencodeConfig(env, home)
  const projects = sqliteProjects(env, home, cache)

  return {
    source: "opencode",
    label: LABELS.opencode,
    detected: !!config || projects.length > 0,
    config,
    projects,
    note: projects.length || config ? undefined : SKIP_LABEL,
  }
}

/** Claude Code keeps its project list beside the configuration and each conversation as JSONL. */
function readClaude(env: NodeJS.ProcessEnv, home: string): SourceScan {
  const configDir = env.CLAUDE_CONFIG_DIR || join(home, ".claude")

  const candidates = env.CLAUDE_CONFIG_DIR
    ? [join(configDir, ".claude.json"), join(home, ".claude.json")]
    : [join(home, ".claude.json")]

  const file = candidates.find((candidate) => existsSync(candidate))
  const data = file ? record(readJson(file)) : undefined
  const projects = record(data?.projects)
  const transcripts = join(configDir, "projects")

  const found: ScannedProject[] = []

  for (const [directory, value] of Object.entries(projects ?? {})) {
    if (!directoryExists(directory)) continue
    const meta = record(value)
    const sessions = countTranscripts(transcripts, directory)
    const lastUsed = Option.getOrUndefined(Schema.decodeUnknownOption(Schema.Number)(meta?.lastSessionModified))

    found.push({
      source: "claude",
      directory,
      name: nameOf(directory),
      lastUsed,
      sessions,
    })
  }

  return {
    source: "claude",
    label: LABELS.claude,
    detected: !!file,
    projects: found.sort(byRecent),
    note: file ? undefined : "No Claude Code configuration was found.",
  }
}

function countTranscripts(root: string, directory: string): number | undefined {
  const encodings = [
    directory.replace(/[^A-Za-z0-9]/g, "-"),
    directory.replace(/[/\\:]/g, "-"),
    directory.replace(/[/\\]/g, "-"),
  ]

  for (const encoded of encodings) {
    try {
      const entries = readdirSync(join(root, encoded))

      return entries.filter((entry) => entry.endsWith(".jsonl")).length
    } catch {
      continue
    }
  }

  return undefined
}

type AntigravityProject = {
  readonly directory: string
  readonly name: string
  readonly lastUsed?: number
  readonly sessions?: number
}

const AntigravityRow = Schema.Struct({
  workspace_uris: Schema.String,
  last_modified_time: Schema.String,
})

function workspaceUris(value: string): readonly string[] {
  try {
    return Option.getOrUndefined(Schema.decodeUnknownOption(Schema.Array(Schema.String))(JSON.parse(value))) ?? []
  } catch {
    return []
  }
}

function modifiedTime(value: string): number | undefined {
  const time = Date.parse(value.replace(" ", "T").replace(/(\.\d{3})\d+/, "$1"))

  return Number.isFinite(time) ? time : undefined
}

/** Antigravity records conversations, their workspaces and recency in conversation_summaries.db. */
function antigravityDatabaseProjects(file: string): ReadonlyMap<string, AntigravityProject> | undefined {
  let database: DatabaseSync | undefined

  try {
    database = new DatabaseSync(file, { readOnly: true })

    const rows = Schema.decodeUnknownSync(Schema.Array(AntigravityRow))(
      database
        .prepare("select workspace_uris, last_modified_time from conversation_summaries limit ?")
        .all(ANTIGRAVITY_LIMIT),
    )

    const found = new Map<string, AntigravityProject>()

    for (const row of rows) {
      const lastUsed = modifiedTime(row.last_modified_time)
      const seen = new Set<string>()

      for (const uri of workspaceUris(row.workspace_uris)) {
        let directory: string

        try {
          const url = new URL(uri)

          if (url.protocol !== "file:") continue
          directory = fileURLToPath(url)
        } catch {
          continue
        }

        if (!directoryExists(directory)) continue
        const key = projectKey(directory)

        if (seen.has(key)) continue
        seen.add(key)
        const current = found.get(key) ?? { directory, name: nameOf(directory), sessions: 0 }

        found.set(key, {
          ...current,
          sessions: (current.sessions ?? 0) + 1,
          lastUsed: lastUsed && (!current.lastUsed || lastUsed > current.lastUsed) ? lastUsed : current.lastUsed,
        })
      }
    }

    return found
  } catch {
    return undefined
  } finally {
    database?.close()
  }
}

function readAntigravity(env: NodeJS.ProcessEnv, home: string, cache: string): SourceScan {
  const root = env.GEMINI_HOME || join(home, ".gemini")

  const databases = [
    join(root, "antigravity-cli", "conversation_summaries.db"),
    join(root, "antigravity", "conversation_summaries.db"),
  ].filter((file) => existsSync(file))

  const found = new Map<string, AntigravityProject>()

  for (const file of databases) {
    const rows = queryWithCopy(file, cache, antigravityDatabaseProjects)

    if (rows) for (const [key, project] of rows) found.set(key, project)
  }

  const projectsFile = join(root, "projects.json")
  const fallback = record(record(readJson(projectsFile))?.projects)

  if (found.size === 0 && fallback) {
    for (const [directory, value] of Object.entries(fallback)) {
      if (!directoryExists(directory)) continue
      const name = Option.getOrUndefined(Schema.decodeUnknownOption(Schema.String)(value)) || nameOf(directory)
      const lastUsed = modified(join(root, "history", name)) ?? modified(join(root, "history", nameOf(directory)))

      found.set(projectKey(directory), { directory, name, lastUsed })
    }
  }

  const detected = databases.length > 0 || existsSync(projectsFile)

  return {
    source: "antigravity",
    label: LABELS.antigravity,
    detected,
    projects: [...found.values()]
      .map((project) => ({ source: "antigravity" as const, ...project }))
      .sort(byRecent),
    note: detected ? undefined : "No Antigravity project list was found.",
  }
}

function modified(directory: string): number | undefined {
  try {
    return statSync(directory).mtimeMs
  } catch {
    return undefined
  }
}

function byRecent(left: ScannedProject, right: ScannedProject): number {
  return (right.lastUsed ?? 0) - (left.lastUsed ?? 0) || left.name.localeCompare(right.name)
}

function uniqueAcross(sources: readonly SourceScan[]): SourceScan[] {
  const seen = new Set<string>()

  return sources.map((source) => ({
    ...source,
    projects: source.projects.filter((project) => {
      const key = projectKey(project.directory)

      if (seen.has(key)) return false
      seen.add(key)

      return true
    }),
  }))
}

/** Reads project names and folders only; conversations and credentials stay in the other application. */
export function scanImports(options: { home: string; markovHome: string; env?: NodeJS.ProcessEnv }): ImportScan {
  const env = options.env ?? process.env
  const cache = join(options.markovHome, "imports", "cache")

  const sources = uniqueAcross([
    readOpenCode(env, homeOf(env, options.home), cache),
    readClaude(env, homeOf(env, options.home)),
    readAntigravity(env, homeOf(env, options.home), cache),
  ])

  return {
    home: options.markovHome,
    targetConfigExists: engineConfigTarget(options.markovHome) !== undefined,
    sources,
  }
}

function ledgerFile(home: string): string {
  const directory = join(home, "imports")

  mkdirSync(directory, { recursive: true })

  return join(directory, "imports.jsonl")
}

type LedgerEntry = {
  readonly at: number
  readonly config?: { readonly source?: string; readonly target: string; readonly backup?: string }
  readonly projects: readonly { readonly source: ImportSource; readonly directory: string }[]
  readonly sources: readonly ImportSource[]
}

function writeLedger(home: string, entry: LedgerEntry): string {
  const file = ledgerFile(home)

  try {
    if (statSync(file).size > 5 * 1024 * 1024) renameSync(file, join(home, "imports", `imports-${Date.now()}.jsonl`))
  } catch {
    // A missing ledger is the normal first import.
  }

  appendFileSync(file, JSON.stringify(entry) + "\n", { mode: 0o600 })

  return file
}

/** Copies the chosen OpenCode configuration and records what the desktop added to the home list. */
export function applyImport(
  request: ImportRequest,
  scan: ImportScan,
  options: { markovHome: string; now?: number },
): ImportResult {
  const opencode = scan.sources.find((source) => source.source === "opencode")
  const at = options.now ?? Date.now()
  let config: ImportResult["config"]
  const imported: { source: ImportSource; directory: string }[] = []

  if (request.config) {
    if (!opencode?.config) throw new Error("OPENCODE_CONFIG_NOT_FOUND")
    const source = opencode.config
    let size = 0

    try {
      size = statSync(source.path).size
    } catch {
      throw new Error("OPENCODE_CONFIG_UNREADABLE")
    }

    if (size <= 0 || size > MAX_CONFIG) throw new Error("OPENCODE_CONFIG_UNREADABLE")

    const directory = join(options.markovHome, "engine", "config", "opencode")
    mkdirSync(directory, { recursive: true })
    const name = basename(source.path)
    const target = join(directory, name)
    let backup: string | undefined

    if (resolve(source.path) !== resolve(target)) {
      if (existsSync(target)) {
        backup = `${target}.${at}.bak`
        renameSync(target, backup)
      }

      // The engine would otherwise merge a stale format; keep one configuration file in the MarkovStudio home.
      const other = name.toLowerCase().endsWith(".jsonc") ? "opencode.json" : "opencode.jsonc"

      if (existsSync(join(directory, other))) renameSync(join(directory, other), join(directory, `${other}.${at}.bak`))

      copyFileSync(source.path, target)

      try {
        chmodSync(target, 0o600)
      } catch {
        // Permissions are best effort on platforms without POSIX modes.
      }
    }

    config = { path: target, backup }
  }

  const allowed = new Map(
    scan.sources.flatMap((source) => source.projects.map((project) => [projectKey(project.directory), project])),
  )

  for (const project of request.projects ?? []) {
    const match = allowed.get(projectKey(project.directory))

    if (match) imported.push({ source: match.source, directory: match.directory })
  }

  const ledger = writeLedger(options.markovHome, {
    at,
    config: config ? { source: opencode?.config?.path, target: config.path, backup: config.backup } : undefined,
    projects: imported,
    sources: scan.sources.filter((source) => source.detected).map((source) => source.source),
  })

  return { config, projects: imported, ledger }
}
