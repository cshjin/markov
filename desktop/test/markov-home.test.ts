import assert from "node:assert/strict"
import { existsSync, mkdirSync, writeFileSync } from "node:fs"
import { mkdtemp, readFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { test } from "node:test"
import {
  engineEnvironment,
  engineServiceFile,
  markovLayout,
  prepareMarkovHome,
  resolveMarkovHome,
} from "../upstream/packages/desktop/src/main/lifecycle/markov-home.ts"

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

test("the layout keeps settings, engine data, personal research and imports apart", () => {
  const layout = markovLayout(join("/data", "markov"))

  assert.equal(layout.desktop, join("/data", "markov", "desktop"))
  assert.equal(layout.personal, join("/data", "markov", "personal"))
  assert.equal(layout.cache, join("/data", "markov", "imports", "cache"))
  const env = engineEnvironment(layout)
  assert.equal(env.XDG_DATA_HOME, join("/data", "markov", "engine", "data"))
  assert.equal(env.XDG_CONFIG_HOME, join("/data", "markov", "engine", "config"))
  assert.equal(env.XDG_STATE_HOME, join("/data", "markov", "engine", "state"))
  assert.equal(env.TMPDIR, join("/data", "markov", "engine", "tmp"))
  assert.equal(engineServiceFile(layout), join("/data", "markov", "engine", "state", "opencode", "service.json"))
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
