import assert from "node:assert/strict"
import { existsSync, mkdirSync, writeFileSync } from "node:fs"
import { mkdtemp, readFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { test } from "node:test"
import {
  markovLayout,
  prepareMarkovHome,
  resolveMarkovHome,
  sanitizeShellEnvironment,
} from "../upstream/packages/desktop/src/main/lifecycle/markov-home.ts"
import { activeMarkovEngine, markovEngine } from "../upstream/packages/desktop/src/main/service/markov-engine.ts"

const appId = "org.markovstudio.desktop"
const temporary = existsSync("/tmp/opencode") ? "/tmp/opencode" : tmpdir()

async function temporaryDirectory(prefix: string) {
  return mkdtemp(join(temporary, prefix))
}

test("the Markov home is ~/.markov unless MARKOV_HOME overrides it", () => {
  assert.equal(resolveMarkovHome({ home: "/home/researcher", env: {} }), join("/home/researcher", ".markov"))
  assert.equal(
    resolveMarkovHome({ home: "/home/researcher", env: { MARKOV_HOME: "/data/markov" } }),
    resolve("/data/markov"),
  )
})

test("the shell environment cannot re-inject OpenCode paths or move the resolved home", () => {
  const result = sanitizeShellEnvironment({
    shellEnv: {
      PATH: "/usr/bin",
      XDG_CONFIG_HOME: "/home/researcher/.config",
      MARKOV_HOME: "/tmp/evil",
      MARKOV_IMPORT_OPENCODE_DB: "/tmp/evil.db",
      MARKOV_ENGINE_ROOT: "/tmp/engine",
      OPENCODE_DB: "/home/researcher/real.db",
      OPENCODE_CONFIG: "/home/researcher/config.json",
      OPENCODE_CONFIG_DIR: "/home/researcher/config",
      OPENCODE_CONFIG_CONTENT: "{}",
      OPENCODE_TEST_HOME: "/tmp/home",
    },
    env: {
      MARKOV_HOME: "/home/researcher/.markov",
      MARKOV_IMPORT_OPENCODE_DB: "/home/researcher/old.db",
      PATH: "/bin",
    },
  })

  assert.deepEqual(result.adopt, { PATH: "/usr/bin", XDG_CONFIG_HOME: "/home/researcher/.config" })
  assert.equal(result.markovHome, "/home/researcher/.markov")
  assert.equal(result.imported.MARKOV_IMPORT_OPENCODE_DB, "/home/researcher/real.db")
  assert.equal(result.imported.MARKOV_IMPORT_OPENCODE_CONFIG, "/home/researcher/config.json")
  assert.equal(result.imported.MARKOV_IMPORT_OPENCODE_CONFIG_DIR, "/home/researcher/config")
  assert.equal(result.imported.MARKOV_IMPORT_OPENCODE_CONFIG_CONTENT, "{}")
  assert.equal(Object.hasOwn(result.adopt, "MARKOV_HOME"), false)
  assert.equal(Object.hasOwn(result.adopt, "OPENCODE_DB"), false)
})

test("the layout keeps settings, engine data, personal research and imports apart", () => {
  const layout = markovLayout(join("/data", "markov"))

  assert.equal(layout.desktop, join("/data", "markov", "desktop"))
  assert.equal(layout.personal, join("/data", "markov", "personal"))
  assert.equal(layout.cache, join("/data", "markov", "imports", "cache"))
  const engine = markovEngine(join("/data", "markov"))
  assert.ok(engine)
  assert.equal(engine.file, join("/data", "markov", "engine", "state", "opencode", "service.json"))
  assert.equal(engine.env.MARKOV_ENGINE_ROOT, join("/data", "markov", "engine"))
  assert.equal(engine.env.OPENCODE_CONFIG_DIR, join("/data", "markov", "engine", "config", "opencode"))
  assert.equal(engine.env.OPENCODE_DB, join("/data", "markov", "engine", "data", "opencode", "opencode.db"))
  for (const key of ["XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "TMPDIR", "TMP", "TEMP"])
    assert.equal(Object.hasOwn(engine.env, key), false)
})

test("preparation copies the previous MarkovStudio profile once and leaves OpenCode alone", async () => {
  const root = await temporaryDirectory("markov-home-test-")
  const home = join(root, "home")
  const appData = join(root, "appData")
  const old = join(appData, appId)
  mkdirSync(join(old, "markovstudio", "personal"), { recursive: true })
  mkdirSync(join(old, "Cache"), { recursive: true })
  writeFileSync(join(old, "drafts.sqlite"), "profile")
  writeFileSync(join(old, "Cache", "cached"), "skip")
  writeFileSync(join(old, "markovstudio", "personal", "identity.json"), '{"user_id":"u"}')

  const first = prepareMarkovHome({ home, appData, appId, env: {}, now: 1 })
  const layout = markovLayout(join(home, ".markov"))

  assert.deepEqual(first.layout, layout)
  assert.deepEqual(first.migrated, { profile: true, personal: true, source: old })
  assert.equal(await readFile(join(layout.desktop, "drafts.sqlite"), "utf8"), "profile")
  assert.equal(await readFile(join(layout.personal, "identity.json"), "utf8"), '{"user_id":"u"}')
  assert.equal(existsSync(join(layout.desktop, "Cache")), false)
  const marker = JSON.parse(await readFile(join(layout.home, "migration.json"), "utf8"))
  assert.equal(marker.source, old)
  assert.equal(marker.profile, true)

  // Later launches keep the moved profile: new files in the old directory are not imported again.
  writeFileSync(join(old, "later.sqlite"), "later")
  const second = prepareMarkovHome({ home, appData, appId, env: {}, now: 2 })
  assert.equal(second.migrated, undefined)
  assert.equal(existsSync(join(layout.desktop, "later.sqlite")), false)
})

test("a new installation creates the home without a migration marker", async () => {
  const root = await temporaryDirectory("markov-home-test-")
  const result = prepareMarkovHome({
    home: join(root, "home"),
    appData: join(root, "appData"),
    appId,
    env: { MARKOV_HOME: join(root, "custom") },
    now: 1,
  })

  assert.equal(result.layout.home, join(root, "custom"))
  assert.equal(result.migrated, undefined)
  for (const directory of [result.layout.desktop, result.layout.engine, result.layout.personal, result.layout.imports])
    assert.equal(existsSync(directory), true)
  assert.equal(existsSync(join(result.layout.home, "migration.json")), false)
})

test("activeMarkovEngine yields to unpackaged dev overrides while packaged builds own routing", () => {
  const home = join("/data", "markov")

  assert.equal(activeMarkovEngine({ packaged: false, env: { MARKOV_HOME: home } })?.home, home)
  assert.equal(activeMarkovEngine({ packaged: true, env: { MARKOV_HOME: home } })?.home, home)
  assert.equal(activeMarkovEngine({ packaged: false, env: {} }), undefined)
  assert.equal(
    activeMarkovEngine({ packaged: false, env: { MARKOV_HOME: home, OPENCODE_DESKTOP_REUSE_SERVER: "1" } }),
    undefined,
  )
  assert.equal(
    activeMarkovEngine({ packaged: false, env: { MARKOV_HOME: home, OPENCODE_DESKTOP_ISOLATED_SERVER: "1" } }),
    undefined,
  )
  assert.equal(
    activeMarkovEngine({ packaged: false, env: { MARKOV_HOME: home, OPENCODE_DESKTOP_SERVER_CHANNEL: "local" } }),
    undefined,
  )
  // Packaged builds always own MarkovStudio's engine and ignore unpackaged development overrides.
  assert.equal(
    activeMarkovEngine({ packaged: true, env: { MARKOV_HOME: home, OPENCODE_DESKTOP_SERVER_CHANNEL: "local" } })?.home,
    home,
  )
  assert.equal(
    activeMarkovEngine({
      packaged: true,
      env: {
        MARKOV_HOME: home,
        OPENCODE_DESKTOP_REUSE_SERVER: "1",
        OPENCODE_DESKTOP_ISOLATED_SERVER: "1",
        OPENCODE_DESKTOP_SERVER_CHANNEL: "local",
      },
    })?.home,
    home,
  )
})

test("activeMarkovEngine does not read ambient process.env.MARKOV_HOME when an explicit env omits it", () => {
  const previous = process.env.MARKOV_HOME
  process.env.MARKOV_HOME = join("/ambient", "markov")
  try {
    assert.equal(activeMarkovEngine({ packaged: false, env: {} }), undefined)
    assert.equal(activeMarkovEngine({ packaged: true, env: {} }), undefined)
    assert.equal(activeMarkovEngine({ packaged: true, env: { MARKOV_HOME: "   " } }), undefined)
  } finally {
    if (previous === undefined) delete process.env.MARKOV_HOME
    else process.env.MARKOV_HOME = previous
  }
})
