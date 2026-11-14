import assert from "node:assert/strict"
import { existsSync } from "node:fs"
import { mkdtemp } from "node:fs/promises"
import { mkdir, readFile, readdir, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { DatabaseSync } from "node:sqlite"
import { test } from "node:test"
import { pathToFileURL } from "node:url"
import { applyImport, projectKey, scanImports } from "../src/native/importing.ts"

const temporary = existsSync("/tmp/opencode") ? "/tmp/opencode" : tmpdir()

async function temporaryDirectory(prefix: string) {
  return mkdtemp(join(temporary, prefix))
}

const encode = (directory: string) => directory.replace(/[^A-Za-z0-9]/g, "-")

async function fixture() {
  const root = await temporaryDirectory("markov-import-test-")
  const home = join(root, "home")
  const markovHome = join(root, "markov")
  const projects = join(root, "projects")
  const config = join(root, "config", "opencode")
  const data = join(root, "data", "opencode")

  for (const name of ["alpha", "beta", "gamma", "delta"]) await mkdir(join(projects, name), { recursive: true })
  await mkdir(config, { recursive: true })
  await writeFile(join(config, "opencode.jsonc"), '{\n  // MarkovStudio fixture\n  "model": "fixture/model",\n}\n')

  await mkdir(data, { recursive: true })
  const database = new DatabaseSync(join(data, "opencode.db"))
  database.exec(
    "CREATE TABLE project (id text primary key, worktree text not null, name text, time_active integer, time_archived integer)",
  )
  database
    .prepare("INSERT INTO project (id, worktree, name, time_active, time_archived) VALUES (?, ?, ?, ?, NULL)")
    .run("p1", join(projects, "delta"), "delta", 5)
  database
    .prepare("INSERT INTO project (id, worktree, name, time_active, time_archived) VALUES (?, ?, ?, ?, ?)")
    .run("p2", join(projects, "beta"), "archived", 9, 9)
  database.close()

  await mkdir(join(home, ".claude", "projects", encode(join(projects, "alpha"))), { recursive: true })
  await writeFile(join(home, ".claude", "projects", encode(join(projects, "alpha")), "one.jsonl"), "{}\n")
  await writeFile(
    join(home, ".claude.json"),
    JSON.stringify({
      projects: {
        [join(projects, "alpha")]: { lastSessionModified: 10 },
        [join(projects, "beta")]: {},
        [join(projects, "missing")]: {},
      },
    }),
  )
  await mkdir(join(home, ".gemini"), { recursive: true })
  await writeFile(
    join(home, ".gemini", "projects.json"),
    JSON.stringify({ projects: { [join(projects, "gamma")]: "gamma", [join(projects, "alpha")]: "alpha" } }),
  )
  await mkdir(join(home, ".gemini", "antigravity-cli"), { recursive: true })
  const antigravity = new DatabaseSync(join(home, ".gemini", "antigravity-cli", "conversation_summaries.db"))
  antigravity.exec(
    "CREATE TABLE conversation_summaries (conversation_id text, workspace_uris text, last_modified_time text)",
  )
  antigravity
    .prepare(
      "INSERT INTO conversation_summaries (conversation_id, workspace_uris, last_modified_time) VALUES (?, ?, ?)",
    )
    .run("c1", JSON.stringify([pathToFileURL(join(projects, "gamma")).href]), "2026-08-28 13:23:39.186537587+00:00")
  antigravity
    .prepare(
      "INSERT INTO conversation_summaries (conversation_id, workspace_uris, last_modified_time) VALUES (?, ?, ?)",
    )
    .run("c2", JSON.stringify([pathToFileURL(join(projects, "gamma")).href]), "2026-09-11 19:51:35.919345354+00:00")
  antigravity.close()

  return {
    root,
    home,
    markovHome,
    projects,
    env: {
      HOME: home,
      XDG_CONFIG_HOME: join(root, "config"),
      XDG_DATA_HOME: join(root, "data"),
    },
  }
}

test("import scanning reads project names and folders, never the other agent's data", async () => {
  const fixture_ = await fixture()
  const scan = scanImports({ home: fixture_.home, markovHome: fixture_.markovHome, env: fixture_.env })
  const opencode = scan.sources.find((source) => source.source === "opencode")
  const claude = scan.sources.find((source) => source.source === "claude")
  const antigravity = scan.sources.find((source) => source.source === "antigravity")

  assert.equal(scan.home, fixture_.markovHome)
  assert.equal(opencode?.detected, true)
  assert.equal(opencode?.config?.path, join(fixture_.root, "config", "opencode", "opencode.jsonc"))
  assert.deepEqual(
    opencode?.projects.map((project) => project.name),
    ["delta"],
  )
  assert.deepEqual(
    claude?.projects.map((project) => project.name),
    ["alpha", "beta"],
  )
  assert.equal(claude?.projects.find((project) => project.name === "alpha")?.sessions, 1)
  assert.deepEqual(
    antigravity?.projects.map((project) => project.name),
    ["gamma"],
  )
  assert.equal(antigravity?.projects[0]?.sessions, 2)
  assert.ok((antigravity?.projects[0]?.lastUsed ?? 0) > 0)
  assert.equal(scan.targetConfigExists, false)

  // One directory is offered once, even when another agent lists it too.
  const directories = scan.sources.flatMap((source) => source.projects.map((project) => project.directory))
  assert.equal(new Set(directories).size, directories.length)
  const serialized = JSON.stringify(scan)
  assert.equal(serialized.includes("archived"), false)
  assert.equal(serialized.includes("one.jsonl"), false)
})

test("import applies a configuration and only directories the scan offered", async () => {
  const fixture_ = await fixture()
  const scan = scanImports({ home: fixture_.home, markovHome: fixture_.markovHome, env: fixture_.env })
  const alpha = join(fixture_.projects, "alpha")
  const result = applyImport(
    {
      config: true,
      projects: [
        { source: "claude", directory: alpha },
        { source: "claude", directory: "/not/listed" },
      ],
    },
    scan,
    { markovHome: fixture_.markovHome, now: 1 },
  )

  const target = join(fixture_.markovHome, "engine", "config", "opencode", "opencode.jsonc")
  assert.equal(result.config?.path, target)
  assert.equal(existsSync(target), true)
  assert.equal(await readFile(target, "utf8"), '{\n  // MarkovStudio fixture\n  "model": "fixture/model",\n}\n')
  assert.deepEqual(result.projects, [{ source: "claude", directory: alpha }])
  const ledger: { projects: { directory: string }[] }[] = (
    await readFile(join(fixture_.markovHome, "imports", "imports.jsonl"), "utf8")
  )
    .trim()
    .split("\n")
    .map((line) => JSON.parse(line))
  const imported = ledger.flatMap((entry) => entry.projects.map((project) => project.directory))
  assert.deepEqual(imported, [alpha])
  assert.equal(
    ledger.some((entry) => JSON.stringify(entry).includes("/not/listed")),
    false,
  )

  const second = applyImport(
    { config: true, projects: [{ source: "opencode", directory: join(fixture_.projects, "delta") }] },
    scan,
    { markovHome: fixture_.markovHome, now: 2 },
  )
  assert.equal(second.config?.backup, `${target}.2.bak`)
  const backups = (await readdir(join(fixture_.markovHome, "engine", "config", "opencode"))).filter((name) =>
    name.endsWith(".bak"),
  )
  assert.deepEqual(backups, ["opencode.jsonc.2.bak"])
  assert.equal(
    scanImports({ home: fixture_.home, markovHome: fixture_.markovHome, env: fixture_.env }).targetConfigExists,
    true,
  )
})

test("a machine with no other agent reports no sources and imports no configuration", async () => {
  const root = await temporaryDirectory("markov-import-test-")
  const home = join(root, "home")
  await mkdir(home, { recursive: true })
  const scan = scanImports({ home, markovHome: join(root, "markov"), env: { HOME: home } })

  assert.equal(
    scan.sources.every((source) => !source.detected && source.projects.length === 0),
    true,
  )
  assert.throws(
    () => applyImport({ config: true }, scan, { markovHome: join(root, "markov") }),
    /OPENCODE_CONFIG_NOT_FOUND/,
  )
})

function writeProjectDatabase(file: string, directory: string, name: string) {
  const database = new DatabaseSync(file)

  database.exec(
    "CREATE TABLE project (id text primary key, worktree text not null, name text, time_active integer, time_archived integer)",
  )
  database
    .prepare("INSERT INTO project (id, worktree, name, time_active, time_archived) VALUES (?, ?, ?, ?, NULL)")
    .run("p1", directory, name, Date.now())
  database.close()
}

test("a custom OPENCODE_DB and the real Antigravity summaries are scanned", async () => {
  const fixture_ = await fixture()
  const custom = join(fixture_.root, "custom")
  await mkdir(custom, { recursive: true })
  writeProjectDatabase(join(custom, "opencode.db"), join(fixture_.projects, "delta"), "custom")
  const scan = scanImports({
    home: fixture_.home,
    markovHome: fixture_.markovHome,
    env: { ...fixture_.env, MARKOV_IMPORT_OPENCODE_DB: join(custom, "opencode.db") },
  })
  const opencode = scan.sources.find((source) => source.source === "opencode")

  assert.deepEqual(
    opencode?.projects.map((project) => project.directory),
    [join(fixture_.projects, "delta")],
  )
  assert.ok((scan.sources.find((source) => source.source === "antigravity")?.projects.length ?? 0) > 0)
})

test("an invalid OpenCode database leaves no copy in the import cache", async () => {
  const root = await temporaryDirectory("markov-import-test-")
  const home = join(root, "home")
  const markovHome = join(root, "markov")
  const data = join(root, "data", "opencode")

  await mkdir(home, { recursive: true })
  await mkdir(data, { recursive: true })
  await writeFile(join(data, "opencode.db"), "not a sqlite database")
  scanImports({ home, markovHome, env: { HOME: home, XDG_DATA_HOME: join(root, "data") } })

  assert.deepEqual(await readdir(join(markovHome, "imports", "cache")), [])
})

test("the Antigravity project list is the fallback when its summaries database is absent", async () => {
  const root = await temporaryDirectory("markov-import-test-")
  const home = join(root, "home")
  const project = join(root, "projects", "gamma")

  await mkdir(join(home, ".gemini"), { recursive: true })
  await mkdir(project, { recursive: true })
  await writeFile(join(home, ".gemini", "projects.json"), JSON.stringify({ projects: { [project]: "gamma" } }))
  const scan = scanImports({ home, markovHome: join(root, "markov"), env: { HOME: home } })
  const antigravity = scan.sources.find((source) => source.source === "antigravity")

  assert.equal(antigravity?.detected, true)
  assert.deepEqual(
    antigravity?.projects.map((item) => item.directory),
    [project],
  )
})

test("project keys compare Windows paths without case but keep POSIX paths case-sensitive", () => {
  assert.equal(projectKey("C:\\Repo", "win32"), projectKey("c:\\repo", "win32"))
  assert.notEqual(projectKey("/Data/Repo", "linux"), projectKey("/data/repo", "linux"))
})
