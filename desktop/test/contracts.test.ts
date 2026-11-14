import assert from "node:assert/strict"
import { mkdtemp, rm } from "node:fs/promises"
import { existsSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { test } from "node:test"
import { Schema } from "effect"
import { PersistentState, Studio, type Persistent } from "../src/native/contract.ts"
import { createWorkbench } from "../src/native/workbench.ts"
import { PersonalService } from "../src/native/personal.ts"
import { HubClient } from "../src/native/http.ts"

const python =
  process.env.MARKOV_TEST_PYTHON ??
  resolve(process.platform === "win32" ? "../.venv/Scripts/python.exe" : "../.venv/bin/python")
const temporary = existsSync("/tmp/opencode") ? "/tmp/opencode" : tmpdir()
const command = [python, "-m", "markov.cli"]

test(
  "native IPC keeps personal work independent, connects a distinct hub and never exposes credentials",
  { timeout: 45000 },
  async () => {
    const root = await mkdtemp(join(temporary, "markov-native-"))
    const controller = new AbortController()
    let persisted: Persistent = { connections: [], bindings: [], runners: [], outbox: [] }
    const store = {
      get value() {
        return persisted
      },
      set(value: Persistent) {
        persisted = Schema.decodeUnknownSync(PersistentState)(value)
      },
    }
    const workbench = createWorkbench({
      store,
      cipher: { seal: () => undefined, open: () => undefined },
      command,
      directory: join(root, "personal"),
      endpoint: () => undefined,
      changed() {},
      signal: controller.signal,
      showWorkspace: async () => {
        throw new Error("Desktop web views require the native host")
      },
    })
    const remote = new PersonalService(command, join(root, "remote"), () => {})
    const caller = { window: 1, signal: controller.signal }
    const methods: Readonly<
      Record<
        string,
        {
          input?: Schema.ConstraintCodec<unknown, unknown>
          output?: Schema.ConstraintCodec<unknown, unknown>
        }
      >
    > = Studio.spec.methods
    // Drive the same decoded message boundary that OpenCode's native IPC host uses.
    async function invoke(name: keyof typeof Studio.spec.methods, encoded?: unknown): Promise<unknown> {
      const definition = methods[name]
      const input = definition.input ? Schema.decodeUnknownSync(definition.input)(encoded) : undefined
      const output: unknown = await Reflect.apply(workbench.handlers[name], undefined, [input, caller])
      return definition.output ? Schema.decodeUnknownSync(definition.output)(output) : output
    }
    try {
      const [personal, other] = await Promise.all([workbench.handlers.personal(undefined, caller), remote.ensure()])
      const localProjects = await workbench.handlers.projects({ connection: personal.id }, caller)
      const localProject = localProjects[0]
      assert.ok(localProject)
      const localSpace = await workbench.handlers.createWorkspace(
        {
          connection: personal.id,
          project: localProject.id,
          title: "Independent local work",
          goal: "Remote outages do not block this.",
        },
        caller,
      )
      const registration = await workbench.handlers.connect({ name: "Research team", url: other.url }, caller)
      const owner = new HubClient(other.url, other.token)
      await owner.request("/auth/device/approve", Schema.JsonObject, {
        method: "POST",
        data: { user_code: registration.userCode },
      })
      const authorized = await workbench.handlers.connectPoll({ id: registration.id }, caller)
      assert.equal(authorized.status, "connected")
      assert.ok(authorized.connection)
      const team = authorized.connection
      assert.notEqual(team.user?.id, personal.user?.id)
      assert.equal(team.persistentAuth, false)
      assert.ok(!JSON.stringify(persisted).includes(other.token))
      assert.ok(!JSON.stringify(workbench.handlers.state(1)).includes("encryptedCredential"))
      assert.ok(!JSON.stringify(workbench.handlers.state(1)).includes(other.token))
      const spaces = await workbench.handlers.project({ connection: team.id, project: other.project_id }, caller)
      assert.equal(spaces.workspaces[0].id, other.workspace_id)
      await assert.rejects(async () =>
        workbench.handlers.workspace({ connection: team.id, workspace: localSpace.id }, caller),
      )
      await invoke("bind", {
        nativeServer: "sidecar",
        nativeSession: "session-a",
        connection: team.id,
        workspace: other.workspace_id,
      })
      assert.deepEqual(await invoke("binding", { nativeServer: "sidecar", nativeSession: "session-a" }), {
        nativeServer: "sidecar",
        nativeSession: "session-a",
        connection: team.id,
        workspace: other.workspace_id,
        project: other.project_id,
      })
      assert.equal(await invoke("binding", { nativeServer: "remote-native", nativeSession: "session-a" }), null)
      await assert.rejects(() =>
        invoke("message", {
          connection: team.id,
          workspace: "../../other",
          body: "invalid",
          checkpoint: null,
          operation: "native-invalid-operation",
        }),
      )
      await workbench.handlers.disconnect({ connection: team.id }, caller)
      assert.throws(() => workbench.connections.client(team.id), /SIGN_IN_REQUIRED/)
      const signIn = await workbench.handlers.connect({ connection: team.id, name: team.name, url: team.url }, caller)
      await owner.request("/auth/device/approve", Schema.JsonObject, {
        method: "POST",
        data: { user_code: signIn.userCode },
      })
      const resumed = await workbench.handlers.connectPoll({ id: signIn.id }, caller)
      assert.equal(resumed.connection?.id, team.id)
      assert.equal(resumed.connection?.user?.id, other.user_id)
      assert.equal(persisted.connections.length, 1)
      await remote.close()
      await assert.rejects(async () => workbench.handlers.projects({ connection: team.id }, caller))
      const stillLocal = await workbench.handlers.workspace(
        { connection: personal.id, workspace: localSpace.id },
        caller,
      )
      assert.equal(stillLocal.workspace.title, "Independent local work")
      // One location for every window: it persists and decides where agent work runs.
      await workbench.handlers.select({ connection: team.id }, caller)
      assert.equal(workbench.handlers.state(1).selected, team.id)
      assert.equal(workbench.handlers.state(2).selected, team.id)
      assert.equal(persisted.selected, team.id)
      assert.equal(workbench.handlers.state(1).connections.find((c) => c.id === team.id)?.runtime, "sidecar")
      await invoke("setRuntime", { connection: team.id, runtime: "remote-native" })
      assert.equal(persisted.connections[0].runtime, "remote-native")
      assert.equal(workbench.handlers.state(1).connections.find((c) => c.id === team.id)?.runtime, "remote-native")
      await assert.rejects(() => invoke("setRuntime", { connection: personal.id, runtime: "remote-native" }))
      await assert.rejects(() => invoke("select", { connection: "not-a-location" }))
      await workbench.handlers.select({ connection: personal.id }, caller)
      assert.equal(workbench.handlers.state(2).selected, personal.id)
      // The embedded workspace links and attaches only to the session its own window shows.
      await assert.rejects(async () => workbench.desktop.link(3, personal.id, localSpace.id), /NATIVE_SESSION_REQUIRED/)
      await invoke("context", {
        session: { server: "sidecar", session: "session-b", title: "Draft" },
        runtimes: [{ id: "remote-native", name: "Cluster engine" }],
      })
      await workbench.desktop.link(1, personal.id, localSpace.id)
      assert.equal(workbench.desktop.context(1, personal.id).session?.workspace, localSpace.id)
      assert.equal(workbench.desktop.context(2, personal.id).session, null)
      workbench.desktop.attach(1, personal.id, {
        workspace: localSpace.id,
        kind: "exploration",
        target: localSpace.id,
        label: "Independent local work",
      })
      const [attachment] = workbench.handlers.state(1).attachments
      assert.equal(attachment.connection, personal.id)
      assert.deepEqual(workbench.handlers.state(2).attachments, [])
      await invoke("settleAttachment", { id: attachment.id })
      assert.deepEqual(workbench.handlers.state(1).attachments, [])
      await workbench.handlers.disconnect({ connection: team.id }, caller)
      assert.equal(workbench.handlers.state(1).connections.find((c) => c.id === team.id)?.status, "auth_required")
      assert.equal(persisted.bindings.length, 2)
      assert.throws(() => workbench.connections.client(team.id), /SIGN_IN_REQUIRED/)
      await invoke("select", { connection: team.id })
      await invoke("forget", { connection: team.id })
      assert.equal(persisted.connections.length, 0)
      assert.equal(persisted.selected, "personal")
      assert.equal(workbench.handlers.state(1).selected, personal.id)
    } finally {
      controller.abort()
      await Promise.all([workbench.close(), remote.close()])
      await rm(root, { recursive: true, force: true })
    }
  },
)

test("native publication preview preserves only selected content and request intent", { timeout: 30000 }, async () => {
  const root = await mkdtemp(join(temporary, "markov-publication-"))
  const controller = new AbortController()
  let persisted: Persistent = { connections: [], bindings: [], runners: [], outbox: [] }
  const workbench = createWorkbench({
    store: {
      get value() {
        return persisted
      },
      set(value) {
        persisted = value
      },
    },
    cipher: { seal: () => undefined, open: () => undefined },
    command,
    directory: root,
    endpoint: () => undefined,
    changed() {},
    signal: controller.signal,
    showWorkspace: async () => "unavailable",
  })
  const caller = { window: 1, signal: controller.signal }
  try {
    const connection = await workbench.handlers.personal(undefined, caller)
    const project = (await workbench.handlers.projects({ connection: connection.id }, caller))[0]
    const workspace = (await workbench.handlers.project({ connection: connection.id, project: project.id }, caller))
      .workspaces[0]
    const agent = await workbench.handlers.createAgent(
      {
        connection: connection.id,
        project: project.id,
        name: "Native reviewer",
        handle: "native-reviewer",
      },
      caller,
    )
    assert.equal(agent.execution_mode, "opencode")
    const scope = { connection: connection.id, workspace: workspace.id }
    const preview = await workbench.handlers.preview(
      {
        ...scope,
        checkpoint: null,
        title: "Selected evidence",
        summary: "Only selected findings are shared.",
        excerpt: "A selected excerpt, not a private conversation.",
      },
      caller,
    )
    assert.equal((await workbench.handlers.workspace(scope, caller)).checkpoints.length, 0)
    assert.equal(typeof preview.draft.id, "string")
    assert.equal(typeof preview.draft.manifest_sha256, "string")
    const published = await workbench.handlers.publish(
      {
        connection: connection.id,
        draft: String(preview.draft.id),
        hash: String(preview.draft.manifest_sha256),
        acknowledge: false,
      },
      caller,
    )
    const checkpoint = String(published.id)
    await workbench.handlers.message(
      {
        ...scope,
        body: "@native-reviewer a finding is available",
        checkpoint,
        operation: "native-mention-0001",
      },
      caller,
    )
    assert.equal((await workbench.handlers.workspace(scope, caller)).tasks.length, 0)
    const request = {
      ...scope,
      checkpoint,
      target: agent.id,
      title: "Review the shared evidence",
      body: "Explain remaining uncertainty.",
      operation: "native-request-0001",
    }
    const first = await workbench.handlers.request(request, caller)
    const retry = await workbench.handlers.request(request, caller)
    assert.equal(first.task?.id, retry.task?.id)
    assert.ok(first.task)
    const detail = await workbench.handlers.task({ connection: connection.id, task: first.task.id }, caller)
    assert.equal(detail.status, "queued")
    assert.equal(detail.manifest?.checkpoint !== undefined, true)
    const state = await workbench.handlers.workspace(scope, caller)
    assert.equal(state.messages.length, 2)
    assert.equal(state.tasks.length, 1)
    assert.equal(state.checkpoints.length, 1)
  } finally {
    controller.abort()
    await workbench.close()
    await rm(root, { recursive: true, force: true })
  }
})
