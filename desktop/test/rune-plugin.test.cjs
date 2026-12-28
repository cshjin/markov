const test = require("node:test")
const assert = require("node:assert/strict")
const crypto = require("node:crypto")
const { sha256 } = require("../rune-plugin/lib/sha256.js")
const { createHubClient, originOf } = require("../rune-plugin/lib/http.js")
const { createOutbox, pathFor } = require("../rune-plugin/lib/outbox.js")
const { createSecrets, profileKey } = require("../rune-plugin/lib/secrets.js")
const { parseReadyLine, startPersonal } = require("../rune-plugin/lib/personal.js")
const { createJobs } = require("../rune-plugin/lib/jobs.js")
const { createWorkbench } = require("../rune-plugin/lib/workbench.js")
const Module = require("node:module")

test("pure JavaScript SHA-256 matches Node crypto for empty, ASCII, UTF-8, and large inputs", () => {
  for (const value of ["", "abc", "Markov 科学 discovery 🧪", "x".repeat(1024 * 1024)]) {
    assert.equal(sha256(value), crypto.createHash("sha256").update(value, "utf8").digest("hex"))
  }
})

test("hub client limits origins and sends bearer only to exact-origin /v1 paths", async () => {
  assert.equal(originOf("https://markov.example/"), "https://markov.example")
  assert.equal(originOf("http://127.0.0.1:8000"), "http://127.0.0.1:8000")
  assert.throws(() => originOf("http://markov.example"), /HTTPS_OR_LOOPBACK_REQUIRED/)
  const calls = []
  const client = createHubClient("https://markov.example", "secret-test-token", async (request) => {
    calls.push(request)
    return { ok: true, status: 200, json: { ok: true } }
  })
  await client.request("/v1/me")
  assert.equal(calls[0].headers.Authorization, "Bearer secret-test-token")
  await assert.rejects(() => client.request("/admin"), /INVALID_HUB_PATH/)
  const redirect = createHubClient("https://markov.example", "", async () => ({ ok: false, status: 302 }))
  await assert.rejects(() => redirect.request("/v1/me"), /REDIRECT_REFUSED/)
})

test("outbox refuses upload when atomic persistence is not confirmed and replays before claims", async () => {
  const files = new Map()
  const app = {
    allowWrite: false,
    async WriteDataFileAsync(path, text) {
      if (this.allowWrite) files.set(path, text)
      return { ok: this.allowWrite === true, error: this.allowWrite ? undefined : "disk full" }
    },
    async ListDataDirAsync() {
      return [...files.keys()].map((path) => ({
        name: path.split("/").pop(),
        path,
        isDir: false,
        size: 0,
        modified: 0,
      }))
    },
    async ReadDataFileAsync(path) {
      return files.get(path) || null
    },
    async DeleteDataFileAsync(path) {
      return files.delete(path)
    },
  }
  const box = createOutbox(app)
  await assert.rejects(() => box.persist({ attemptId: "a".repeat(32) }), /disk full/)
  assert.throws(() => pathFor("../escape"), /INVALID_ATTEMPT_ID/)
  files.set(
    `outbox/${"b".repeat(32)}.json`,
    JSON.stringify({ attemptId: "b".repeat(32), route: "/v1/result", payload: { result: true } }),
  )
  const delivered = []
  assert.deepEqual(await box.replay(async (receipt) => delivered.push(receipt.attemptId)), ["b".repeat(32)])
  assert.deepEqual(delivered, ["b".repeat(32)])
})

test("secrets enforce key/value bounds and disclose memory-only fallback", async () => {
  const memory = createSecrets({ Available: () => false })
  assert.deepEqual(await memory.set("ms-v1-test", "private"), { stored: true, storage: "memory" })
  assert.equal(await memory.get("ms-v1-test"), "private")
  assert.equal(memory.storage(), "memory")
  await assert.rejects(() => memory.set("bad key", "x"), /INVALID_SECRET_KEY/)
  await assert.rejects(() => memory.set("too-big", "x".repeat(2561)), /SECRET_LIMIT_EXCEEDED/)
  assert.match(profileKey("personal", "runner", "one"), /^ms-v1-/)
})

test("personal handshake is bounded and loopback-only; quit closes stdin", async () => {
  const handle = {
    Output: {
      Connect(fn) {
        this.fn = fn
      },
    },
    Write(text, close) {
      this.last = { text, close }
      return true
    },
  }
  const process = {
    Spawn(spec) {
      this.spec = spec
      return handle
    },
  }
  const child = startPersonal(process, { dataDir: "personal" })
  assert.equal(process.spec.program, "markov-core")
  assert.equal(process.spec.keepStdin, true)
  handle.Output.fn(
    "stdout",
    JSON.stringify({
      protocol: "markov.desktop/1",
      version: "0.2.0",
      url: "http://127.0.0.1:8421",
      token: "private",
      user_id: "u",
      project_id: "p",
      workspace_id: "w",
    }) + "\n",
  )
  assert.equal((await child.ready).token, "private")
  child.stop()
  assert.deepEqual(handle.last, { text: "", close: true })
  assert.throws(
    () =>
      parseReadyLine(
        JSON.stringify({
          protocol: "markov.desktop/1",
          version: "x",
          url: "http://evil.example",
          token: "x",
          user_id: "u",
          project_id: "p",
          workspace_id: "w",
        }) + "\n",
      ),
    /INVALID_PERSONAL_HANDSHAKE/,
  )
  assert.throws(() => parseReadyLine("x".repeat(8193)), /INVALID_PERSONAL_HANDSHAKE/)
})

test("native jobs verifies prompt, saves result before upload, and never reports lease failure as cancellation", async () => {
  const calls = []
  const receipts = []
  const outbox = {
    async replay() {},
    async persist(receipt) {
      receipts.push(receipt)
    },
    async archiveAfterReconciliation(id) {
      calls.push(["archive", id])
    },
  }
  let heartbeat
  const server = {
    async engineInfo() {
      return { version: "2.6.7" }
    },
    async request(path, options) {
      calls.push([path, options && options.data])
      if (path.endsWith("/ack")) return { cancellation_requested: false }
      if (path.endsWith("/heartbeat")) throw new Error("transport failed")
      return { ok: true }
    },
    startHeartbeat(fn) {
      heartbeat = fn
      return {
        async stop() {
          await heartbeat()
        },
      }
    },
    async generate() {
      await heartbeat()
      return { text: "Verified result with provenance." }
    },
  }
  const jobs = createJobs({ server, outbox })
  await jobs.replayOutbox()
  await jobs.verifyEngine()
  const prompt = "A frozen stateless prompt"
  const claim = {
    task: { id: "task-1", manifest_sha256: "manifest-hash" },
    attempt: { id: "a".repeat(32), epoch: 1 },
    context: { manifest_sha256: "manifest-hash" },
    lease_seconds: 30,
    native_runtime: {
      protocol: "opencode-v2.2.5/stateless-generation",
      prompt,
      prompt_sha256: sha256(prompt),
      max_duration_seconds: 120,
      max_output_chars: 10000,
    },
  }
  const outcome = await jobs.executeClaim(claim)
  assert.equal(outcome.status, "OUTCOME_UNCERTAIN")
  assert.equal(receipts.length, 1)
  assert.equal(
    calls.some(([path]) => String(path).endsWith("/cancelled")),
    false,
  )
  assert.equal(
    calls.some(([path]) => String(path).endsWith("/result")),
    false,
  )
  assert.equal(receipts[0].route, "/tasks/task-1/attempts/" + "a".repeat(32) + "/result")
  await assert.rejects(
    () => jobs.executeClaim({ ...claim, native_runtime: { ...claim.native_runtime, prompt_sha256: "bad" } }),
    /INPUT_INTEGRITY_ERROR/,
  )
  const wrongVersion = createJobs({
    server: {
      ...server,
      async engineInfo() {
        return { version: "2.5.1" }
      },
      startHeartbeat: undefined,
    },
    outbox,
  })
  await wrongVersion.replayOutbox()
  await assert.rejects(() => wrongVersion.verifyEngine(), /NATIVE_VERSION_UNTESTED/)
})

test("workbench session attachment preserves exact published reference", async () => {
  const attached = []
  const wb = createWorkbench({
    store: { value: {}, set() {} },
    connections: { list: () => [], setPersonal() {} },
    personal: {
      async ensure() {
        return { url: "http://127.0.0.1:8421", token: "private" }
      },
    },
  })
  await wb.useInSession(
    { workspace: "w1", kind: "artifact", target: "sha256:abc", label: "Analysis figure" },
    {
      AttachNote(note) {
        attached.push(note)
        return "attached"
      },
    },
  )
  assert.match(attached[0].text, /sha256:abc/)
  assert.equal(attached[0].origin, "markovstudio")
})

test("app-half embed credential is returned only as an opaque handle", async () => {
  const appPath = require.resolve("../rune-plugin/app.js")
  const originalLoad = Module._load
  let factory
  Module._load = function (request, parent, isMain) {
    if (request === "@opencode/plugin")
      return {
        defineApp(fn) {
          factory = fn
          return fn
        },
      }
    return originalLoad.call(this, request, parent, isMain)
  }
  delete require.cache[appPath]
  try {
    require(appPath)
  } finally {
    Module._load = originalLoad
  }

  let outputListener
  const registered = []
  let cleared = 0
  let state = { selected: "personal", connections: [], runners: [], workers: [], outbox: [] }
  const services = {
    App: {
      BeforeQuit: { Connect() {} },
      RegisterMarkovEmbedAuth(origin, token) {
        registered.push({ origin, token })
        return "opaque-handle"
      },
      ClearMarkovEmbedAuth() {
        cleared += 1
        return true
      },
    },
    Process: {
      Spawn() {
        return {
          Output: {
            Connect(fn) {
              outputListener = fn
            },
          },
          Write() {
            return true
          },
        }
      },
    },
    Store: {
      Value() {
        return {
          Get() {
            return state
          },
          Set(value) {
            state = value
          },
        }
      },
    },
    Contracts: {
      Provide(_id, api) {
        return { api, Refresh() {} }
      },
    },
    Secrets: {
      Available() {
        return false
      },
    },
    Http: {
      FetchAsync() {
        throw new Error("not used")
      },
    },
    Server: {
      RequestAsync() {
        throw new Error("not used")
      },
    },
  }
  const previousTask = global.task
  global.task = { spawn() {} }
  const ctx = {
    GetService(name) {
      return services[name]
    },
    Disposing: { Connect() {} },
  }
  const contribution = factory(ctx)
  global.task = previousTask
  const authPromise = contribution.api.ensureAuth()
  assert.equal(typeof outputListener, "function")
  outputListener(
    "stdout",
    JSON.stringify({
      protocol: "markov.desktop/1",
      version: "0.2.0",
      url: "http://127.0.0.1:8421",
      token: "secret-not-in-window",
      user_id: "u",
      project_id: "p",
      workspace_id: "w",
    }) + "\n",
  )
  const auth = await authPromise
  assert.deepEqual(auth, {
    originAuthRef: "opaque-handle",
    allowedOrigin: "http://127.0.0.1:8421",
    baseUrl: "http://127.0.0.1:8421",
  })
  assert.deepEqual(await contribution.api.ensureAuth(), auth)
  assert.equal(registered.length, 1)
  assert.equal(registered[0].token, "secret-not-in-window")
  assert.equal(cleared, 0)
  assert.equal(JSON.stringify(contribution.api).includes("secret-not-in-window"), false)
  assert.equal(JSON.stringify(await contribution.api.context()).includes("secret-not-in-window"), false)
})

test("window half closes old embeds and revokes their auth when the selected location changes", async () => {
  const initPath = require.resolve("../rune-plugin/init.js")
  const originalLoad = Module._load
  let factory
  const registrations = {}
  const ui = new Proxy(
    {},
    {
      get:
        (_target, name) =>
        (...args) => ({ kind: name, args }),
    },
  )
  Module._load = function (request, parent, isMain) {
    if (request === "@opencode/plugin")
      return {
        defineWindow(fn) {
          factory = fn
          return fn
        },
      }
    if (request === "@opencode/ui") return ui
    return originalLoad.call(this, request, parent, isMain)
  }
  delete require.cache[initPath]
  try {
    require(initPath)
  } finally {
    Module._load = originalLoad
  }

  let selected = "personal"
  let bridgeChanged
  let revoked = 0
  let nextEmbed = 0
  const created = []
  const closed = []
  const pending = []
  const api = {
    listLocations: () => ({ selected }),
    ensurePersonal: async () => ({ workspaceUrl: `http://127.0.0.1/${selected}` }),
    ensureAuth: async () => ({ originAuthRef: `auth-${selected}` }),
    revokeEmbedAuths() {
      revoked += 1
    },
  }
  const signal = { Connect() {} }
  const services = {
    App: { VisibilityChanged: signal, Route: () => ({ sessionId: "session-1" }), Announce() {} },
    Embeds: {
      Changed: signal,
      Message: signal,
      async CreateAsync(options) {
        assert.equal(typeof options.originAuthRef, "string")
        created.push(options)
        nextEmbed += 1
        return `embed-${nextEmbed}`
      },
      Close(id) {
        closed.push(id)
      },
      State: () => ({ status: "ready" }),
      PostMessage() {},
    },
    Composer: {},
    Contracts: {
      Use() {
        return {
          Get: () => api,
          Generation: () => 0,
          Changed: {
            Connect(fn) {
              bridgeChanged = fn
            },
          },
        }
      },
    },
    I18n: {},
    System: {},
    Store: { SessionValue: () => ({ Get: () => null, Set() {} }) },
  }
  const previousTask = global.task
  global.task = {
    spawn(fn) {
      const promise = Promise.resolve().then(fn)
      pending.push(promise)
      return promise
    },
  }
  try {
    const ctx = {
      GetService: (name) => services[name],
      CreateEditor: () => ({ Changed: signal }),
      AddPanel: (item) => (registrations.panel = item),
      AddSettingsPage: (item) => (registrations.settings = item),
      AddSlot() {},
      AddTitlebarItem() {},
      AddCommand() {},
      Disposing: signal,
    }
    factory(ctx)
    const view = { Memo: (_key, _dependencies, render) => render() }
    registrations.panel.render(view, { sessionId: "session-1" })
    while (pending.length) await Promise.all(pending.splice(0))
    assert.equal(created.length, 1)
    assert.equal(created[0].originAuthRef, "auth-personal")

    selected = "team-1"
    bridgeChanged()
    while (pending.length) await Promise.all(pending.splice(0))
    assert.equal(revoked, 1)
    assert.deepEqual(closed, ["embed-1"])
    assert.equal(created.length, 2)
    assert.equal(created[1].originAuthRef, "auth-team-1")
    assert.equal(created[1].allowedOrigin, "http://127.0.0.1")
  } finally {
    global.task = previousTask
  }
})
