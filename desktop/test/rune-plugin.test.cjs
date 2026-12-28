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

test("personal handshake handles CRLF, rejects early exit with stderr, and invokes onExit", async () => {
  const handle = {
    Output: {
      Connect(fn) {
        this.fn = fn
      },
    },
    Exited: {
      Connect(fn) {
        this.onExit = fn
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
  let exited = null
  const child = startPersonal(process, {
    dataDir: "personal",
    timeoutMs: 0,
    onExit: (info) => {
      exited = info
    },
  })
  handle.Output.fn("stderr", "port busy\n")
  handle.Exited.onExit({ code: 1, error: "" })
  await assert.rejects(() => child.ready, /PERSONAL_SERVICE_EXITED: port busy/)
  assert.deepEqual(exited, { code: 1, error: "" })

  const crlf = parseReadyLine(
    JSON.stringify({
      protocol: "markov.desktop/1",
      version: "0.2.0",
      url: "http://127.0.0.1:8421",
      token: "private",
      user_id: "u",
      project_id: "p",
      workspace_id: "w",
    }) + "\r\n",
  )
  assert.equal(crlf.url, "http://127.0.0.1:8421")
})

function loadPluginHalf(relativePath, defineName) {
  const targetPath = require.resolve(relativePath)
  const originalLoad = Module._load
  let factory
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
        [defineName](fn) {
          factory = fn
          return fn
        },
      }
    if (request === "@opencode/ui") return ui
    return originalLoad.call(this, request, parent, isMain)
  }
  delete require.cache[targetPath]
  try {
    require(targetPath)
  } finally {
    Module._load = originalLoad
  }
  return factory
}

function makeContractBus() {
  let generation = 0
  let current = null
  const listeners = []

  function cloneData(value) {
    if (value === null || value === undefined) return null
    if (typeof value === "boolean" || typeof value === "number" || typeof value === "string") return value
    if (Array.isArray(value)) return value.map(cloneData)
    if (typeof value === "object") {
      // Mirrors Rune `Data::from_val`: Promises have no enumerable own keys and cross as `{}`.
      const out = {}
      for (const [k, v] of Object.entries(value)) {
        if (v === undefined || typeof v === "function") continue
        out[k] = cloneData(v)
      }
      return out
    }
    return null
  }

  function proxyObject(value) {
    const out = cloneData(value)
    if (value && typeof value === "object") {
      for (const [k, v] of Object.entries(value)) {
        if (typeof v === "function") {
          out[k] = (...args) => cloneData(v(...args.map(cloneData)))
        }
      }
    }
    return out
  }

  return {
    Provide(_id, value) {
      generation += 1
      current = value
      for (const fn of listeners.slice()) fn()
      // Mirrors Rune `contracts.rs`: Refresh() is a no-op; Provide() drives updates.
      return { Withdraw() {}, Refresh() {} }
    },
    Use() {
      return {
        State: () => (current ? "active" : "pending"),
        Generation: () => generation,
        Get: () => (current ? proxyObject(current) : null),
        Changed: {
          Connect(fn) {
            listeners.push(fn)
          },
        },
      }
    },
  }
}

test("app-half and window-half work end-to-end across Rune synchronous Contracts without exposing tokens", async () => {
  const appFactory = loadPluginHalf("../rune-plugin/app.js", "defineApp")
  const winFactory = loadPluginHalf("../rune-plugin/init.js", "defineWindow")
  const contracts = makeContractBus()

  const spawns = []
  const registered = []
  let cleared = 0
  let state = { selected: "personal", connections: [], runners: [], workers: [], outbox: [] }
  const pendingTasks = []
  const previousTask = global.task
  global.task = {
    spawn(fn) {
      const promise = Promise.resolve().then(fn)
      pendingTasks.push(promise)
      return promise
    },
    delay(_sec, fn) {
      const promise = Promise.resolve().then(fn)
      pendingTasks.push(promise)
      return promise
    },
  }

  const drain = async () => {
    while (pendingTasks.length) {
      await Promise.all(pendingTasks.splice(0))
      await new Promise((resolve) => setImmediate(resolve))
    }
  }

  try {
    const appServices = {
      App: {
        BeforeQuit: { Connect() {} },
        RegisterMarkovEmbedAuth(origin, token) {
          registered.push({ origin, token })
          return `opaque-handle-${registered.length}`
        },
        ClearMarkovEmbedAuth() {
          cleared += 1
          return true
        },
      },
      Process: {
        Spawn(spec) {
          const proc = {
            spec,
            outputFn: null,
            exitFn: null,
            Output: {
              Connect(fn) {
                proc.outputFn = fn
              },
            },
            Exited: {
              Connect(fn) {
                proc.exitFn = fn
              },
            },
            Write() {
              return true
            },
          }
          spawns.push(proc)
          return proc
        },
      },
      Store: {
        Value() {
          return {
            Get: () => state,
            Set(value) {
              state = value
            },
          }
        },
      },
      Contracts: contracts,
      Secrets: { Available: () => false },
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
      Console: { Error() {}, Log() {} },
    }
    appFactory({ GetService: (name) => appServices[name], Disposing: { Connect() {} } })
    await drain()

    const registrations = {}
    const createdEmbeds = []
    const closedEmbeds = []
    const panelActions = []
    const openedSettings = []
    const focusedTabs = []
    const toasts = []
    let revVersion = 0
    let route = { kind: "session", sessionId: "session-1" }
    let tabs = []
    const noopSignal = { Connect() {} }
    const winServices = {
      App: {
        VisibilityChanged: noopSignal,
        Route: () => route,
        Announce() {},
      },
      Embeds: {
        Changed: noopSignal,
        Message: noopSignal,
        async CreateAsync(options) {
          assert.equal(typeof options.originAuthRef, "string")
          createdEmbeds.push(options)
          return `embed-${createdEmbeds.length}`
        },
        Close(id) {
          closedEmbeds.push(id)
        },
        State: () => ({ status: "ready", url: "http://127.0.0.1:8421/", title: "Markov", loading: false }),
        PostMessage() {
          return true
        },
      },
      Composer: {},
      Contracts: contracts,
      Layout: {
        OpenPanel(id, opts) {
          panelActions.push(["open", id, opts])
        },
        TogglePanel(id, opts) {
          panelActions.push(["toggle", id, opts])
        },
        OpenSettings(id) {
          openedSettings.push(id)
        },
      },
      Tabs: {
        List: () => tabs,
        Focus(id) {
          focusedTabs.push(id)
        },
      },
      System: { OpenExternal() {} },
      Store: { SessionValue: () => ({ Get: () => null, Set() {} }) },
      Toast: {
        Info(t, d) {
          toasts.push(["info", t, d])
        },
        Success(t, d) {
          toasts.push(["success", t, d])
        },
        Error(t, d) {
          toasts.push(["error", t, d])
        },
      },
      Console: { Error() {}, Log() {} },
    }
    const editors = []
    winFactory({
      GetService: (name) => winServices[name],
      CreateSignal: () => ({
        Version: () => revVersion,
        Fire() {
          revVersion += 1
        },
      }),
      CreateEditor: (initial) => {
        const ed = { text: initial, ver: 0, Text: () => ed.text, Version: () => ed.ver, Changed: noopSignal }
        editors.push(ed)
        return ed
      },
      AddPanel: (item) => (registrations.panel = item),
      AddSettingsPage: (item) => (registrations.settings = item),
      AddSlot() {},
      AddTitlebarItem: (item) => (registrations.titlebar = item),
      AddCommand: (item) => (registrations.command = item),
      Disposing: noopSignal,
    })

    // 1. Settings page renders cleanly with no TypeError and shows MarkovStudio title.
    assert.equal(registrations.settings.title, "MarkovStudio")
    assert.equal(registrations.settings.icon, "flask")
    const view = { Memo: (_key, _version, render) => render() }
    const settingsTree = registrations.settings.render(view)
    assert.equal(settingsTree.kind, "col")

    // 2. Titlebar item toggles panel in a session, focuses an open session tab from settings, or opens settings on Home.
    registrations.titlebar.run()
    assert.deepEqual(panelActions, [["toggle", "research-studio", { sessionId: "session-1" }]])
    route = { kind: "home" }
    registrations.titlebar.run()
    assert.deepEqual(openedSettings, ["local-servers"])
    route = { kind: "settings", settingsPage: "markovstudio.local-servers" }
    tabs = [{ id: "tab-1", kind: "session", sessionId: "session-1", active: true }]
    registrations.titlebar.run()
    assert.deepEqual(focusedTabs, ["tab-1"])
    assert.deepEqual(panelActions[1], ["open", "research-studio", { sessionId: "session-1" }])
    route = { kind: "session", sessionId: "session-1" }

    // 3. Early markov-core exit surfaces an error card with Retry; pressing Retry respawns and loads ui.embed.
    const loadingNode = registrations.panel.render(view, { sessionId: "session-1" })
    assert.equal(loadingNode.kind, "col")
    await new Promise((resolve) => setImmediate(resolve))
    assert.equal(spawns.length, 1)
    spawns[0].outputFn("stderr", "temporary port conflict\n")
    spawns[0].exitFn({ code: 1, error: "" })
    await drain()
    const errorNode = registrations.panel.render(view, { sessionId: "session-1" })
    assert.equal(errorNode.kind, "col")
    assert.equal(errorNode.args[0].key, "embed-start-error")
    assert.ok(toasts.some(([kind]) => kind === "error"))
    const retryRow = errorNode.args[1][2]
    const retryButton = retryRow.args[1][0]
    assert.equal(retryButton.args[0].key, "retry-start")
    retryButton.args[0].onPress()
    await new Promise((resolve) => setImmediate(resolve))
    assert.equal(spawns.length, 2)
    spawns[1].outputFn(
      "stdout",
      JSON.stringify({
        protocol: "markov.desktop/1",
        version: "0.2.0",
        url: "http://127.0.0.1:8421",
        token: "secret-not-in-window",
        user_id: "u",
        project_id: "p",
        workspace_id: "w",
      }) + "\r\n",
    )
    await drain()

    assert.equal(registered.length, 1)
    assert.equal(registered[0].token, "secret-not-in-window")
    assert.equal(createdEmbeds.length, 1)
    assert.equal(createdEmbeds[0].originAuthRef, "opaque-handle-1")
    assert.equal(createdEmbeds[0].allowedOrigin, "http://127.0.0.1:8421")
    assert.ok(revVersion > 0)
    const embedNode = registrations.panel.render(view, { sessionId: "session-1" })
    assert.equal(embedNode.kind, "embed")
    assert.equal(embedNode.args[0].embed, "embed-1")

    // Verify no raw token ever crossed into the window-half contract snapshot.
    const snap = contracts.Use().Get()
    assert.equal(JSON.stringify(snap).includes("secret-not-in-window"), false)
    assert.equal(cleared, 0)

    // 4. Repeat ensureAuth reuses the existing handle without clearing or re-registering.
    const repeatCall = snap.request("ensureAuth")
    assert.equal(typeof repeatCall, "string")
    await drain()
    assert.equal(registered.length, 1)
    assert.equal(cleared, 0)
    assert.deepEqual(contracts.Use().Get().results[repeatCall], {
      ok: true,
      value: {
        originAuthRef: "opaque-handle-1",
        allowedOrigin: "http://127.0.0.1:8421",
        baseUrl: "http://127.0.0.1:8421",
      },
    })
  } finally {
    global.task = previousTask
  }
})

test("window half closes old embeds and revokes their auth when the selected location changes", async () => {
  const winFactory = loadPluginHalf("../rune-plugin/init.js", "defineWindow")
  const registrations = {}
  let selected = "personal"
  let bridgeChanged
  let revoked = 0
  let nextEmbed = 0
  let callCount = 0
  const results = {}
  const created = []
  const closed = []
  const pending = []
  const snap = () => ({
    locations: {
      personal: { id: "personal", name: "Local", status: "ready", url: "http://127.0.0.1:8421" },
      connections: [],
      selected,
    },
    context: { credentialStorage: "memory", workers: [], jobs: [], outbox: [] },
    localError: null,
    results,
    request(kind) {
      const id = String(++callCount)
      if (kind === "ensureAuth") {
        results[id] = {
          ok: true,
          value: {
            originAuthRef: `auth-${selected}`,
            allowedOrigin: selected === "personal" ? "http://127.0.0.1:8421" : "https://team.example",
            baseUrl: selected === "personal" ? "http://127.0.0.1:8421" : "https://team.example",
          },
        }
      }
      return id
    },
    revokeEmbedAuths() {
      revoked += 1
      return true
    },
  })
  const signal = { Connect() {} }
  const services = {
    App: { VisibilityChanged: signal, Route: () => ({ kind: "session", sessionId: "session-1" }), Announce() {} },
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
      PostMessage() {
        return true
      },
    },
    Composer: {},
    Contracts: {
      Use() {
        return {
          State: () => "active",
          Get: snap,
          Generation: () => callCount,
          Changed: {
            Connect(fn) {
              bridgeChanged = fn
            },
          },
        }
      },
    },
    Layout: { OpenPanel() {}, TogglePanel() {}, OpenSettings() {} },
    System: {},
    Store: { SessionValue: () => ({ Get: () => null, Set() {} }) },
    Toast: { Info() {}, Success() {}, Error() {} },
    Console: { Error() {}, Log() {} },
  }
  const previousTask = global.task
  global.task = {
    spawn(fn) {
      const promise = Promise.resolve().then(fn)
      pending.push(promise)
      return promise
    },
    delay(_sec, fn) {
      const promise = Promise.resolve().then(fn)
      pending.push(promise)
      return promise
    },
  }
  try {
    let revVer = 0
    winFactory({
      GetService: (name) => services[name],
      CreateSignal: () => ({
        Version: () => revVer,
        Fire() {
          revVer += 1
        },
      }),
      CreateEditor: () => ({ Changed: signal, Text: () => "", Version: () => 0 }),
      AddPanel: (item) => (registrations.panel = item),
      AddSettingsPage: (item) => (registrations.settings = item),
      AddSlot() {},
      AddTitlebarItem() {},
      AddCommand() {},
      Disposing: signal,
    })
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
    assert.equal(created[1].allowedOrigin, "https://team.example")
  } finally {
    global.task = previousTask
  }
})
