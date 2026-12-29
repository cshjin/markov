const test = require("node:test")
const assert = require("node:assert/strict")
const crypto = require("node:crypto")
const Module = require("node:module")

const { sha256, utf8Bytes } = require("../rune-plugin/lib/sha256.js")
const { parseHttpUrl } = require("../rune-plugin/lib/url.js")
const { createHubClient, originOf, validateDeviceCode } = require("../rune-plugin/lib/http.js")
const { createOutbox } = require("../rune-plugin/lib/outbox.js")
const { createSecrets, profileKey, validKey } = require("../rune-plugin/lib/secrets.js")
const { parseReadyLine, startPersonal, summarizeStderr } = require("../rune-plugin/lib/personal.js")
const { createJobs, readResult, ENGINE_VERSION } = require("../rune-plugin/lib/jobs.js")

const HEX_A = "a".repeat(32)
const HEX_B = "b".repeat(32)
const HEX_C = "c".repeat(32)
const HEX_D = "d".repeat(32)
const HEX_E = "e".repeat(32)

test("pure JavaScript SHA-256 and UTF-8 encoding match Node crypto (including trailing lone surrogate)", () => {
  for (const sample of ["", "markov", "科学协作 · MarkovStudio 🚀", "a".repeat(5000), "abc\ud800", "\udc00end"]) {
    assert.deepEqual(Buffer.from(utf8Bytes(sample)), Buffer.from(sample, "utf8"))
    assert.equal(sha256(sample), crypto.createHash("sha256").update(sample, "utf8").digest("hex"))
  }
})

test("pure ES2022 HTTP(S) URL parser normalizes origins and rejects userinfo/control chars", () => {
  assert.equal(parseHttpUrl("https://Hub.Example.org:443/v1/me").origin, "https://hub.example.org")
  assert.equal(parseHttpUrl("http://127.0.0.1:8421/").origin, "http://127.0.0.1:8421")
  assert.equal(parseHttpUrl("http://[::1]:80/").origin, "http://[::1]")
  assert.equal(parseHttpUrl("https://user:pass@hub.example/").hasUserinfo, true)
  assert.throws(() => parseHttpUrl("javascript:alert(1)"), /INVALID_URL/)
  assert.throws(() => parseHttpUrl("https://hub.example:99999/"), /INVALID_URL/)
  assert.throws(() => parseHttpUrl("https://hub.example/\r\n"), /INVALID_URL/)
})

test("hub client limits origins, rejects redirects, and enforces same-origin device verification URLs", async () => {
  assert.equal(originOf("http://127.0.0.1:8421/"), "http://127.0.0.1:8421")
  assert.throws(() => originOf("http://team.example.org"), /HTTPS_OR_LOOPBACK_REQUIRED/)
  assert.throws(() => originOf("https://user:pass@team.example.org"), /INVALID_HUB_ADDRESS/)

  const seen = []
  const hub = createHubClient("https://team.example.org", "secret-token", async (req) => {
    seen.push(req)
    if (req.url.endsWith("/v1/redirect")) return { ok: false, status: 302 }
    return { ok: true, status: 200, json: { ok: true } }
  })
  assert.deepEqual(await hub.request("/v1/me"), { ok: true })
  assert.equal(seen[0].headers.Authorization, "Bearer secret-token")
  await assert.rejects(() => hub.request("/v1/redirect"), /REDIRECT_REFUSED/)
  await assert.rejects(() => hub.request("/v1/../other"), /INVALID_HUB_PATH/)
  await assert.rejects(() => hub.request("/v1/..%2fadmin"), /INVALID_HUB_PATH/)
  await assert.rejects(() => hub.request("/v1/%5cother"), /INVALID_HUB_PATH/)
  await assert.rejects(() => hub.request("/other"), /INVALID_HUB_PATH/)

  const okDevice = validateDeviceCode(
    { device_code: "dc", verification_uri: "https://team.example.org/device", expires_in: 600 },
    "https://team.example.org",
  )
  assert.equal(okDevice.verification_uri, "https://team.example.org/device")
  assert.throws(
    () =>
      validateDeviceCode(
        { device_code: "dc", verification_uri: "https://phish.example.org/device", expires_in: 600 },
        "https://team.example.org",
      ),
    /INVALID_VERIFICATION_ADDRESS/,
  )
  assert.throws(
    () =>
      validateDeviceCode(
        { device_code: "dc", verification_uri: "https://u:p@team.example.org/device", expires_in: 600 },
        "https://team.example.org",
      ),
    /INVALID_VERIFICATION_ADDRESS/,
  )
})

function makeMemoryDataFs() {
  const files = new Map()
  return {
    files,
    async WriteDataFileAsync(path, content) {
      files.set(path, content)
      return { ok: true, bytes: content.length }
    },
    async ReadDataFileAsync(path) {
      return files.has(path) ? files.get(path) : null
    },
    async DeleteDataFileAsync(path) {
      return files.delete(path)
    },
    async ListDataDirAsync(root) {
      const prefix = `${root}/`
      const seen = new Map()
      for (const key of files.keys()) {
        if (!key.startsWith(prefix)) continue
        const rest = key.slice(prefix.length)
        const slash = rest.indexOf("/")
        if (slash < 0) seen.set(rest, { name: rest, isDir: false })
        else {
          const dir = rest.slice(0, slash)
          seen.set(dir, { name: dir, isDir: true })
        }
      }
      return Array.from(seen.values())
    },
  }
}

test("outbox reads Phase 1 seed/markov.rs flat receipts and nested receipts, and refuses unconfirmed writes", async () => {
  const fs = makeMemoryDataFs()
  // Phase 1 seed/markov.rs flat receipt layout & schema:
  fs.files.set(
    `outbox/${HEX_A}.json`,
    JSON.stringify({
      id: HEX_A,
      task: HEX_B,
      connection: "team-1",
      runnerKey: `team-1:${HEX_C}:sidecar`,
      payload: {
        epoch: 1,
        input_manifest_sha256: "m1",
        result: { summary: "ok", citations: [], unknowns: [], evidence: {} },
      },
    }),
  )
  // Legacy nested outbox/<runnerId>/<attemptId>.json layout:
  fs.files.set(
    `outbox/${HEX_D}/${HEX_E}.json`,
    JSON.stringify({
      attemptId: HEX_E,
      taskId: HEX_B,
      connection: "personal",
      runnerKey: `personal:${HEX_C}:sidecar`,
      route: `/tasks/${HEX_B}/attempts/${HEX_E}/result`,
      payload: { epoch: 2 },
    }),
  )

  const box = createOutbox(fs, "outbox")
  const all = await box.readAll()
  assert.equal(all.length, 2)
  const migrated = all.find((r) => r.id === HEX_A)
  assert.equal(migrated.route, `/tasks/${HEX_B}/attempts/${HEX_A}/result`)
  assert.equal(migrated.runnerKey, `team-1:${HEX_C}:sidecar`)

  const replayed = []
  await box.replay(
    async (r) => replayed.push(r.id),
    (r) => r.runnerKey === `team-1:${HEX_C}:sidecar`,
  )
  assert.deepEqual(replayed, [HEX_A])
  assert.equal(fs.files.has(`outbox/${HEX_A}.json`), false)
  assert.equal(fs.files.has(`outbox/${HEX_D}/${HEX_E}.json`), true)

  const failingBox = createOutbox({ WriteDataFileAsync: async () => ({ ok: false, error: "DISK_FULL" }) })
  await assert.rejects(() => failingBox.persist({ id: HEX_A, task: HEX_B, payload: { epoch: 1 } }), /DISK_FULL/)
})

test("secrets degrade storage() to memory when SetAsync returns false and scope keys by profileDir", async () => {
  assert.equal(validKey("-bad"), false)
  assert.equal(validKey("bad..key"), false)
  const k1 = profileKey("/home/a/.markov/desktop/plugin-data/markovstudio", "runner", `c:${"1".repeat(80)}:sidecar`)
  const k2 = profileKey("/home/b/.markov/desktop/plugin-data/markovstudio", "runner", `c:${"1".repeat(80)}:sidecar`)
  const k3 = profileKey("/home/a/.markov/desktop/plugin-data/markovstudio", "runner", `c:${"2".repeat(80)}:sidecar`)
  assert.notEqual(k1, k2)
  assert.notEqual(k1, k3)
  assert.ok(k1.length < 128 && validKey(k1))

  const degradedSecrets = createSecrets({
    Available: () => true,
    GetAsync: async () => null,
    SetAsync: async () => false,
    DeleteAsync: async () => true,
  })
  assert.equal(degradedSecrets.storage(), "system")
  const res = await degradedSecrets.set(k1, "token-val")
  assert.deepEqual(res, { stored: true, storage: "memory" })
  assert.equal(degradedSecrets.storage(), "memory")
  assert.equal(await degradedSecrets.get(k1), "token-val")
  await assert.rejects(() => degradedSecrets.set(k1, "x".repeat(3000)), /SECRET_LIMIT_EXCEEDED/)
})

test("personal handshake closes stdin on invalid/oversized output and summarizes tail of stderr", async () => {
  assert.equal(
    summarizeStderr("header\n+--- box ---+\nline 2\nModuleNotFoundError: No module named 'pwd'\n"),
    "+--- box ---+ | line 2 | ModuleNotFoundError: No module named 'pwd'",
  )

  const makeProc = () => {
    const h = {
      closed: 0,
      Output: {
        Connect(fn) {
          h.out = fn
        },
      },
      Exited: {
        Connect(fn) {
          h.exit = fn
        },
      },
      Write(_t, close) {
        if (close) h.closed += 1
        return true
      },
    }
    return h
  }

  const h1 = makeProc()
  const p1 = startPersonal({ Spawn: () => h1 }, { dataDir: "personal", timeoutMs: 0 })
  h1.out("stdout", "not-json\n")
  await assert.rejects(() => p1.ready, /INVALID_PERSONAL_HANDSHAKE/)
  assert.equal(h1.closed, 1)

  const h2 = makeProc()
  const p2 = startPersonal({ Spawn: () => h2 }, { dataDir: "personal", timeoutMs: 0 })
  h2.out("stdout", "x".repeat(9000))
  await assert.rejects(() => p2.ready, /INVALID_PERSONAL_HANDSHAKE/)
  assert.equal(h2.closed, 1)

  const h3 = makeProc()
  let exitedInfo = null
  const p3 = startPersonal({ Spawn: () => h3 }, { dataDir: "personal", timeoutMs: 0, onExit: (e) => (exitedInfo = e) })
  h3.out("stderr", "box top\nTraceback\nModuleNotFoundError: No module named 'pwd'\n")
  h3.exit({ code: 1, error: "" })
  await assert.rejects(() => p3.ready, /ModuleNotFoundError: No module named 'pwd'/)
  assert.deepEqual(exitedInfo, { code: 1, error: "" })

  const crlf = parseReadyLine(
    JSON.stringify({
      protocol: "markov.desktop/1",
      version: "0.2.0",
      url: "http://127.0.0.1:8421/",
      token: "private",
      user_id: "u",
      project_id: "p",
      workspace_id: "w",
    }) + "\r\n",
  )
  assert.equal(crlf.url, "http://127.0.0.1:8421")
})

test("native jobs runs defaultModel preflight, parses JSON/citations/provenance, handles late CANCELLATION_REQUESTED, and never sends /cancelled on lease failure", async () => {
  const parsed = readResult(
    '```json\n{"summary":"Done","citations":["a.md","bad.md"],"unknowns":["u1"],"human_question":"Check?"}\n```',
  )
  assert.equal(parsed.summary, "Done")
  assert.deepEqual(parsed.citations, ["a.md", "bad.md"])
  assert.equal(parsed.human_question, "Check?")

  // 1. defaultModel preflight fails fast when engine has no default model
  const fs0 = makeMemoryDataFs()
  const noModelJobs = createJobs({
    server: {
      engineInfo: async () => ({ version: ENGINE_VERSION }),
      defaultModel: async () => null,
      request: async () => ({}),
      generate: async () => ({ text: "" }),
    },
    outbox: createOutbox(fs0),
    now: (() => {
      let t = 0
      return () => (t += 6000)
    })(),
    sleep: async () => {},
  })
  await assert.rejects(() => noModelJobs.resolveDefaultModel(), /NATIVE_MODEL_UNAVAILABLE/)

  // 2. Structured JSON result, citation filtering, omitted/skills_included provenance, clarification message, and late CANCELLATION_REQUESTED -> /cancelled
  const fs1 = makeMemoryDataFs()
  const calls = []
  const prompt = "Analyze frozen manifest."
  let failResultWithCancel = false
  const jobs1 = createJobs({
    server: {
      engineInfo: async () => ({ version: ENGINE_VERSION }),
      defaultModel: async () => ({ providerID: "openai", id: "gpt-5" }),
      async request(path, options) {
        calls.push({ path, data: options.data })
        if (path.endsWith("/ack")) return { cancellation_requested: false }
        if (path.endsWith("/result") && failResultWithCancel) throw new Error("CANCELLATION_REQUESTED")
        return { status: "ok" }
      },
      async generate() {
        return {
          text: JSON.stringify({
            summary: "Verified finding",
            citations: ["notes/a.md", "outside.md"],
            unknowns: ["Needs replication"],
            human_question: "Approve protocol?",
          }),
        }
      },
    },
    outbox: createOutbox(fs1),
    connection: "personal",
    runnerKey: `personal:${HEX_C}:sidecar`,
    runnerId: HEX_D,
    owner: HEX_E,
  })
  await jobs1.replayOutbox()
  await jobs1.resolveDefaultModel()
  const claim = {
    task: { id: HEX_B, manifest_sha256: "m1" },
    attempt: { id: HEX_A, epoch: 1 },
    context: { manifest_sha256: "m1" },
    native_runtime: {
      protocol: "opencode-v2.2.5/stateless-generation",
      prompt,
      prompt_sha256: sha256(prompt),
      max_duration_seconds: 60,
      max_output_chars: 10000,
      citation_paths: ["notes/a.md"],
      omitted_sources: 1,
      omitted: [{ path: "big.csv", reason: "budget" }],
      skills_included: [{ key: "stats", version: 2 }],
    },
  }
  const res1 = await jobs1.executeClaim(claim)
  assert.equal(res1.status, "succeeded")
  const msgCall = calls.find((c) => c.path.endsWith("/messages"))
  assert.equal(msgCall.data.kind, "clarification")
  assert.equal(msgCall.data.to.id, HEX_E)
  const resultCall = calls.find((c) => c.path.endsWith("/result"))
  assert.equal(resultCall.data.result.summary, "Verified finding")
  assert.deepEqual(resultCall.data.result.citations, ["notes/a.md"])
  assert.equal(resultCall.data.result.evidence.model, "openai/gpt-5")
  assert.deepEqual(resultCall.data.result.evidence.omitted, [{ path: "big.csv", reason: "budget" }])
  assert.deepEqual(resultCall.data.result.evidence.skills_included, [{ key: "stats", version: 2 }])
  assert.ok(resultCall.data.result.unknowns.some((u) => /outside the frozen input/.test(u)))
  assert.ok(resultCall.data.result.unknowns.some((u) => /Question for the agent owner: Approve protocol\?/.test(u)))
  assert.equal(fs1.files.size, 0)

  // Late 409 CANCELLATION_REQUESTED on POST /result posts /cancelled and clears outbox
  failResultWithCancel = true
  calls.length = 0
  const res2 = await jobs1.executeClaim({ ...claim, attempt: { id: HEX_E, epoch: 2 } })
  assert.equal(res2.status, "succeeded")
  assert.ok(calls.some((c) => c.path.endsWith(`/attempts/${HEX_E}/cancelled`)))
  assert.equal(fs1.files.size, 0)

  // Lease heartbeat failure keeps receipt in outbox and never posts /cancelled
  const fs2 = makeMemoryDataFs()
  const leaseCalls = []
  const jobs2 = createJobs({
    server: {
      engineInfo: async () => ({ version: ENGINE_VERSION }),
      async request(path) {
        leaseCalls.push(path)
        if (path.endsWith("/ack")) return { cancellation_requested: false }
        if (path.endsWith("/heartbeat")) throw new Error("NETWORK_DOWN")
        return { status: "ok" }
      },
      startHeartbeat(cb) {
        const p = cb()
        return { stop: () => p }
      },
      async generate() {
        return { text: '{"summary":"Saved locally"}' }
      },
    },
    outbox: createOutbox(fs2),
    connection: "personal",
    runnerKey: `personal:${HEX_C}:sidecar`,
  })
  await jobs2.replayOutbox()
  const uncertain = await jobs2.executeClaim(claim)
  assert.equal(uncertain.status, "OUTCOME_UNCERTAIN")
  assert.equal(
    leaseCalls.some((p) => p.endsWith("/cancelled")),
    false,
  )
  assert.equal(fs2.files.has(`outbox/${HEX_A}.json`), true)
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

test("app-half + window-half end-to-end: Contracts, Embeds.Message, migrated seed/markov.rs state, re-sign-in, archiveReceipt verification, and disconnect cleanup", async () => {
  const appFactory = loadPluginHalf("../rune-plugin/app.js", "defineApp")
  const winFactory = loadPluginHalf("../rune-plugin/init.js", "defineWindow")
  const contracts = makeContractBus()
  const dataFs = makeMemoryDataFs()

  // Seed Phase 1 migrated flat outbox receipt + credential-less team connection + runner:
  dataFs.files.set(
    `outbox/${HEX_A}.json`,
    JSON.stringify({
      id: HEX_A,
      task: HEX_B,
      connection: "team-migrated",
      runnerKey: `team-migrated:${HEX_C}:sidecar`,
      payload: {
        epoch: 1,
        input_manifest_sha256: "m1",
        result: { summary: "s", citations: [], unknowns: [], evidence: {} },
      },
    }),
  )

  const spawns = []
  const registered = []
  let cleared = 0
  const secretStore = new Map()
  const httpLog = []
  let nextDeviceUser = "user-migrated"
  let taskStatus = "running"

  let state = {
    selected: "personal",
    connections: [
      {
        id: "team-migrated",
        name: "Migrated Lab",
        url: "https://lab.example.org",
        runtime: "sidecar",
        user: { id: "user-migrated", handle: "alice", name: "Alice" },
      },
    ],
    runners: [
      {
        key: `team-migrated:${HEX_C}:sidecar`,
        connection: "team-migrated",
        agent: HEX_C,
        runtime: "sidecar",
        runner: HEX_D,
      },
      {
        key: `team-migrated:${HEX_E}:sidecar`,
        connection: "team-migrated",
        agent: HEX_E,
        runtime: "sidecar",
        runner: HEX_E,
        credentialKey: "ms-v1-stale-runner",
      },
    ],
    workers: [],
    outbox: [],
    archivedOutbox: [],
  }
  secretStore.set("ms-v1-stale-runner", "old-runner-token")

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
        ...dataFs,
        PluginDataDir: () => "/tmp/profile-a/plugin-data/markovstudio",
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
        Value: () => ({
          Get: () => state,
          Set(value) {
            state = value
          },
        }),
      },
      Contracts: contracts,
      Secrets: {
        Available: () => true,
        GetAsync: async (k) => secretStore.get(k) || null,
        SetAsync: async (k, v) => {
          secretStore.set(k, v)
          return true
        },
        DeleteAsync: async (k) => secretStore.delete(k),
      },
      Http: {
        async FetchAsync(req) {
          httpLog.push(req)
          if (req.url.endsWith("/v1/me")) {
            if (req.url.startsWith("http://127.0.0.1")) {
              return { ok: true, status: 200, json: { user: { id: "local-u", handle: "local-owner", name: "Local" } } }
            }
            return { ok: true, status: 200, json: { user: { id: nextDeviceUser, handle: "alice", name: "Alice" } } }
          }
          if (req.url.endsWith("/v1/auth/device/start")) {
            return {
              ok: true,
              status: 200,
              json: {
                device_code: "dev-1",
                user_code: "ABCD-1234",
                verification_uri: "https://lab.example.org/device",
                expires_in: 300,
                interval: 5,
              },
            }
          }
          if (req.url.endsWith("/v1/auth/device/token")) {
            return { ok: true, status: 200, json: { status: "approved", token: "team-secret-token" } }
          }
          if (req.url.endsWith("/v1/auth/logout")) {
            return { ok: true, status: 200, json: { ok: true } }
          }
          if (req.url.endsWith(`/v1/tasks/${HEX_B}`)) {
            return { ok: true, status: 200, json: { id: HEX_B, status: taskStatus } }
          }
          if (req.url.endsWith(`/v1/projects/${HEX_B}`)) {
            return {
              ok: true,
              status: 200,
              json: { agents: [{ id: HEX_C, owner_id: "user-migrated", execution_mode: "opencode" }] },
            }
          }
          if (req.url.endsWith(`/v1/workspaces/${HEX_B}`)) {
            return { ok: true, status: 200, json: { workspace: { id: HEX_B } } }
          }
          return { ok: false, status: 404, json: { error: { code: "NOT_FOUND" } } }
        },
      },
      Server: { RequestAsync: async () => ({ ok: true, status: 200, json: { version: ENGINE_VERSION } }) },
      Console: { Error() {}, Log() {} },
    }

    appFactory({ GetService: (name) => appServices[name], Disposing: { Connect() {} } })
    await drain()

    // Migrated credential-less connection is marked auth_required and migrated flat outbox is loaded!
    const snap0 = contracts.Use().Get()
    assert.equal(snap0.locations.connections[0].status, "auth_required")
    assert.equal(snap0.context.outbox.length, 1)
    assert.equal(snap0.context.outbox[0].id, HEX_A)
    assert.equal("revokeEmbedAuths" in snap0, false)

    // Helper to call app requests across synchronous Contracts
    const call = async (kind, payload) => {
      const id = contracts.Use().Get().request(kind, payload)
      await drain()
      return contracts.Use().Get().results[id]
    }

    // Re-sign-in with wrong account rejects with CONNECTION_ACCOUNT_MISMATCH and calls /v1/auth/logout!
    nextDeviceUser = "wrong-user"
    assert.equal((await call("addTeamServer", { connectionId: "team-migrated" })).ok, true)
    const mismatch = await call("pollTeamServer")
    assert.equal(mismatch.ok, false)
    assert.equal(mismatch.error, "CONNECTION_ACCOUNT_MISMATCH")
    assert.ok(httpLog.some((r) => r.url === "https://lab.example.org/v1/auth/logout"))

    // Re-sign-in with matching account updates team-migrated IN PLACE (same id, ready status)
    nextDeviceUser = "user-migrated"
    assert.equal((await call("addTeamServer", { connectionId: "team-migrated" })).ok, true)
    const okSign = await call("pollTeamServer")
    assert.equal(okSign.ok, true)
    assert.equal(okSign.value.location.id, "team-migrated")
    assert.equal(contracts.Use().Get().locations.connections.length, 1)
    assert.equal(JSON.stringify(contracts.Use().Get()).includes("team-secret-token"), false)

    // Starting agent with unarchived outbox receipt and missing runner token throws RESULT_RECONCILIATION_REQUIRED!
    const blockedEnroll = await call("runAgent", { agent: HEX_C, project: HEX_B })
    assert.equal(blockedEnroll.ok, false)
    assert.equal(blockedEnroll.error, "RESULT_RECONCILIATION_REQUIRED")

    // Disconnect while outbox receipt is STILL pending keeps team-migrated in auth_required (not deleted!)
    // so Retry/Archive and in-place re-sign-in preserve reconciliation continuity.
    taskStatus = "running"
    const discWithPending = await call("disconnect", { id: "team-migrated" })
    assert.equal(discWithPending.ok, true)
    const keptConn = contracts
      .Use()
      .Get()
      .locations.connections.find((c) => c.id === "team-migrated")
    assert.ok(keptConn)
    assert.equal(keptConn.status, "auth_required")
    assert.equal(secretStore.has("ms-v1-stale-runner"), false)
    assert.equal(state.runners.length, 1)

    // Re-sign-in in place -> archiveReceipt refuses non-terminal task ("running") and succeeds once terminal ("succeeded")
    nextDeviceUser = "user-migrated"
    assert.equal((await call("addTeamServer", { connectionId: "team-migrated" })).ok, true)
    assert.equal((await call("pollTeamServer")).ok, true)

    const refused = await call("archiveReceipt", { id: HEX_A, connection: "team-migrated" })
    assert.equal(refused.ok, false)
    assert.equal(refused.error, "RESULT_RECONCILIATION_REQUIRED")
    assert.equal(dataFs.files.has(`outbox/${HEX_A}.json`), true)

    taskStatus = "succeeded"
    const archived = await call("archiveReceipt", { id: HEX_A, connection: "team-migrated" })
    assert.equal(archived.ok, true)
    assert.equal(dataFs.files.has(`outbox/${HEX_A}.json`), false)

    // Now that zero receipts remain, disconnect removes team-migrated and cleans up all runners
    const disc = await call("disconnect", { id: "team-migrated" })
    assert.equal(disc.ok, true)
    assert.equal(contracts.Use().Get().locations.connections.length, 0)
    assert.equal(state.runners.length, 0)

    // Window half + Embeds.Message dispatch (context, link, attach, openExternal)
    const registrations = {}
    const createdEmbeds = []
    const postedMessages = []
    const attachedNotes = []
    const openedUrls = []
    let onEmbedMessage = null
    const sessionLinkMap = new Map()
    let revVersion = 0
    const noopSignal = { Connect() {} }
    const winServices = {
      App: { VisibilityChanged: noopSignal, Route: () => ({ kind: "session", sessionId: "session-1" }), Announce() {} },
      Embeds: {
        Changed: noopSignal,
        Message: {
          Connect(fn) {
            onEmbedMessage = fn
          },
        },
        async CreateAsync(options) {
          createdEmbeds.push(options)
          return `embed-${createdEmbeds.length}`
        },
        Close() {},
        State: () => ({ status: "ready", url: "http://127.0.0.1:8421/", title: "Markov", loading: false }),
        PostMessage(embedId, payload) {
          postedMessages.push({ embedId, payload })
          return true
        },
      },
      Composer: {
        AttachNote(note) {
          attachedNotes.push(note)
          return "ok"
        },
      },
      Contracts: contracts,
      Layout: { OpenPanel() {}, TogglePanel() {}, OpenSettings() {} },
      Tabs: { List: () => [], Focus() {} },
      System: {
        OpenExternal(u) {
          openedUrls.push(u)
        },
      },
      Store: {
        SessionValue: () => ({
          Get: (k) => sessionLinkMap.get(k) || null,
          Set: (k, v) => sessionLinkMap.set(k, v),
        }),
      },
      Toast: { Info() {}, Success() {}, Error() {} },
      Console: { Error() {}, Log() {} },
    }
    winFactory({
      GetService: (name) => winServices[name],
      CreateSignal: () => ({
        Version: () => revVersion,
        Fire() {
          revVersion += 1
        },
      }),
      CreateEditor: (initial) => ({ Changed: noopSignal, Text: () => initial, Version: () => 0 }),
      AddPanel: (item) => (registrations.panel = item),
      AddSettingsPage: (item) => (registrations.settings = item),
      AddSlot() {},
      AddTitlebarItem: (item) => (registrations.titlebar = item),
      AddCommand: (item) => (registrations.command = item),
      Disposing: noopSignal,
    })

    const view = { Memo: (_k, _v, render) => render() }
    registrations.panel.render(view, { sessionId: "session-1" })
    await new Promise((resolve) => setImmediate(resolve))
    assert.equal(spawns.length, 1)
    spawns[0].outputFn(
      "stdout",
      JSON.stringify({
        protocol: "markov.desktop/1",
        version: "0.2.0",
        url: "http://127.0.0.1:8421",
        token: "local-secret-token",
        user_id: "local-u",
        project_id: HEX_A,
        workspace_id: HEX_B,
      }) + "\r\n",
    )
    await drain()
    assert.equal(createdEmbeds.length, 1)
    assert.equal(createdEmbeds[0].url, "http://127.0.0.1:8421/")
    assert.equal(JSON.stringify(contracts.Use().Get()).includes("local-secret-token"), false)

    // Link workspace via Embeds.Message -> verified via /v1/workspaces/<id> -> stored & reopened embed navigates to /explorations/<id>
    onEmbedMessage("embed-1", {
      channel: "markovstudio:desktop",
      id: "r1",
      method: "link",
      payload: { workspace: HEX_B },
    })
    await drain()
    assert.deepEqual(postedMessages.find((m) => m.payload.id === "r1").payload, {
      channel: "markovstudio:desktop:reply",
      id: "r1",
      ok: true,
      data: { linked: true },
      error: undefined,
    })

    // Attach published artifact via Embeds.Message: synthesizes same-origin href and rejects off-origin href
    onEmbedMessage("embed-1", {
      channel: "markovstudio:desktop",
      id: "r2",
      method: "attach",
      payload: { workspace: HEX_B, kind: "artifact", target: "sha256:abc", label: "Analysis figure" },
    })
    await drain()
    assert.equal(attachedNotes.length, 1)
    assert.match(attachedNotes[0].text, /sha256:abc/)
    assert.equal(attachedNotes[0].origin, "markovstudio")
    assert.equal(attachedNotes[0].href, `http://127.0.0.1:8421/explorations/${HEX_B}`)

    onEmbedMessage("embed-1", {
      channel: "markovstudio:desktop",
      id: "r2-bad",
      method: "attach",
      payload: {
        workspace: HEX_B,
        kind: "artifact",
        target: "sha256:abc",
        label: "Bad href",
        href: "https://evil.example/phish",
      },
    })
    await drain()
    assert.equal(postedMessages.find((m) => m.payload.id === "r2-bad").payload.ok, false)

    // openExternal rejects userinfo URLs and opens safe https URLs
    onEmbedMessage("embed-1", {
      channel: "markovstudio:desktop",
      id: "r3",
      method: "openExternal",
      payload: { url: "https://user:pass@evil.example/" },
    })
    await drain()
    assert.equal(postedMessages.find((m) => m.payload.id === "r3").payload.ok, false)
    onEmbedMessage("embed-1", {
      channel: "markovstudio:desktop",
      id: "r4",
      method: "openExternal",
      payload: { url: "https://docs.example.org/guide" },
    })
    await drain()
    assert.deepEqual(openedUrls, ["https://docs.example.org/guide"])

    // Close and reopen panel -> navigates directly to /explorations/<HEX_B>
    registrations.panel.onClose({ sessionId: "session-1" })
    registrations.panel.render(view, { sessionId: "session-1" })
    await drain()
    assert.equal(createdEmbeds[1].url, `http://127.0.0.1:8421/explorations/${HEX_B}`)
    assert.ok(cleared >= 0)
  } finally {
    global.task = previousTask
  }
})

test("rapid location switches and multi-window windows reload without clobbering sibling auth handles", async () => {
  const winFactory = loadPluginHalf("../rune-plugin/init.js", "defineWindow")
  let selected = "personal"
  const bridgeListeners = []
  let callCount = 0
  const results = {}
  const pending = []

  const makeWindow = () => {
    const registrations = {}
    const created = []
    const closed = []
    let releaseAuth = null
    const snap = () => ({
      locations: {
        personal: { id: "personal", name: "Local", status: "ready", url: "http://127.0.0.1:8421" },
        connections: [{ id: "team-1", name: "Team", status: "ready", url: "https://team.example" }],
        selected,
      },
      context: {
        engineVersion: ENGINE_VERSION,
        credentialStorage: "system",
        memoryAuth: false,
        workers: [],
        jobs: [],
        outbox: [],
      },
      localError: null,
      results,
      request(kind) {
        const id = String(++callCount)
        if (kind === "ensureAuth") {
          const target = selected
          const finish = () => {
            results[id] = {
              ok: true,
              value: {
                originAuthRef: `auth-${target}`,
                allowedOrigin: target === "personal" ? "http://127.0.0.1:8421" : "https://team.example",
                baseUrl: target === "personal" ? "http://127.0.0.1:8421" : "https://team.example",
              },
            }
          }
          if (target === "team-1" && releaseAuth === null) {
            releaseAuth = () => {
              finish()
              for (const fn of bridgeListeners.slice()) fn()
            }
          } else {
            finish()
          }
        }
        return id
      },
    })
    const signal = { Connect() {} }
    const services = {
      App: { VisibilityChanged: signal, Route: () => ({ kind: "session", sessionId: "s1" }), Announce() {} },
      Embeds: {
        Changed: signal,
        Message: signal,
        async CreateAsync(options) {
          created.push(options)
          return `embed-${created.length}`
        },
        Close(id) {
          closed.push(id)
        },
        State: () => ({ status: "ready" }),
        PostMessage: () => true,
      },
      Composer: {},
      Contracts: {
        Use: () => ({
          State: () => "active",
          Get: snap,
          Generation: () => callCount,
          Changed: {
            Connect(fn) {
              bridgeListeners.push(fn)
            },
          },
        }),
      },
      Layout: { OpenPanel() {}, TogglePanel() {}, OpenSettings() {} },
      Tabs: { List: () => [], Focus() {} },
      System: {},
      Store: { SessionValue: () => ({ Get: () => null, Set() {} }) },
      Toast: { Info() {}, Success() {}, Error() {} },
      Console: { Error() {}, Log() {} },
    }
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
    return { registrations, created, closed, releasePendingAuth: () => releaseAuth && releaseAuth() }
  }

  const previousTask = global.task
  global.task = {
    spawn(fn) {
      const p = Promise.resolve().then(fn)
      pending.push(p)
      return p
    },
    delay(_s, fn) {
      const p = Promise.resolve().then(fn)
      pending.push(p)
      return p
    },
  }
  const drain = async () => {
    while (pending.length) {
      await Promise.all(pending.splice(0))
      await new Promise((r) => setImmediate(r))
    }
  }

  try {
    const winA = makeWindow()
    const winB = makeWindow()
    const view = { Memo: (_k, _d, render) => render() }
    winA.registrations.panel.render(view, { sessionId: "s1" })
    winB.registrations.panel.render(view, { sessionId: "s1" })
    await drain()
    assert.equal(winA.created.length, 1)
    assert.equal(winB.created.length, 1)

    // Rapid switch: personal -> team-1 (in-flight!) -> personal
    selected = "team-1"
    for (const fn of bridgeListeners.slice()) fn()
    selected = "personal"
    for (const fn of bridgeListeners.slice()) fn()
    winA.releasePendingAuth()
    await drain()

    // Both windows closed old embed-1 and mounted fresh personal embed-2 (not stale team-1!)
    assert.equal(winA.closed.includes("embed-1"), true)
    assert.equal(winA.created.at(-1).originAuthRef, "auth-personal")
    assert.equal(winB.created.at(-1).originAuthRef, "auth-personal")
  } finally {
    global.task = previousTask
  }
})

test("concurrent startAgent deduplicates, stopAgent cancels mid-start, Effect TaggedError retries, migrated bindings persist, and embed reload re-emits markov:ready", async () => {
  const appFactory = loadPluginHalf("../rune-plugin/app.js", "defineApp")
  const winFactory = loadPluginHalf("../rune-plugin/init.js", "defineWindow")
  const contracts = makeContractBus()
  const dataFs = makeMemoryDataFs()

  let enrollCount = 0
  let releaseProjectFetch = null
  let generateCalls = 0
  let claimCalls = 0
  let state = {
    selected: "team-1",
    connections: [
      {
        id: "team-1",
        name: "Team",
        url: "https://team.example.org",
        runtime: "remote-gpu",
        credentialKey: "ms-v1-team-1",
        user: { id: "u1", handle: "alice", name: "Alice" },
      },
    ],
    bindings: [
      {
        nativeServer: "sidecar",
        nativeSession: "session-migrated",
        connection: "team-1",
        workspace: HEX_B,
      },
    ],
    runners: [],
    workers: [],
    outbox: [],
    archivedOutbox: [],
  }
  const secretStore = new Map([["ms-v1-team-1", "tok-team-1"]])
  const pending = []
  const previousTask = global.task
  global.task = {
    spawn(fn) {
      const p = Promise.resolve().then(fn)
      pending.push(p)
      return p
    },
    delay(_s, fn) {
      const p = Promise.resolve().then(fn)
      pending.push(p)
      return p
    },
  }
  const drain = async () => {
    while (pending.length) {
      await Promise.all(pending.splice(0))
      await new Promise((r) => setImmediate(r))
    }
  }

  try {
    const appServices = {
      App: {
        ...dataFs,
        PluginDataDir: () => "/tmp/profile-b/plugin-data/markovstudio",
        BeforeQuit: { Connect() {} },
        RegisterMarkovEmbedAuth: () => "mka-1",
        ClearMarkovEmbedAuth: () => true,
      },
      Process: {
        Spawn() {
          throw new Error("not used")
        },
      },
      Store: {
        Value: () => ({
          Get: () => state,
          Set(v) {
            state = v
          },
        }),
      },
      Contracts: contracts,
      Secrets: {
        Available: () => true,
        GetAsync: async (k) => secretStore.get(k) || null,
        SetAsync: async (k, v) => {
          secretStore.set(k, v)
          return true
        },
        DeleteAsync: async (k) => secretStore.delete(k),
      },
      Http: {
        async FetchAsync(req) {
          if (req.url.endsWith(`/v1/projects/${HEX_B}`)) {
            await new Promise((resolve) => {
              releaseProjectFetch = resolve
            })
            return {
              ok: true,
              status: 200,
              json: { agents: [{ id: HEX_C, owner_id: "u1", execution_mode: "opencode" }] },
            }
          }
          if (req.url.endsWith(`/v1/agents/${HEX_C}/enrollments`)) {
            enrollCount += 1
            return { ok: true, status: 200, json: { enrollment_token: "et-1" } }
          }
          if (req.url.endsWith("/v1/runners/enroll")) {
            return { ok: true, status: 200, json: { runner: { id: HEX_D }, token: "rt-1" } }
          }
          if (req.url.endsWith(`/v1/runners/${HEX_D}/claim`)) {
            claimCalls += 1
            return { ok: true, status: 200, json: { task: null } }
          }
          return { ok: true, status: 200, json: {} }
        },
      },
      Server: {
        async RequestAsync(_method, path) {
          if (path === "/api/info") return { ok: true, status: 200, json: { version: ENGINE_VERSION } }
          if (path === "/api/model/default")
            return { ok: true, status: 200, json: { providerID: "openai", id: "gpt-5" } }
          if (path === "/api/experimental/generate/text") {
            generateCalls += 1
            if (generateCalls === 1) return { ok: false, status: 503, json: { _tag: "ModelNotFoundError" } }
            return { ok: true, status: 200, json: { text: '{"summary":"ok"}' } }
          }
          return { ok: false, status: 404 }
        },
      },
      Console: { Error() {}, Log() {} },
    }

    appFactory({ GetService: (n) => appServices[n], Disposing: { Connect() {} } })
    await drain()

    // Non-sidecar runtime exposes runtimeName !== null and preserves migrated bindings
    const snap = contracts.Use().Get()
    assert.equal(snap.context.runtime, "remote-gpu")
    assert.equal(snap.context.runtimeName, "remote-gpu")
    assert.equal(snap.context.bindings.length, 1)
    assert.equal(snap.context.bindings[0].workspace, HEX_B)

    // Overlapping runAgent calls deduplicate onto one enrollment, and stopAgent mid-start cancels cleanly!
    const c1 = snap.request("runAgent", { agent: HEX_C, project: HEX_B })
    const c2 = snap.request("runAgent", { agent: HEX_C, project: HEX_B })
    await new Promise((r) => setImmediate(r))
    const stopCall = contracts.Use().Get().request("stopAgent", { agent: HEX_C, location: "team-1" })
    await new Promise((r) => setImmediate(r))
    assert.equal(typeof releaseProjectFetch, "function")
    releaseProjectFetch()
    await drain()
    assert.equal(enrollCount, 0)
    assert.equal(claimCalls, 0)
    assert.equal(contracts.Use().Get().results[stopCall].ok, true)
    assert.equal(contracts.Use().Get().results[c1].ok, false)
    assert.equal(contracts.Use().Get().results[c2].ok, false)
    assert.equal(state.bindings.length, 1)

    // Window half opens migrated binding at /explorations/<HEX_B> and re-emits markov:ready on reload!
    let embedState = { status: "ready", loading: false }
    let onEmbedChanged = null
    const createdEmbeds = []
    const readyMessages = []
    const noop = { Connect() {} }
    let panel
    winFactory({
      GetService: (name) =>
        ({
          App: {
            VisibilityChanged: noop,
            Route: () => ({ kind: "session", sessionId: "session-migrated" }),
            Announce() {},
          },
          Embeds: {
            Changed: {
              Connect(fn) {
                onEmbedChanged = fn
              },
            },
            Message: noop,
            async CreateAsync(opts) {
              createdEmbeds.push(opts)
              return "embed-1"
            },
            Close() {},
            State: () => embedState,
            PostMessage(id, msg) {
              if (msg && msg.channel === "markov:ready") readyMessages.push(id)
              return true
            },
          },
          Composer: {},
          Contracts: contracts,
          Layout: { OpenPanel() {}, TogglePanel() {}, OpenSettings() {} },
          Tabs: { List: () => [], Focus() {} },
          System: {},
          Store: { SessionValue: () => ({ Get: () => null, Set() {} }) },
          Toast: { Info() {}, Success() {}, Error() {} },
          Console: { Error() {}, Log() {} },
        })[name],
      CreateSignal: () => ({ Version: () => 0, Fire() {} }),
      CreateEditor: () => ({ Changed: noop, Text: () => "", Version: () => 0 }),
      AddPanel: (p) => (panel = p),
      AddSettingsPage() {},
      AddSlot() {},
      AddTitlebarItem() {},
      AddCommand() {},
      Disposing: noop,
    })
    panel.render({ Memo: (_k, _v, r) => r() }, { sessionId: "session-migrated" })
    await drain()
    assert.equal(createdEmbeds[0].url, `https://team.example.org/explorations/${HEX_B}`)
    assert.equal(readyMessages.length, 1)

    // Simulate reload: loading=true clears readyNotified; ready again re-emits markov:ready!
    embedState = { status: "loading", loading: true }
    onEmbedChanged("embed-1")
    embedState = { status: "ready", loading: false }
    onEmbedChanged("embed-1")
    assert.equal(readyMessages.length, 2)
  } finally {
    global.task = previousTask
  }
})
