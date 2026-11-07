import { createRequire } from "node:module"
import { mkdir, writeFile, rm } from "node:fs/promises"
import { resolve, join } from "node:path"
import { spawn } from "node:child_process"
import assert from "node:assert/strict"
import { randomBytes } from "node:crypto"
import { fixtureModel, freePort, isolatedEnvironment, command, bounded, temporaryDirectory } from "./native-fixture.mjs"

const root = resolve(import.meta.dirname, "../..")
const upstream = resolve(process.env.MARKOV_OPENCODE_SOURCE || join(root, ".markov/opencode-source"))
const nativeRequire = createRequire(join(upstream, "packages/desktop/package.json"))
const playwright = createRequire(join(root, "web/package.json"))("playwright")
const { expect } = createRequire(join(root, "web/package.json"))("@playwright/test")
const packaged = !!process.env.MARKOV_DESKTOP_EXECUTABLE
const binary = process.env.MARKOV_DESKTOP_EXECUTABLE || nativeRequire("electron")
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
const port = await freePort()
await command(cli, ["service", "set", "port", String(port)], environment)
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
    OPENCODE_DESKTOP_TEST_ROOT: temporary,
    OPENCODE_DESKTOP_REMOTE_DEBUGGING_PORT: "0",
  }
  if (display) launchEnv.DISPLAY = display
  if (!packaged)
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
  if (process.platform === "win32")
    await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].maximize())
  await page.waitForLoadState("domcontentloaded")
  page.setDefaultTimeout(20000)
  // The initial Home surface is replaced by the default draft after native startup.
  await page.getByText("Controlled local fixture", { exact: true }).waitFor({ timeout: 45000 })
  await page.screenshot({ path: join(output, "native-start.png") })
  await writeFile(join(output, "native-start.txt"), await page.locator("body").innerText())
  stage = "private native session and collaboration panel"
  const privateMarker = "private-desktop-" + randomBytes(16).toString("hex")
  await page.getByRole("textbox").fill(privateMarker)
  await page.getByRole("button", { name: "Send", exact: true }).click()
  await page.getByText("Private OpenCode session", { exact: true }).waitFor()
  await page.getByRole("button", { name: "Open research collaboration", exact: true }).click()
  const studio = page.locator(".markov-workbench")
  await studio.getByRole("button", { name: "Open personal research", exact: true }).click()
  await studio
    .getByText("Personal research is local. Your native sessions remain private.", { exact: true })
    .waitFor({ timeout: 20000 })
  stage = "native capability directory"
  await studio.getByRole("button", { name: "Capabilities", exact: true }).click()
  await studio.getByText("Computational experiments", { exact: true }).waitFor({ timeout: 15000 })
  await studio.getByRole("button", { name: "Register an application capability", exact: true }).click()
  const editor = studio.locator(".markov-editor")
  await editor.getByLabel("Name", { exact: true }).fill("Bohrium research portal")
  await editor.getByLabel("Stable HTTPS application URL").fill("https://www.bohrium.com/")
  await editor.getByLabel("Capability key").fill("bohrium-portal")
  await editor.getByLabel("Provider", { exact: true }).fill("Bohrium")
  await editor
    .getByLabel("Description and access requirements")
    .fill("External research portal, with its own sign-in. Link registration only.")
  await editor.getByRole("button", { name: "Register an application capability", exact: true }).click()
  await studio.getByText("Bohrium research portal", { exact: true }).waitFor()
  await page.screenshot({ path: join(output, "native-capabilities.png") })

  stage = "selected publication and native agent"
  await studio.getByRole("button", { name: "People & agents", exact: true }).click()
  await studio.getByRole("button", { name: "Connect an OpenCode agent identity", exact: true }).click()
  await editor.getByLabel("Name", { exact: true }).fill("Desktop reviewer")
  await editor.getByLabel("Stable @handle").fill("desktop-reviewer")
  await editor.getByRole("button", { name: "Connect an OpenCode agent identity", exact: true }).click()
  await expect(editor).toHaveCount(0)
  await studio.getByRole("button", { name: "Start receiving shared analysis requests", exact: true }).click()
  await studio.getByText("waiting", { exact: true }).waitFor()
  await studio.getByRole("button", { name: "Discussion", exact: true }).click()
  await studio.getByRole("button", { name: "Preview selected publication", exact: true }).click()
  await editor.getByLabel("Checkpoint title").fill("Selected desktop checkpoint")
  await editor.getByLabel("Findings and summary").fill("An explicitly selected observation for the research team.")
  await editor.getByLabel("Explicitly selected excerpt").fill("shared-evidence-ui-marker")
  await editor.getByRole("button", { name: "Preview selected publication", exact: true }).click()
  await expect(editor.locator("pre")).toContainText("selected-excerpt.md")
  await expect(editor.locator("pre")).not.toContainText(privateMarker)
  await editor.getByRole("button", { name: "Publish this exact checkpoint", exact: true }).click()
  await expect(editor).toHaveCount(0)
  await studio
    .getByRole("button", { name: "Link this native session to the selected research space", exact: true })
    .click()
  await studio.getByRole("button", { name: "Request agent analysis", exact: true }).click()
  await editor.getByLabel("Work request title").fill("Native desktop result")
  await editor
    .getByLabel("Question and expected output")
    .fill("Analyze the selected shared-evidence-ui-marker and report uncertainty.")
  await editor.getByRole("button", { name: "Request agent analysis", exact: true }).click()
  await expect(editor).toHaveCount(0)
  await studio.getByRole("button", { name: "Work queue", exact: true }).click()
  await studio.getByText("succeeded", { exact: true }).waitFor({ timeout: 30000 })
  await studio.getByRole("button", { name: "Inspect exact data", exact: true }).click()
  await studio
    .getByText("Controlled OpenCode runtime fixture: shared evidence was received. No experiment was run.", {
      exact: true,
    })
    .waitFor()
  const sharedCalls = model.requests.filter((body) => JSON.stringify(body).includes("shared-evidence-ui-marker"))
  assert.equal(sharedCalls.length, 1)
  assert.ok(!JSON.stringify(sharedCalls).includes(privateMarker))
  await page.screenshot({ path: join(output, "native-result.png") })

  stage = "authenticated embedded research workbench"
  await studio.getByRole("button", { name: "Evidence & checkpoints", exact: true }).click()
  await studio.getByRole("button", { name: "Attach shared evidence to the native composer", exact: true }).click()
  await studio.getByRole("button", { name: "Open full research workbench", exact: true }).click()
  await expect
    .poll(
      () =>
        application.evaluate(async ({ webContents }) => {
          const view = webContents.getAllWebContents().find((contents) => contents.getURL().includes("/explorations/"))
          return view ? view.executeJavaScript("document.body.innerText") : ""
        }),
      { timeout: 30000 },
    )
    .toContain("Fixed inputs. Explainable decisions.")
  await expect
    .poll(
      () =>
        application.evaluate(({ BrowserWindow, WebContentsView }) => {
          const window = BrowserWindow.getAllWindows()[0]
          const view = window.contentView.children.find(
            (child) => child instanceof WebContentsView && child.webContents.getURL().includes("/explorations/"),
          )
          return !!view?.getVisible() && view.getBounds().height > 400 && view.getBounds().width > 400
        }),
      { timeout: 10000 },
    )
    .toBe(true)
  const nativeScreen = await application.evaluate(async ({ desktopCapturer, webContents }) => {
    const screens = await desktopCapturer.getSources({
      types: ["screen"],
      thumbnailSize: { width: 1440, height: 1100 },
    })
    if (screens[0] && !screens[0].thumbnail.isEmpty())
      return { surface: "screen", png: screens[0].thumbnail.toPNG().toString("base64") }
    const view = webContents.getAllWebContents().find((contents) => contents.getURL().includes("/explorations/"))
    if (!view) throw new Error("Research web view disappeared before capture")
    return { surface: "research-view", png: (await view.capturePage()).toPNG().toString("base64") }
  })
  assert.ok(nativeScreen.png)
  await writeFile(join(output, "native-research.png"), Buffer.from(nativeScreen.png, "base64"))
  await studio.locator(".markov-embed").getByRole("button", { name: "Close", exact: true }).click()
  await writeFile(
    join(output, "native-smoke.json"),
    JSON.stringify(
      {
        upstream: "2.2.5",
        platform: process.platform,
        architecture: process.arch,
        research_capture_surface: nativeScreen.surface,
        native_window: true,
        personal_research: true,
        capability_catalog: true,
        packaged,
        native_panel: true,
        selected_publication: true,
        native_result: true,
        private_context_excluded: true,
        authenticated_research_embed: true,
        fixture_model_calls: model.requests.length,
      },
      null,
      2,
    ),
  )
  console.log(
    "Native desktop panel: capabilities, publication, OpenCode result and authenticated research view verified.",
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
  await command(cli, ["service", "stop"], serviceEnv, 10000).catch(() => undefined)
  xvfb?.kill()
  await model.close()
  await rm(temporary, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }).catch((error) => {
    if (!failure) throw error
    console.error("The failed fixture profile remains for runner cleanup:", temporary)
  })
}
