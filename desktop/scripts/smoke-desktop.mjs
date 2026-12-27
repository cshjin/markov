import { createRequire } from "node:module"
import { copyFile, mkdir, readFile, writeFile, rm } from "node:fs/promises"
import { existsSync } from "node:fs"
import { resolve, join } from "node:path"
import { spawn } from "node:child_process"
import assert from "node:assert/strict"
import { randomBytes } from "node:crypto"
import { fixtureModel, isolatedEnvironment, command, bounded, temporaryDirectory } from "./native-fixture.mjs"

const root = resolve(import.meta.dirname, "../..")
const pinned = JSON.parse(await readFile(join(root, "desktop/upstream.json"), "utf8")).sdk_version
const upstream = resolve(process.env.MARKOV_OPENCODE_SOURCE || join(root, ".markov/opencode-source"))
const nativeRequire = createRequire(join(upstream, "packages/desktop/package.json"))
const playwright = createRequire(join(root, "web/package.json"))("playwright")
const { expect } = createRequire(join(root, "web/package.json"))("@playwright/test")
const packaged = !!process.env.MARKOV_DESKTOP_EXECUTABLE
const binary = process.env.MARKOV_DESKTOP_EXECUTABLE || nativeRequire("electron")
if (packaged) {
  // A packaged production build cannot be driven by a test; smoke-packaged.mjs checks what it starts.
  await import("./smoke-packaged.mjs")
  process.exit()
}
const cli = join(
  upstream,
  "packages/desktop/resources",
  process.platform === "win32" ? "opencode-cli.exe" : "opencode-cli",
)
const output = join(root, ".markov/verification", packaged ? "desktop-packaged" : "desktop")
await mkdir(output, { recursive: true })
const temporary = await temporaryDirectory("markov-desktop-")
const model = await fixtureModel()
const environment = await isolatedEnvironment(temporary, model.url)
// The desktop keeps its own home, so the engine must read the fixture configuration from there.
const markovHome = join(temporary, "markov")
await mkdir(join(markovHome, "engine", "config", "opencode"), { recursive: true })
await copyFile(
  join(temporary, "config", "opencode.json"),
  join(markovHome, "engine", "config", "opencode", "opencode.json"),
)
// Pre-acknowledge the v2.5.1 first-quit background-service notice so application.close() exits cleanly without
// hanging on a native OS modal dialog in headless CI, while still running first-launch onboarding.
await mkdir(join(markovHome, "desktop"), { recursive: true })
await writeFile(
  join(markovHome, "desktop", "opencode.settings"),
  JSON.stringify({ firstLaunchOnboardingComplete: false, backgroundNoticeShown: true }),
)
const xvfb =
  process.platform === "linux" && !process.env.DISPLAY
    ? spawn("Xvfb", ["-displayfd", "1", "-screen", "0", "1440x1100x24", "-nolisten", "tcp"], {
        stdio: ["ignore", "pipe", "pipe"],
      })
    : undefined
xvfb?.stderr.resume()
const display = xvfb
  ? await bounded(
      new Promise((resolve, reject) => {
        xvfb.stdout.once("data", (value) => resolve(":" + value.toString().trim()))
        xvfb.once("error", reject)
      }),
      10000,
    )
  : process.env.DISPLAY
let application
let stage = "native startup"
let failure
let serviceEnv = environment
try {
  const launchEnv = {
    ...environment,
    MARKOV_HOME: markovHome,
    ELECTRON_ENABLE_LOGGING: "1",
    OPENCODE_DESKTOP_REMOTE_DEBUGGING_PORT: "0",
  }
  if (display) launchEnv.DISPLAY = display
  // A packaged run uses its bundled personal service unless a development command is given explicitly.
  if (process.env.MARKOV_DESKTOP_BACKEND_COMMAND)
    launchEnv.MARKOV_DESKTOP_BACKEND_COMMAND = process.env.MARKOV_DESKTOP_BACKEND_COMMAND
  else if (!packaged)
    launchEnv.MARKOV_DESKTOP_BACKEND_COMMAND = JSON.stringify([
      join(root, process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python"),
      "-m",
      "markov.cli",
    ])
  application = await playwright._electron.launch({
    executablePath: binary,
    args: [...(packaged ? [] : [join(upstream, "packages/desktop")]), "--no-sandbox", "--disable-gpu"],
    timeout: 60000,
    env: launchEnv,
  })
  const page = await application.firstWindow()
  assert.equal(await application.evaluate(({ app }) => app.isPackaged), packaged)
  await application.evaluate(({ BrowserWindow }) => {
    const window = BrowserWindow.getAllWindows()[0]
    if (process.platform === "win32") window.maximize()
    else window.setSize(1440, 1000)
  })
  await page.waitForLoadState("domcontentloaded")
  page.setDefaultTimeout(20000)
  // The initial Home surface is replaced by the default draft after native startup.
  await page.getByText("Controlled local fixture", { exact: true }).waitFor({ timeout: 45000 })
  stage = "MarkovStudio identity"
  assert.equal(
    await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].getTitle()),
    "MarkovStudio",
  )
  const data = await application.evaluate(({ app }) => ({
    userData: app.getPath("userData"),
    markov: process.env.MARKOV_HOME,
    opencodeConfig: process.env.OPENCODE_CONFIG ?? null,
    opencodeConfigDir: process.env.OPENCODE_CONFIG_DIR ?? null,
    opencodeDb: process.env.OPENCODE_DB ?? null,
    importDb: process.env.MARKOV_IMPORT_OPENCODE_DB ?? null,
    opencodeProtocol: app.isDefaultProtocolClient("opencode"),
  }))
  assert.equal(data.markov, markovHome)
  assert.equal(data.userData, join(markovHome, "desktop"))
  assert.equal(data.opencodeConfig, null)
  assert.equal(data.opencodeConfigDir, null)
  assert.equal(data.opencodeDb, null)
  assert.notEqual(data.importDb, null)
  assert.equal(data.opencodeProtocol, false)
  await expect
    .poll(() => existsSync(join(markovHome, "engine", "state", "opencode", "service.json")), { timeout: 30000 })
    .toBe(true)
  assert.equal(existsSync(join(markovHome, "engine", "data", "opencode", "opencode.db")), true)
  const status = page.locator(".markov-status")
  await expect(status).toContainText("Local")
  await expect(status).toContainText("Agent work runs on this computer")
  await page.screenshot({ path: join(output, "native-start.png") })
  await writeFile(join(output, "native-start.txt"), await page.locator("body").innerText())
  const visible = await page.locator("body").innerText()
  assert.ok(!/\bOpenCode\b/.test(visible), "The start screen still names OpenCode")
  await page.keyboard.press(process.platform === "darwin" ? "Meta+Comma" : "Control+Comma")
  await page.getByText("About", { exact: true }).last().click()
  await expect(page.locator(".settings-about-content")).toContainText("MarkovStudio")
  await expect(page.locator(".settings-about-content")).toContainText("Built on the OpenCode engine")
  await expect(page.locator(".settings-about-content")).toContainText(markovHome)
  await page.screenshot({ path: join(output, "native-about.png") })
  await page.keyboard.press("Escape")
  const back = page.getByRole("button", { name: "Back to app", exact: true })

  if (await back.isVisible().catch(() => false)) await back.click()
  await page.getByRole("textbox").first().waitFor()

  stage = "private native session"
  const privateMarker = "private-desktop-" + randomBytes(16).toString("hex")
  await page.getByRole("textbox").first().fill(privateMarker)
  await page.getByRole("button", { name: "Send", exact: true }).click()
  await page.getByText("Private session fixture response", { exact: false }).first().waitFor({ timeout: 30000 })
  await page.getByText("Private session", { exact: true }).waitFor()

  stage = "embedded Local workspace"
  const opened = application.waitForEvent("window", { predicate: (item) => item.url().startsWith("http://127.0.0.1") })
  await status.getByRole("button", { name: "Open MarkovStudio workspace", exact: true }).click()
  const workspace = await bounded(opened, 45000)
  workspace.setDefaultTimeout(20000)
  // The heading also carries the count, so match its start.
  await workspace
    .getByRole("heading", { name: /^Explorations in progress/ })
    .first()
    .waitFor({ timeout: 30000 })
  const studio = page.locator(".markov-studio")
  await expect(studio.locator(".markov-location")).toContainText("Local")
  await workspace.locator('a[href^="/explorations/"]').first().click()
  await workspace.getByRole("button", { name: "Link to my session", exact: true }).click()
  await workspace
    .getByText(/^Linked to /)
    .first()
    .waitFor()
  await expect(studio.locator(".markov-link-state")).toHaveText("Linked to an exploration")

  stage = "selected publication and evidence attachment"
  await workspace.getByRole("button", { name: "Publish checkpoint", exact: true }).first().click()
  await workspace.getByLabel("Checkpoint title").fill("Selected desktop checkpoint")
  await workspace
    .getByLabel("Where does the work stand?")
    .fill("An explicitly selected observation: shared-evidence-ui-marker.")
  await workspace.getByRole("button", { name: "Review checkpoint", exact: true }).click()
  const preview = workspace.getByRole("dialog")
  const review = preview.getByRole("checkbox", { name: /I reviewed the flagged content/ })
  if (await review.isVisible().catch(() => false)) await review.check()
  await preview.getByRole("button", { name: "Publish checkpoint", exact: true }).click()
  await workspace.getByText("Selected desktop checkpoint", { exact: true }).first().waitFor()
  await workspace.getByRole("button", { name: "Use in my session", exact: true }).first().click()
  await page.getByText("c1 · Selected desktop checkpoint", { exact: false }).first().waitFor()
  await expect(workspace.locator("body")).not.toContainText(privateMarker)

  stage = "capability directory"
  const exploration = workspace.url()
  await workspace.goto(new URL("/capabilities", exploration).href)
  await workspace.getByRole("heading", { name: "Agent analysis", exact: true }).waitFor()
  await workspace.getByRole("button", { name: "Register an application", exact: true }).waitFor()

  stage = "agent work on the location runtime"
  await workspace.goto(new URL("/team", exploration).href)
  await workspace.getByRole("button", { name: "Add your agent", exact: true }).click()
  await workspace.getByLabel("Agent name").fill("Desktop reviewer")
  await workspace.getByLabel("@handle").fill("desktop-reviewer")
  await workspace.getByRole("button", { name: "Create agent identity", exact: true }).click()
  await workspace.getByRole("button", { name: "Receive requests here", exact: true }).click()
  await workspace
    .getByText(/Receiving requests on this computer/)
    .first()
    .waitFor({ timeout: 30000 })
  await workspace.goto(exploration)
  await workspace.getByRole("button", { name: "Ask an agent", exact: true }).first().click()
  await workspace.getByLabel("Request title").fill("Native desktop result")
  await workspace
    .getByLabel("Goal & expected outcome")
    .fill("Analyze the selected shared-evidence-ui-marker and report uncertainty.")
  await workspace.getByRole("button", { name: "Hand off work", exact: true }).click()
  await workspace
    .getByText("Controlled OpenCode runtime fixture: shared evidence was received", { exact: false })
    .first()
    .waitFor({ timeout: 90000 })
  const shared = model.requests
    .map((request) => JSON.stringify(request))
    .filter((request) => request.includes("You are a named personal agent"))
  assert.ok(shared.length > 0 && shared.some((request) => request.includes("shared-evidence-ui-marker")))
  assert.ok(
    shared.every((request) => !request.includes(privateMarker)),
    "A private native session reached a shared prompt",
  )

  stage = "screen capture"
  const nativeScreen = await application.evaluate(async ({ desktopCapturer, webContents }) => {
    const screens = await desktopCapturer.getSources({
      types: ["screen"],
      thumbnailSize: { width: 1440, height: 1100 },
    })
    if (screens[0] && !screens[0].thumbnail.isEmpty())
      return { surface: "screen", png: screens[0].thumbnail.toPNG().toString("base64") }
    const view = webContents.getAllWebContents().find((contents) => contents.getURL().startsWith("http://127.0.0.1"))
    if (!view) throw new Error("The workspace view disappeared before capture")
    return { surface: "workspace-view", png: (await view.capturePage()).toPNG().toString("base64") }
  })
  assert.ok(nativeScreen.png)
  await writeFile(join(output, "native-workspace.png"), Buffer.from(nativeScreen.png, "base64"))
  await writeFile(
    join(output, "native-smoke.json"),
    JSON.stringify(
      {
        upstream: pinned,
        platform: process.platform,
        architecture: process.arch,
        packaged,
        workspace_capture_surface: nativeScreen.surface,
        markovstudio_identity: true,
        markov_home: true,
        engine_environment_isolated: true,
        protocol_isolated: true,
        local_location: true,
        embedded_workspace: true,
        session_link: true,
        evidence_attachment: true,
        capability_directory: true,
        location_runtime_agent: true,
        native_result: true,
        private_context_excluded: true,
        fixture_model_calls: model.requests.length,
      },
      null,
      2,
    ),
  )
  console.log(
    "MarkovStudio desktop: identity, Local workspace, session link, evidence, capabilities and agent result verified.",
  )
} catch (error) {
  failure = error
  console.error(`Native desktop verification failed at: ${stage}`)
  console.error(error instanceof Error ? error.message : "Native desktop verification failed")
  if (application) {
    const paths = await application
      .evaluate(({ app }) =>
        Object.fromEntries(
          ["home", "appData", "userData", "documents", "desktop", "downloads"].map((name) => {
            try {
              return [name, app.getPath(name)]
            } catch {
              return [name, "unavailable"]
            }
          }),
        ),
      )
      .catch(() => undefined)
    if (paths) await writeFile(join(output, "native-paths.json"), JSON.stringify(paths, null, 2))
    const page = await application.firstWindow()
    await page.screenshot({ path: join(output, "native-failure.png") }).catch(() => undefined)
    await writeFile(
      join(output, "native-failure.txt"),
      await page
        .locator("body")
        .innerText()
        .catch(() => "No renderer text"),
    )
  }
  throw error
} finally {
  if (application) {
    const paths = await bounded(
      application.evaluate(() =>
        Object.fromEntries(
          [
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "XDG_STATE_HOME",
            "OPENCODE_DB",
            "OPENCODE_TEST_HOME",
          ].map((key) => [key, process.env[key] ?? null]),
        ),
      ),
      5000,
    ).catch(() => undefined)
    if (paths) {
      serviceEnv = { ...environment }
      for (const [key, value] of Object.entries(paths)) {
        if (value === null) delete serviceEnv[key]
        else serviceEnv[key] = value
      }
    }
  }
  if (application)
    await bounded(application.close(), 5000).catch(async () => {
      const child = application.process()
      if (process.platform === "win32" && child.pid) {
        await command("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], process.env, 10000).catch(
          () => undefined,
        )
      } else child.kill("SIGKILL")
    })
  await command(
    cli,
    ["service", "stop"],
    {
      ...serviceEnv,
      XDG_DATA_HOME: join(markovHome, "engine", "data"),
      XDG_CONFIG_HOME: join(markovHome, "engine", "config"),
      XDG_STATE_HOME: join(markovHome, "engine", "state"),
      XDG_CACHE_HOME: join(markovHome, "engine", "cache"),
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
