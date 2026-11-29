// Packaged production builds turn off the Node inspector and remote debugging (Electron fuses since OpenCode
// 2.4), so no test can drive their windows. This launches the package and checks what it starts by itself: the
// bundled engine and its data under the Markov home, away from the host's OpenCode. smoke-desktop.mjs drives the
// interface on the unpackaged build.
import { copyFile, mkdir, readFile, rm, writeFile } from "node:fs/promises"
import { existsSync } from "node:fs"
import { dirname, join, resolve } from "node:path"
import { spawn } from "node:child_process"
import assert from "node:assert/strict"
import { setTimeout } from "node:timers/promises"
import { bounded, command, fixtureModel, isolatedEnvironment, temporaryDirectory } from "./native-fixture.mjs"

const root = resolve(import.meta.dirname, "../..")
const pinned = JSON.parse(await readFile(join(root, "desktop/upstream.json"), "utf8")).sdk_version
const version = JSON.parse(await readFile(join(root, "desktop/package.json"), "utf8")).version
const binary = resolve(process.env.MARKOV_DESKTOP_EXECUTABLE)
const windows = process.platform === "win32"
const resources = join(dirname(binary), "resources")
const cli = join(resources, windows ? "opencode-cli.exe" : "opencode-cli")
const output = join(root, ".markov/verification/desktop-packaged")
await mkdir(output, { recursive: true })
const temporary = await temporaryDirectory("markov-packaged-")
const model = await fixtureModel()
const environment = await isolatedEnvironment(temporary, model.url)
const markovHome = join(temporary, "markov")
const engine = join(markovHome, "engine")
await mkdir(join(engine, "config", "opencode"), { recursive: true })
await copyFile(join(temporary, "config", "opencode.json"), join(engine, "config", "opencode", "opencode.json"))
let stage = "packaged resources"
let application
let xvfb
let failure
const logs = []
try {
  for (const path of [cli, join(resources, "markov", windows ? "markov-core.exe" : "markov-core")])
    assert.ok(existsSync(path), `Missing packaged resource: ${path}`)
  const build = JSON.parse(await readFile(join(resources, "markov", "build.json"), "utf8"))
  assert.equal(build.sdk, pinned)
  assert.equal(build.version, version)
  assert.equal(await command(cli, ["--version"], environment), `opencode v${pinned}`)

  stage = "packaged startup"
  if (process.platform === "linux" && !process.env.DISPLAY) {
    xvfb = spawn("Xvfb", ["-displayfd", "1", "-screen", "0", "1440x1100x24", "-nolisten", "tcp"], {
      stdio: ["ignore", "pipe", "pipe"],
    })
    xvfb.stderr.resume()
  }
  const display = xvfb
    ? await bounded(
        new Promise((done, reject) => {
          xvfb.stdout.once("data", (value) => done(":" + value.toString().trim()))
          xvfb.once("error", reject)
        }),
        10000,
      )
    : process.env.DISPLAY
  application = spawn(binary, ["--no-sandbox", "--disable-gpu"], {
    env: {
      ...environment,
      MARKOV_HOME: markovHome,
      ELECTRON_ENABLE_LOGGING: "1",
      ...(display ? { DISPLAY: display } : {}),
    },
    stdio: ["ignore", "pipe", "pipe"],
  })
  for (const stream of [application.stdout, application.stderr]) stream.on("data", (chunk) => logs.push(String(chunk)))
  const exited = new Promise((done) => application.once("exit", (code, signal) => done({ code, signal })))
  const service = join(engine, "state", "opencode", "service.json")
  const deadline = Date.now() + 90000
  while (!existsSync(service)) {
    const ended = await Promise.race([exited, setTimeout(500, undefined)])
    if (ended) throw new Error(`MarkovStudio exited during startup: ${JSON.stringify(ended)}`)
    if (Date.now() > deadline) throw new Error("The bundled engine did not start under the Markov home.")
  }
  assert.ok(existsSync(join(markovHome, "desktop")), "The app profile is not under the Markov home")
  await setTimeout(3000)
  assert.equal(application.exitCode, null, "MarkovStudio exited after its engine started")
  assert.ok(
    existsSync(join(engine, "data", "opencode", "opencode.db")),
    "The engine database is not under the Markov home",
  )
  await writeFile(
    join(output, "native-smoke.json"),
    JSON.stringify(
      {
        upstream: pinned,
        version,
        platform: process.platform,
        architecture: process.arch,
        packaged: true,
        engine_started_under_markov_home: true,
        interface: "driven on the unpackaged build by smoke-desktop.mjs",
      },
      null,
      2,
    ) + "\n",
  )
  console.log("MarkovStudio package: resources, bundled engine and isolated Markov home verified.")
} catch (error) {
  failure = error
  console.error(`Packaged desktop verification failed at: ${stage}`)
  console.error(error instanceof Error ? error.message : error)
  console.error(logs.join("").slice(-4000))
  process.exitCode = 1
} finally {
  if (application?.pid && application.exitCode === null) {
    if (windows)
      await command("taskkill.exe", ["/PID", String(application.pid), "/T", "/F"], process.env, 10000).catch(
        () => undefined,
      )
    else application.kill("SIGKILL")
  }
  await command(
    cli,
    ["service", "stop"],
    {
      ...environment,
      XDG_DATA_HOME: join(engine, "data"),
      XDG_CONFIG_HOME: join(engine, "config"),
      XDG_STATE_HOME: join(engine, "state"),
      XDG_CACHE_HOME: join(engine, "cache"),
    },
    10000,
  ).catch(() => undefined)
  xvfb?.kill()
  await model.close()
  await rm(temporary, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }).catch((error) => {
    if (!failure) throw error
    console.error("The failed fixture profile remains for runner cleanup:", temporary)
  })
}
