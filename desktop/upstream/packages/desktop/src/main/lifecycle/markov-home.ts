import fs from "node:fs"
import os from "node:os"
import path from "node:path"

/** MarkovStudio's own data root: settings, history, engine data and imports live here. */
export const MARKOV_HOME_ENV = "MARKOV_HOME"

export type MarkovLayout = {
  readonly home: string
  readonly desktop: string
  readonly engine: string
  readonly personal: string
  readonly imports: string
  readonly cache: string
}

/** The profile directory Electron used before MarkovStudio owned its home. */
// Chromium's caches and live files are not MarkovStudio state; copying them can block on Windows.
const PROFILE_ENTRIES = [
  "drafts.sqlite",
  "drafts.sqlite-wal",
  "drafts.sqlite-shm",
  "Preferences",
  "Local Storage",
  "Session Storage",
  "markovstudio",
]

export function resolveMarkovHome(input: { home: string; env?: NodeJS.ProcessEnv }): string {
  const override = (input.env ?? process.env)[MARKOV_HOME_ENV]?.trim()

  return override ? path.resolve(override) : path.join(input.home, ".markov")
}

const IMPORTED_OPENCODE = new Set(["OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG_CONTENT", "OPENCODE_DB"])

const DROPPED_SHELL = new Set(["MARKOV_HOME", "MARKOV_ENGINE_ROOT", "OPENCODE_TEST_HOME", "OPENCODE_DESKTOP_TEST_ROOT"])

/**
 * The login-shell probe must not re-inject paths that point MarkovStudio's engine at a real OpenCode
 * installation, or move the already resolved home. Its OpenCode locations are kept for the explicit import.
 */
export function sanitizeShellEnvironment(input: { shellEnv: Record<string, string> | null; env?: NodeJS.ProcessEnv }) {
  const env = input.env ?? process.env
  const imported: Record<string, string> = {}
  const adopt: Record<string, string> = {}

  for (const [key, value] of Object.entries(env))
    if (key.startsWith("MARKOV_IMPORT_") && value !== undefined) imported[key] = value

  for (const [key, value] of Object.entries(input.shellEnv ?? {})) {
    if (key.startsWith("MARKOV_IMPORT_") || DROPPED_SHELL.has(key)) continue

    if (IMPORTED_OPENCODE.has(key)) {
      imported[`MARKOV_IMPORT_${key}`] = value
      continue
    }

    adopt[key] = value
  }

  return { adopt, imported, markovHome: env.MARKOV_HOME }
}

/** The application data directory the previous profile lived in, without asking Electron before it is ready. */
export function appDataDirectory(input: { home?: string; env?: NodeJS.ProcessEnv; platform?: NodeJS.Platform } = {}) {
  const env = input.env ?? process.env
  const home = input.home ?? env.HOME ?? os.homedir()
  const platform = input.platform ?? process.platform

  if (platform === "win32") return env.APPDATA?.trim() || path.join(home, "AppData", "Roaming")

  if (platform === "darwin") return path.join(home, "Library", "Application Support")

  return env.XDG_CONFIG_HOME?.trim() || path.join(home, ".config")
}

export function markovLayout(home: string): MarkovLayout {
  return {
    home,
    desktop: path.join(home, "desktop"),
    engine: path.join(home, "engine"),
    personal: path.join(home, "personal"),
    imports: path.join(home, "imports"),
    cache: path.join(home, "imports", "cache"),
  }
}

function copyFileIfMissing(source: string, target: string): boolean {
  if (fs.existsSync(target)) return false

  try {
    fs.mkdirSync(path.dirname(target), { recursive: true })
    fs.copyFileSync(source, target)

    return true
  } catch {
    // A live or protected file is not worth blocking the first launch for.
    return false
  }
}

function copyTree(source: string, target: string): boolean {
  let stat: fs.Stats

  try {
    stat = fs.lstatSync(source)
  } catch {
    return false
  }

  if (stat.isSymbolicLink()) return false

  if (stat.isFile()) return copyFileIfMissing(source, target)

  if (!stat.isDirectory()) return false

  let copied = false

  try {
    fs.mkdirSync(target, { recursive: true })

    for (const entry of fs.readdirSync(source, { withFileTypes: true })) {
      if (entry.isSymbolicLink()) continue
      copied = copyTree(path.join(source, entry.name), path.join(target, entry.name)) || copied
    }
  } catch {
    return copied
  }

  return copied
}

/**
 * Copies the previous MarkovStudio profile into the new home once. The old profile stays in place, so a
 * failed or unwanted migration is a copy, not a loss, and profiles from an installed OpenCode are untouched.
 */
export function migrateProfile(input: {
  layout: MarkovLayout
  appData: string
  appId: string
  now?: number
}): { profile: boolean; personal: boolean; source: string } | undefined {
  const source = path.join(input.appData, input.appId)

  if (!fs.existsSync(source)) return undefined

  const marker = path.join(input.layout.home, "migration.json")

  if (fs.existsSync(marker)) return undefined

  let profile = false

  for (const entry of PROFILE_ENTRIES) {
    const from = path.join(source, entry)

    if (!fs.existsSync(from)) continue
    profile = copyTree(from, path.join(input.layout.desktop, entry)) || profile
  }

  const personal = copyTree(path.join(source, "markovstudio", "personal"), input.layout.personal)

  if (!profile && !personal) return undefined

  fs.writeFileSync(
    marker,
    JSON.stringify({ version: 1, source, profile, personal, at: input.now ?? Date.now() }, null, 2),
    { mode: 0o600 },
  )

  return { profile, personal, source }
}

/** Creates the MarkovStudio home and migrates the previous profile when one exists. */
export function prepareMarkovHome(input: {
  home: string
  appData: string
  appId: string
  env?: NodeJS.ProcessEnv
  now?: number
}) {
  const layout = markovLayout(resolveMarkovHome({ home: input.home, env: input.env }))

  for (const directory of [layout.home, layout.desktop, layout.engine, layout.personal, layout.imports, layout.cache])
    fs.mkdirSync(directory, { recursive: true })

  return {
    layout,
    migrated: migrateProfile({
      layout,
      appData: input.appData,
      appId: input.appId,
      now: input.now,
    }),
  }
}
