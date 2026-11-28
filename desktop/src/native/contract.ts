import { Schema } from "effect"
import { Ipc } from "@opencode/plugin/gui"

export const Id = Schema.String.check(Schema.isPattern(/^[a-f0-9]{32}$/))

export const Text = Schema.String.check(Schema.isMaxLength(100000))

export const Title = Schema.String.check(Schema.isMinLength(1), Schema.isMaxLength(180))

export const User = Schema.Struct({ id: Id, name: Schema.String, handle: Schema.String })

export const Project = Schema.Struct({ id: Id, tenant_id: Id, name: Schema.String, owner_id: Id })

export const Workspace = Schema.Struct({
  id: Id,
  project_id: Id,
  title: Schema.String,
  goal: Schema.String,
  owner_id: Id,
  current_checkpoint_id: Schema.NullOr(Id),
  version: Schema.Number,
  created_at: Schema.Number,
})

export const Principal = Schema.Struct({
  id: Id,
  kind: Schema.String,
  name: Schema.String,
  handle: Schema.String,
  owner_id: Schema.optional(Schema.NullOr(Id)),
})

export const Agent = Schema.Struct({
  id: Id,
  name: Schema.String,
  handle: Schema.String,
  owner_id: Id,
  execution_mode: Schema.String,
  paused: Schema.Boolean,
  runners: Schema.Array(Schema.JsonObject),
})

export const Task = Schema.Struct({
  id: Id,
  title: Schema.String,
  goal: Schema.String,
  status: Schema.String,
  agent_id: Id,
  workspace_id: Id,
  checkpoint_id: Id,
  manifest_sha256: Schema.String,
  result: Schema.optional(Schema.NullOr(Schema.JsonObject)),
  approval: Schema.optional(Schema.NullOr(Schema.JsonObject)),
  manifest: Schema.optional(Schema.JsonObject),
  error: Schema.optional(Schema.NullOr(Schema.String)),
})

export const ProjectState = Schema.Struct({
  project: Project,
  members: Schema.Array(User),
  agents: Schema.Array(Agent),
  workspaces: Schema.Array(Workspace),
})

export const WorkspaceState = Schema.Struct({
  workspace: Workspace,
  principals: Schema.Array(Principal),
  checkpoints: Schema.Array(Schema.JsonObject),
  messages: Schema.Array(Schema.JsonObject),
  tasks: Schema.Array(Task),
  requests: Schema.Array(Schema.JsonObject),
  decisions: Schema.Array(Schema.JsonObject),
})

export const Connection = Schema.Struct({
  id: Schema.String,
  name: Schema.String,
  kind: Schema.Literals(["personal", "team"]),
  url: Schema.String,
  status: Schema.Literals(["ready", "offline", "auth_required"]),
  persistentAuth: Schema.Boolean,
  user: Schema.optional(User),
  /** The native OpenCode server that executes this location's agent work; "sidecar" is this computer. */
  runtime: Schema.String,
})

export const Binding = Schema.Struct({
  nativeServer: Schema.String,
  nativeSession: Schema.String,
  connection: Schema.String,
  workspace: Id,
  project: Schema.optional(Id),
})

export const SavedConnection = Schema.Struct({
  id: Schema.String,
  name: Schema.String,
  url: Schema.String,
  encryptedCredential: Schema.optional(Schema.String),
  user: Schema.optional(User),
  runtime: Schema.optional(Schema.String),
})

export const SavedRunner = Schema.Struct({
  key: Schema.String,
  connection: Schema.String,
  agent: Id,
  runtime: Schema.String,
  runner: Id,
  encryptedCredential: Schema.optional(Schema.String),
})

export const NativeResult = Schema.Struct({
  summary: Text,
  citations: Schema.Array(Schema.String),
  unknowns: Schema.Array(Schema.String),
  evidence: Schema.JsonObject,
})

export const PendingResult = Schema.Struct({
  id: Id,
  task: Id,
  connection: Schema.String,
  runnerKey: Schema.String,
  payload: Schema.Struct({ epoch: Schema.Number, input_manifest_sha256: Schema.String, result: NativeResult }),
  error: Schema.optional(Schema.String),
  archived: Schema.optional(Schema.Boolean),
})

export const PersistentState = Schema.Struct({
  connections: Schema.Array(SavedConnection),
  bindings: Schema.Array(Binding),
  runners: Schema.Array(SavedRunner),
  outbox: Schema.Array(PendingResult),
  /** The location every window works in: "personal" (Local) or a saved team server. */
  selected: Schema.optional(Schema.String),
})

/** Something the embedded workspace asked to place in the window's private composer. */
export const AttachmentRequest = Schema.Struct({
  workspace: Id,
  kind: Schema.Literals(["exploration", "checkpoint", "artifact", "task", "publication"]),
  target: Id,
  label: Schema.String.check(Schema.isMinLength(1), Schema.isMaxLength(200)),
})

export const Attachment = Schema.Struct({
  ...AttachmentRequest.fields,
  id: Schema.String,
  window: Schema.Number,
  connection: Schema.String,
})

/** What the embedded workspace may ask of the desktop, decoded where it crosses the IPC boundary. */
export const DesktopRequest = Schema.Union([
  Schema.Struct({ method: Schema.Literal("context") }),
  Schema.Struct({ method: Schema.Literal("link"), workspace: Id }),
  Schema.Struct({ method: Schema.Literal("attach"), item: AttachmentRequest }),
  Schema.Struct({ method: Schema.Literal("runAgent"), agent: Id, project: Id }),
  Schema.Struct({ method: Schema.Literal("stopAgent"), agent: Id }),
  Schema.Struct({ method: Schema.Literal("openExternal"), url: Schema.String.check(Schema.isMaxLength(2000)) }),
])

/** The native session a window shows; the embedded workspace can link or attach to it. */
export const NativeContext = Schema.Struct({
  server: Schema.String,
  session: Schema.String,
  title: Schema.String,
})

export const State = Schema.Struct({
  connections: Schema.Array(Connection),
  selected: Schema.String,
  local: Schema.Literals(["stopped", "starting", "ready", "failed"]),
  outbox: Schema.Array(PendingResult),
  jobs: Schema.Array(
    Schema.Struct({
      id: Schema.String,
      connection: Schema.String,
      agent: Schema.String,
      runtime: Schema.String,
      status: Schema.String,
      task: Schema.optional(Schema.String),
      error: Schema.optional(Schema.String),
    }),
  ),
  attachments: Schema.Array(Attachment),
  bindings: Schema.Array(Binding),
})

export const DeviceAttempt = Schema.Struct({
  id: Schema.String,
  userCode: Schema.String,
  verificationUrl: Schema.String,
  expiresAt: Schema.Number,
  interval: Schema.Number,
})

export const Catalog = Schema.Struct({
  project_id: Id,
  capabilities: Schema.Array(Schema.JsonObject),
  scope: Schema.String,
})

const scoped = { connection: Schema.String }

const inWorkspace = { ...scoped, workspace: Id }

/** Native main/window contract. Credentials and native endpoint headers never cross it. */
export const Studio = Ipc.define({
  id: "markovstudio.bridge",
  state: State,
  methods: {
    operation: { output: Schema.String },
    personal: { output: Connection },
    connect: {
      input: Schema.Struct({ name: Title, url: Schema.String, connection: Schema.optional(Schema.String) }),
      output: DeviceAttempt,
    },
    connectPoll: {
      input: Schema.Struct({ id: Schema.String }),
      output: Schema.Struct({ status: Schema.String, connection: Schema.optional(Connection) }),
    },
    disconnect: { input: Schema.Struct(scoped) },
    /** Chooses the location for every window; it also decides where agent work runs. */
    select: { input: Schema.Struct(scoped) },
    /** Chooses which native server runs a team location's agent work. */
    setRuntime: { input: Schema.Struct({ ...scoped, runtime: Schema.String }) },
    /** Signs out of and forgets a team location, keeping saved results for reconciliation. */
    forget: { input: Schema.Struct(scoped) },
    /** Reports the native session a window shows, or null on Home. */
    context: {
      input: Schema.Struct({
        session: Schema.NullOr(NativeContext),
        /** Display names of the native servers this window knows, for "runs on" wording. */
        runtimes: Schema.Array(Schema.Struct({ id: Schema.String, name: Schema.String })).check(
          Schema.isMaxLength(100),
        ),
      }),
    },
    /** Shows the location's workspace (the same web interface as the server) in the caller's window. */
    showWorkspace: {
      input: Schema.Struct({
        ...scoped,
        path: Schema.String.check(Schema.isMaxLength(2000)),
        /** The caller's own token: the view closes once every claim on it is released. */
        claim: Schema.String.check(Schema.isMinLength(8), Schema.isMaxLength(100)),
      }),
      output: Schema.String,
    },
    closeWorkspace: { input: Schema.Struct({ id: Schema.String, claim: Schema.String }) },
    /** Marks an attachment as placed in the private composer, or declined. */
    settleAttachment: { input: Schema.Struct({ id: Schema.String }) },
    projects: { input: Schema.Struct(scoped), output: Schema.Array(Project) },
    project: { input: Schema.Struct({ ...scoped, project: Id }), output: ProjectState },
    workspace: { input: Schema.Struct(inWorkspace), output: WorkspaceState },
    createWorkspace: {
      input: Schema.Struct({ ...scoped, project: Id, title: Title, goal: Text }),
      output: Workspace,
    },
    bind: { input: Binding },
    binding: {
      input: Schema.Struct({ nativeServer: Schema.String, nativeSession: Schema.String }),
      output: Schema.NullOr(Binding),
    },
    message: {
      input: Schema.Struct({
        ...inWorkspace,
        body: Text,
        checkpoint: Schema.NullOr(Id),
        operation: Schema.String,
      }),
      output: Schema.JsonObject,
    },
    request: {
      input: Schema.Struct({
        ...inWorkspace,
        checkpoint: Id,
        target: Id,
        title: Title,
        body: Text,
        operation: Schema.String,
      }),
      output: Schema.Struct({ task: Schema.NullOr(Task), request: Schema.JsonObject }),
    },
    preview: {
      input: Schema.Struct({
        ...inWorkspace,
        title: Title,
        summary: Text,
        excerpt: Text,
        checkpoint: Schema.NullOr(Id),
      }),
      output: Schema.Struct({
        draft: Schema.JsonObject,
        manifest: Schema.JsonObject,
        warnings: Schema.Array(Schema.String),
      }),
    },
    publish: {
      input: Schema.Struct({
        ...scoped,
        draft: Id,
        hash: Schema.String,
        acknowledge: Schema.Boolean,
      }),
      output: Schema.JsonObject,
    },
    decision: {
      input: Schema.Struct({ ...inWorkspace, checkpoint: Id, title: Title, rationale: Text }),
      output: Schema.JsonObject,
    },
    approve: {
      input: Schema.Struct({
        ...scoped,
        approval: Id,
        hash: Schema.String,
        approved: Schema.Boolean,
      }),
      output: Task,
    },
    inbox: { input: Schema.Struct(scoped), output: Schema.Array(Schema.JsonObject) },
    createAgent: {
      input: Schema.Struct({ ...scoped, project: Id, name: Title, handle: Schema.String }),
      output: Agent,
    },
    task: { input: Schema.Struct({ ...scoped, task: Id }), output: Task },
    cancelTask: { input: Schema.Struct({ ...scoped, task: Id }), output: Task },
    catalog: { input: Schema.Struct({ ...scoped, project: Id }), output: Catalog },
    addCapability: {
      input: Schema.Struct({
        ...scoped,
        project: Id,
        key: Schema.String,
        title: Title,
        category: Schema.Literals(["notebook", "application", "knowledge"]),
        provider: Title,
        description: Text,
        url: Schema.String,
      }),
      output: Schema.JsonObject,
    },
    research: { input: Schema.Struct(inWorkspace), output: Schema.Array(Schema.JsonObject) },
    runAgent: {
      input: Schema.Struct({
        ...scoped,
        project: Id,
        agent: Id,
        runtime: Schema.String,
        model: Schema.optional(Schema.Struct({ providerID: Schema.String, id: Schema.String })),
      }),
      output: Schema.String,
    },
    stopAgent: { input: Schema.Struct({ id: Schema.String }) },
    retryResults: { input: Schema.Struct(scoped) },
    archiveResult: { input: Schema.Struct({ ...scoped, id: Id }) },
    openResearch: { input: Schema.Struct(inWorkspace), output: Schema.String },
    closeResearch: { input: Schema.Struct({ id: Schema.String }) },
  },
})

export type ConnectionInfo = typeof Connection.Type

export type BindingInfo = typeof Binding.Type

export type Persistent = typeof PersistentState.Type

export type WorkbenchState = typeof State.Type

export type ProjectInfo = typeof Project.Type

export type WorkspaceInfo = typeof Workspace.Type

export type ProjectData = typeof ProjectState.Type

export type WorkspaceData = typeof WorkspaceState.Type

export type AgentInfo = typeof Agent.Type

export type TaskInfo = typeof Task.Type

export type AttachmentInfo = typeof Attachment.Type

export type NativeContextInfo = typeof NativeContext.Type
