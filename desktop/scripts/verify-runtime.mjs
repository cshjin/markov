import assert from "node:assert/strict"
import { EventEmitter, once } from "node:events"
import { createServer, request } from "node:http"
import { mkdir, readFile, writeFile, rm } from "node:fs/promises"
import { join, resolve } from "node:path"
import { randomBytes } from "node:crypto"
import { spawn } from "node:child_process"
import { setTimeout } from "node:timers/promises"
import { Schema } from "effect"
import { OpenCode } from "@opencode/client"
import { createWorkbench } from "../src/native/workbench.ts"
import { PersistentState, Task } from "../src/native/contract.ts"
import { HubClient } from "../src/native/http.ts"
import { bounded, command, fixtureModel, freePort, isolatedEnvironment, temporaryDirectory } from "./native-fixture.mjs"

const root = resolve(import.meta.dirname, "../..")
const pinned = JSON.parse(await readFile(join(root, "desktop/upstream.json"), "utf8")).sdk_version
const upstream = resolve(process.env.MARKOV_OPENCODE_SOURCE || join(root, ".markov/opencode-source"))
const cli = join(
  upstream,
  "packages/desktop/resources",
  process.platform === "win32" ? "opencode-cli.exe" : "opencode-cli",
)
const python =
  process.env.MARKOV_TEST_PYTHON ||
  join(root, process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python")
const temporary = await temporaryDirectory("markov-runtime-")
const model = await fixtureModel()
const environment = await isolatedEnvironment(temporary, model.url)
const port = await freePort()
const hubPort = await freePort()
const transport = { drop: "", offline: false }
const proxy = createServer((incoming, outgoing) => {
  if (transport.offline) return incoming.socket.destroy()
  const result = incoming.url?.endsWith("/result")
  const drop = result ? transport.drop : ""
  if (result) transport.drop = ""
  if (drop === "before") return incoming.socket.destroy()
  const forwarded = request(
    `http://127.0.0.1:${hubPort}${incoming.url}`,
    {
      method: incoming.method,
      headers: incoming.headers,
    },
    (response) => {
      if (drop === "after") {
        response.resume()
        response.once("end", () => incoming.socket.destroy())
        return
      }
      outgoing.writeHead(response.statusCode, response.headers)
      response.pipe(outgoing)
    },
  )
  forwarded.once("error", () => outgoing.destroy())
  incoming.pipe(forwarded)
})
await new Promise((resolve) => proxy.listen(0, "127.0.0.1", resolve))
const url = `http://127.0.0.1:${proxy.address().port}`
const hub = spawn(python, ["-m", "markov.cli", "serve", "--host", "127.0.0.1", "--port", String(hubPort)], {
  env: {
    ...environment,
    MARKOV_DATABASE_URL: `sqlite:///${join(temporary, "hub.sqlite3")}`,
    MARKOV_DATA_DIR: join(temporary, "hub"),
    MARKOV_APP_URL: url,
    MARKOV_ALLOWED_ORIGINS: JSON.stringify([url]),
    MARKOV_ALLOW_REGISTRATION: "true",
    MARKOV_EMBEDDED_WORKER: "true",
    MARKOV_MODEL_PROVIDER: "mock",
    MARKOV_DEMO_ENABLED: "false",
    MARKOV_LEASE_SECONDS: "10",
  },
  stdio: ["ignore", "pipe", "pipe"],
})
hub.stdout.resume()
hub.stderr.resume()
const controller = new AbortController()
const controllers = [controller]
const events = new EventEmitter()
let state = { connections: [], bindings: [], runners: [], outbox: [] }
let workbench
let stage = "hub readiness"

async function eventually(read, matches) {
  const signal = AbortSignal.timeout(20000)
  while (true) {
    signal.throwIfAborted()
    const result = await read()
    if (matches(result)) return result
    await setTimeout(100, undefined, { signal })
  }
}

async function jobState(matches) {
  const signal = AbortSignal.timeout(20000)
  while (!matches(workbench.handlers.state(1))) await once(events, "change", { signal })
  return workbench.handlers.state(1)
}

async function register(handle) {
  const response = await fetch(url + "/v1/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Markov-Client": "web" },
    body: JSON.stringify({
      email: `${handle}@example.org`,
      name: handle,
      handle,
      password: randomBytes(24).toString("base64url"),
      team_name: handle + " research",
    }),
  })
  assert.equal(response.status, 201)
  const user = (await response.json()).user
  const cookie = response.headers.get("set-cookie").split(";")[0]
  const minted = await fetch(url + "/v1/auth/tokens", {
    method: "POST",
    headers: { "Content-Type": "application/json", Cookie: cookie, "X-Markov-Client": "web" },
    body: JSON.stringify({ name: "Isolated native integration", days: 1 }),
  })
  assert.equal(minted.status, 201)
  const token = (await minted.json()).token
  return { user, token, client: new HubClient(url, token) }
}

try {
  await eventually(
    async () =>
      fetch(url + "/healthz")
        .then((response) => response.ok)
        .catch(() => false),
    Boolean,
  )
  stage = "isolated native startup"
  await command(cli, ["service", "set", "port", String(port)], environment)
  await command(cli, ["service", "start"], environment, 45000)
  const nativeURL = await command(cli, ["service", "status"], environment)
  const password = await command(cli, ["service", "get", "password"], environment)
  const endpoint = {
    url: nativeURL,
    headers: { authorization: `Basic ${Buffer.from("opencode:" + password).toString("base64")}` },
  }
  const native = OpenCode.make({ baseUrl: endpoint.url, headers: endpoint.headers })
  assert.equal((await native.server.info()).version, pinned)
  const privateMarker = "private-session-" + randomBytes(20).toString("hex")
  const privateSession = await native.session.create({
    title: "Private unpublished work",
    location: { directory: join(temporary, "project") },
  })
  await native.session.prompt({ sessionID: privateSession.id, text: privateMarker, resume: false })
  const privateSessions = await native.session.list({})
  assert.equal(model.requests.length, 0)
  stage = "team device authorization"
  const makeWorkbench = (signal) =>
    createWorkbench({
      store: {
        get value() {
          return state
        },
        set(value) {
          state = Schema.decodeUnknownSync(PersistentState)(value)
        },
      },
      cipher: { seal: () => undefined, open: () => undefined },
      command: [python, "-m", "markov.cli"],
      directory: join(temporary, "personal"),
      endpoint: (id) => (id === "isolated-native" ? endpoint : undefined),
      changed: () => events.emit("change"),
      signal,
      showWorkspace: async () => {
        throw new Error("Native web view is verified by smoke-desktop")
      },
    })
  workbench = makeWorkbench(controller.signal)
  const caller = { window: 1, signal: controller.signal }
  await workbench.handlers.personal(undefined, caller)
  const alice = await register("native-alice")
  const bob = await register("native-bob")
  const me = await alice.client.request("/me", Schema.JsonObject)
  const project = await alice.client.request("/projects", Schema.JsonObject, {
    method: "POST",
    data: { tenant_id: me.teams[0].id, name: "Native collaboration" },
  })
  const invitation = await alice.client.request(`/projects/${project.id}/invitations`, Schema.JsonObject, {
    method: "POST",
    data: {},
  })
  await bob.client.request("/invitations/accept", Schema.JsonObject, {
    method: "POST",
    data: { token: invitation.token },
  })
  const attempt = await workbench.handlers.connect({ name: "Team fixture", url }, caller)
  await alice.client.request("/auth/device/approve", Schema.JsonObject, {
    method: "POST",
    data: { user_code: attempt.userCode },
  })
  const connection = (await workbench.handlers.connectPoll({ id: attempt.id }, caller)).connection
  assert.ok(connection)
  const space = await workbench.handlers.createWorkspace(
    {
      connection: connection.id,
      project: project.id,
      title: "Shared analysis",
      goal: "Two people hand off selected research evidence.",
    },
    caller,
  )
  const agent = await workbench.handlers.createAgent(
    { connection: connection.id, project: project.id, name: "Alice native agent", handle: "alice-native" },
    caller,
  )
  const preview = await workbench.handlers.preview(
    {
      connection: connection.id,
      workspace: space.id,
      checkpoint: null,
      title: "Shared checkpoint",
      summary: "Selected, published observation",
      excerpt: "shared-evidence-marker",
    },
    caller,
  )
  const published = await workbench.handlers.publish(
    { connection: connection.id, draft: preview.draft.id, hash: preview.draft.manifest_sha256, acknowledge: false },
    caller,
  )
  const run = { connection: connection.id, project: project.id, agent: agent.id, runtime: "isolated-native" }
  const unrelated = await alice.client.request("/projects", Schema.JsonObject, {
    method: "POST",
    data: { tenant_id: me.teams[0].id, name: "Another project" },
  })
  await assert.rejects(
    async () => workbench.handlers.runAgent({ ...run, project: unrelated.id }, caller),
    /NATIVE_AGENT_SCOPE_MISMATCH/,
  )
  const requestWork = async (title, target = agent.id) =>
    (
      await bob.client.request(`/workspaces/${space.id}/requests`, Schema.JsonObject, {
        method: "POST",
        operation: randomBytes(16).toString("hex"),
        data: {
          title,
          body: "Analyze the selected shared-evidence-marker and report uncertainty.",
          kind: "analysis",
          target_kind: "agent",
          target_id: target,
          checkpoint_id: published.id,
        },
      })
    ).task
  await workbench.handlers.runAgent(run, caller)
  await assert.rejects(
    async () => workbench.handlers.runAgent({ ...run, project: randomBytes(16).toString("hex") }, caller),
    /NATIVE_AGENT_SCOPE_MISMATCH/,
  )
  stage = "two-person native handoff"
  const first = await requestWork("Two-person native handoff")
  const completed = await eventually(
    () => bob.client.request(`/tasks/${first.id}`, Task),
    (task) => task.status === "succeeded",
  )
  assert.equal(completed.result.trust, "self_reported")
  assert.equal(completed.result.validation_status, "not_run")
  assert.match(completed.result.summary, /Controlled OpenCode runtime fixture/)
  const shared = await alice.client.request(`/workspaces/${space.id}`, Schema.JsonObject)
  const resultMessage = shared.messages.find((message) => message.task_id === first.id && message.intent === "result")
  assert.equal(resultMessage.actor_id, agent.id)
  assert.equal(resultMessage.actor_kind, "agent")
  assert.equal(resultMessage.on_behalf_of, alice.user.id)
  assert.equal(first.requester_id, bob.user.id)
  const inputs = JSON.stringify(model.requests)
  assert.ok(inputs.includes("shared-evidence-marker"))
  for (const secret of [privateMarker, password, alice.token, bob.token, invitation.token])
    assert.ok(!inputs.includes(secret))
  for (const body of model.requests) assert.ok(!body.tools?.length)
  assert.equal(model.requests.length, 1)
  assert.deepEqual(await native.session.list({}), privateSessions)

  for (const drop of ["before", "after"]) {
    stage = `result outbox (${drop} commit)`
    const calls = model.requests.length
    transport.drop = drop
    const task = await requestWork(`Lost result delivery ${drop} commit`)
    await jobState((snapshot) => snapshot.jobs.some((job) => job.task === task.id && job.status === "blocked"))
    assert.equal(state.outbox.length, 1)
    assert.equal(state.outbox[0].task, task.id)
    if (drop === "before")
      await assert.rejects(
        async () => workbench.handlers.archiveResult({ connection: connection.id, id: state.outbox[0].id }, caller),
        /RESULT_RECONCILIATION_REQUIRED/,
      )
    assert.equal(
      (await bob.client.request(`/tasks/${task.id}`, Task)).status,
      drop === "before" ? "running" : "succeeded",
    )
    assert.equal((await workbench.handlers.projects({ connection: "personal" }, caller)).length, 1)
    await workbench.handlers.retryResults({ connection: connection.id }, caller)
    assert.equal(state.outbox.length, 0)
    assert.equal((await bob.client.request(`/tasks/${task.id}`, Task)).status, "succeeded")
    assert.equal(model.requests.length, calls + 1)
    const data = await bob.client.request(`/workspaces/${space.id}`, Schema.JsonObject)
    assert.equal(
      data.messages.filter((message) => message.task_id === task.id && message.intent === "result").length,
      1,
    )
    await workbench.handlers.runAgent(run, caller)
  }

  const held = model.holdNext()
  stage = "native cancellation"
  const cancelled = await requestWork("Cancel a live native request")
  await bounded(held.received, 15000)
  await bob.client.request(`/tasks/${cancelled.id}/cancel`, Task, { method: "POST", data: {} })
  await eventually(
    () => bob.client.request(`/tasks/${cancelled.id}`, Task),
    (task) => task.status === "cancelled",
  )
  await bounded(held.closed, 10000)
  assert.equal(state.outbox.length, 0)

  const lost = model.holdNext()
  stage = "uncertain execution"
  const uncertain = await requestWork("Do not repeat uncertain native execution")
  await bounded(lost.received, 15000)
  transport.offline = true
  await jobState((snapshot) =>
    snapshot.jobs.some(
      (job) => job.task === uncertain.id && job.status === "blocked" && job.error === "OUTCOME_UNCERTAIN",
    ),
  )
  await bounded(lost.closed, 10000)
  transport.offline = false
  await eventually(
    () => bob.client.request(`/tasks/${uncertain.id}`, Task),
    (task) => task.status === "reconciling",
  )
  const calls = model.requests.length
  const worker = await workbench.handlers.runAgent(run, caller)
  await jobState((snapshot) => snapshot.jobs.some((job) => job.id === worker && job.status === "waiting"))
  assert.equal(model.requests.length, calls)
  await workbench.handlers.stopAgent({ id: worker }, caller)

  stage = "memory-only restart and explicit result archival"
  const recoveryAgent = await workbench.handlers.createAgent(
    { connection: connection.id, project: project.id, name: "Recovery agent", handle: "recovery-agent" },
    caller,
  )
  const recoveryRun = { ...run, agent: recoveryAgent.id }
  await workbench.handlers.runAgent(recoveryRun, caller)
  transport.drop = "after"
  const recoveryTask = await requestWork("Completed result survives a memory-only restart", recoveryAgent.id)
  await jobState((snapshot) => snapshot.jobs.some((job) => job.task === recoveryTask.id && job.status === "blocked"))
  assert.equal(state.outbox.length, 1)
  const saved = JSON.stringify(state)
  const result = JSON.stringify(state.outbox[0].payload)
  const generationCount = model.requests.length
  controller.abort()
  await workbench.close()
  state = Schema.decodeUnknownSync(PersistentState)(JSON.parse(saved))
  const resumed = new AbortController()
  controllers.push(resumed)
  workbench = makeWorkbench(resumed.signal)
  const resumedCaller = { window: 1, signal: resumed.signal }
  const signIn = await workbench.handlers.connect(
    { name: connection.name, url, connection: connection.id },
    resumedCaller,
  )
  await alice.client.request("/auth/device/approve", Schema.JsonObject, {
    method: "POST",
    data: { user_code: signIn.userCode },
  })
  assert.equal((await workbench.handlers.connectPoll({ id: signIn.id }, resumedCaller)).connection.id, connection.id)
  await assert.rejects(
    async () => workbench.handlers.retryResults({ connection: connection.id }, resumedCaller),
    /RESULT_RECONCILIATION_REQUIRED/,
  )
  assert.equal(JSON.stringify(state.outbox[0].payload), result)
  await workbench.handlers.archiveResult({ connection: connection.id, id: state.outbox[0].id }, resumedCaller)
  assert.equal(state.outbox[0].archived, true)
  assert.equal(JSON.stringify(state.outbox[0].payload), result)
  const recoveredWorker = await workbench.handlers.runAgent(recoveryRun, resumedCaller)
  await jobState((snapshot) => snapshot.jobs.some((job) => job.id === recoveredWorker && job.status === "waiting"))
  assert.equal(model.requests.length, generationCount)

  const output = join(root, ".markov/verification/desktop")
  await mkdir(output, { recursive: true })
  await writeFile(
    join(output, "native-runtime.json"),
    JSON.stringify(
      {
        upstream: pinned,
        two_person_handoff: true,
        actual_native_transport: true,
        shared_only_prompt: true,
        native_agent_project_scope: true,
        private_session_unchanged: true,
        result_outbox: ["lost_before_commit", "lost_after_commit"],
        cancellation_acknowledged: true,
        uncertain_execution_reconciled_without_repeat: true,
        memory_only_restart_preserves_result: true,
        archive_requires_terminal_hub_state: true,
        model_calls: model.requests.length,
        model: "controlled localhost fixture; no scientific validation",
      },
      null,
      2,
    ),
  )
  console.log("Actual OpenCode transport: handoff, private-session isolation, result outbox and cancellation verified.")
} catch (error) {
  console.error(`Native runtime verification failed at: ${stage}`)
  throw error
} finally {
  controllers.forEach((controller) => controller.abort())
  await workbench?.close()
  hub.kill()
  await bounded(once(hub, "exit"), 5000).catch(() => hub.kill("SIGKILL"))
  await command(cli, ["service", "stop"], environment, 10000).catch(() => undefined)
  proxy.closeAllConnections()
  await new Promise((resolve) => proxy.close(resolve))
  await model.close()
  await rm(temporary, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
}
