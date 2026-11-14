import fs from "node:fs"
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
const PROFILE_SKIP = new Set([
  "Cache",
  "Code Cache",
  "GPUCache",
  "DawnCache",
  "DawnGraphiteCache",
  "DawnWebGPUCache",
  "ShaderCache",
  "GrShaderCache",
  "GraphiteDawnCache",
  "compile-cache",
  "logs",
  "Crashpad",
  "SingletonCookie",
  "SingletonLock",
  "SingletonSocket",
])

export function resolveMarkovHome(input: { home: string; env?: NodeJS.ProcessEnv }): string {
  const override = (input.env ?? process.env)[MARKOV_HOME_ENV]?.trim()

  return override ? path.resolve(override) : path.join(input.home, ".markov")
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

/**
 * The bundled OpenCode engine is an official binary, so it moves by its XDG roots. Only the engine
 * process receives these; commands run outside MarkovStudio keep the user's own directories.
 */
export function engineEnvironment(layout: MarkovLayout) {
  const root = layout.engine
  const tmp = path.join(root, "tmp")

  return {
    XDG_DATA_HOME: path.join(root, "data"),
    XDG_CONFIG_HOME: path.join(root, "config"),
    XDG_STATE_HOME: path.join(root, "state"),
    XDG_CACHE_HOME: path.join(root, "cache"),
    TMPDIR: tmp,
    TMP: tmp,
    TEMP: tmp,
  }
}

/** The engine's registration file, under the isolated state root. */
export function engineServiceFile(layout: MarkovLayout): string {
  return path.join(layout.engine, "state", "opencode", "service.json")
}

/** Copy entries that do not exist yet; an interrupted migration resumes without overwriting work. */
function copyMissing(source: string, target: string): boolean {
  if (!fs.existsSync(source)) return false
  fs.mkdirSync(target, { recursive: true })
  let copied = false

  for (const entry of fs.readdirSync(source, { withFileTypes: true })) {
    if (PROFILE_SKIP.has(entry.name)) continue
    const from = path.join(source, entry.name)
    const to = path.join(target, entry.name)

    if (fs.existsSync(to)) continue
    fs.cpSync(from, to, { recursive: true, force: false, errorOnExist: false })
    copied = true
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

  const profile = copyMissing(source, input.layout.desktop)
  // The personal research service lived under userData/markovstudio/personal before it moved next to the profile.
  const personal = copyMissing(path.join(source, "markovstudio", "personal"), input.layout.personal)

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
