import { createHash, randomUUID } from "node:crypto"
import { setTimeout } from "node:timers/promises"
import { OpenCode } from "@opencode/client"
import type { ServerEndpoint } from "@opencode/plugin/gui/main"
import { Option, Schema } from "effect"
import { Id, ProjectState, Task, type PendingResult, type Persistent, type WorkbenchState } from "./contract.ts"
import { Connections, type CredentialCipher, type StateStore } from "./connections.ts"
import { HubClient, HubError } from "./http.ts"

const Enrollment = Schema.Struct({ enrollment_token: Schema.String })

const Enrolled = Schema.Struct({ runner: Schema.Struct({ id: Id }), token: Schema.String })

const Lease = Schema.Struct({ cancellation_requested: Schema.Boolean, expires_at: Schema.Number })

// The engine release this runner was verified against; desktop/upstream.json pins the same version.
export const ENGINE_VERSION = "2.5.1"

type Engine = ReturnType<typeof OpenCode.make>

/**
 * The engine's default model. Since OpenCode 2.4.0 the engine loads plugins in the background, so right after it
 * starts the default can be missing for a moment; wait for it until `check` expires, unless `signal` stops the job.
 */
async function defaultModel(native: Engine, signal: AbortSignal, check: AbortSignal) {
  for (;;) {
    try {
      const found = (await native.model.default(undefined, { signal: check })).data

      if (found) return found
      await setTimeout(250, undefined, { signal: check })
    } catch (error) {
      if (check.aborted && !signal.aborted) return undefined
      throw error
    }
  }
}

// The engine has not called the model after these errors, so asking again sends nothing twice.
const LOADING = new Set(["ModelNotFoundError", "ServiceUnavailableError"])

/**
 * Stateless generation. Since OpenCode 2.4.0 the engine loads providers in the background, so for a moment after it
 * starts or reloads its configuration it can report a configured model as missing. Ask again for up to 15 seconds.
 */
async function generate(
  native: Engine,
  input: Parameters<Engine["experimental"]["generate"]["text"]>[0],
  signal: AbortSignal,
) {
  const until = Date.now() + 15000

  for (;;) {
    try {
      return await native.experimental.generate.text(input, { signal })
    } catch (error) {
      const tag = error instanceof Error ? (error as Error & { _tag?: string })._tag : undefined

      if (!tag || !LOADING.has(tag) || Date.now() > until) throw error
      await setTimeout(500, undefined, { signal })
    }
  }
}

const Claim = Schema.Struct({
  task: Schema.NullOr(Task),
  attempt: Schema.optional(Schema.Struct({ id: Id, epoch: Schema.Number })),
  context: Schema.optional(Schema.Struct({ manifest_sha256: Schema.String })),
  lease_seconds: Schema.optional(Schema.Number),
  native_runtime: Schema.optional(
    Schema.Struct({
      protocol: Schema.Literal("opencode-v2.2.5/stateless-generation"),
      prompt: Schema.String.check(Schema.isMaxLength(1000000)),
      prompt_sha256: Schema.String,
      max_duration_seconds: Schema.Number.check(Schema.isBetween({ minimum: 1, maximum: 1800 })),
      max_output_chars: Schema.Number.check(Schema.isBetween({ minimum: 1, maximum: 100000 })),
      citation_paths: Schema.Array(Schema.String),
      omitted_sources: Schema.Number,
      // What the server placed in the prompt; older servers do not send them.
      omitted: Schema.optional(Schema.Array(Schema.JsonObject)),
      skills_included: Schema.optional(Schema.Array(Schema.JsonObject)),
    }),
  ),
})

const ModelReply = Schema.Struct({
  summary: Schema.NonEmptyString,
  citations: Schema.optional(Schema.Array(Schema.String)),
  unknowns: Schema.optional(Schema.Array(Schema.String)),
  human_question: Schema.optional(Schema.NullOr(Schema.String)),
})

type Job = {
  -readonly [Key in keyof WorkbenchState["jobs"][number]]: WorkbenchState["jobs"][number][Key]
} & { project: string; stopping: boolean; controller: AbortController }

export type RunInput = {
  connection: string
  project: string
  agent: string
  runtime: string
  model?: { providerID: string; id: string }
}

export class NativeJobs {
  private readonly jobs = new Map<string, Job>()
  private readonly credentials = new Map<string, string>()
  private readonly store: StateStore
  private readonly cipher: CredentialCipher
  private readonly connections: Connections
  private readonly endpoint: (id: string) => ServerEndpoint | undefined
  private readonly changed: () => void
  private readonly signal: AbortSignal

  constructor(
    store: StateStore,
    cipher: CredentialCipher,
    connections: Connections,
    endpoint: (id: string) => ServerEndpoint | undefined,
    changed: () => void,
    signal: AbortSignal,
  ) {
    this.store = store
    this.cipher = cipher
    this.connections = connections
    this.endpoint = endpoint
    this.changed = changed
    this.signal = signal
  }

  list() {
    return Array.from(this.jobs.values()).map((job) => ({
      id: job.id,
      connection: job.connection,
      agent: job.agent,
      runtime: job.runtime,
      status: job.status,
      task: job.task,
      error: job.error,
    }))
  }

  async start(input: RunInput) {
    const active = Array.from(this.jobs.values()).find(
      (job) =>
        job.connection === input.connection &&
        job.agent === input.agent &&
        !["stopped", "blocked"].includes(job.status),
    )

    if (active) {
      if (active.project !== input.project) throw new HubError("NATIVE_AGENT_SCOPE_MISMATCH")

      if (active.runtime !== input.runtime) throw new HubError("WORKER_ALREADY_RUNNING_ON_ANOTHER_RUNTIME")

      return active.id
    }

    const job: Job = {
      id: randomUUID(),
      connection: input.connection,
      agent: input.agent,
      runtime: input.runtime,
      project: input.project,
      status: "starting",
      stopping: false,
      controller: new AbortController(),
    }

    this.jobs.set(job.id, job)
    this.changed()

    try {
      const signal = AbortSignal.any([this.signal, job.controller.signal])
      const target = this.endpoint(input.runtime)

      if (!target) throw new HubError("NATIVE_RUNTIME_UNAVAILABLE")

      const native = OpenCode.make({ baseUrl: target.url, headers: target.headers })
      const check = AbortSignal.any([signal, AbortSignal.timeout(15000)])
      const info = await native.server.info({ signal: check })

      if (info.version !== ENGINE_VERSION) throw new HubError("NATIVE_VERSION_UNTESTED")

      const fallback = input.model ? undefined : await defaultModel(native, signal, check)
      const model = input.model ?? (fallback ? { providerID: fallback.providerID, id: fallback.id } : undefined)

      if (!model) throw new HubError("NATIVE_MODEL_UNAVAILABLE")

      const me = await this.connections.verify(input.connection, signal)
      const hub = this.connections.client(input.connection)
      const project = await hub.request(`/projects/${input.project}`, ProjectState, { signal })
      const agent = project.agents.find((agent) => agent.id === input.agent)

      if (!agent || agent.owner_id !== me.user.id || agent.execution_mode !== "opencode")
        throw new HubError("NATIVE_AGENT_SCOPE_MISMATCH")

      const key = `${input.connection}:${input.agent}:${input.runtime}`
      const stored = this.store.value.runners.find((runner) => runner.key === key)
      const credential = this.credential(key)

      if (this.store.value.outbox.some((item) => item.runnerKey === key && !item.archived) && !credential)
        throw new HubError("RESULT_RECONCILIATION_REQUIRED")

      const profile =
        stored && credential ? { id: stored.runner, token: credential } : await this.enroll(hub, input, key, signal)

      signal.throwIfAborted()
      this.credentials.set(key, profile.token)

      const receiver = new HubClient(hub.origin, profile.token)

      for (const item of this.store.value.outbox.filter((item) => item.runnerKey === key && !item.archived))
        await this.deliver(receiver, item, signal)

      job.status = "waiting"
      this.changed()
      void this.run(job, { ...input, model }, profile.id, key, receiver, me.user.id, signal).catch((error) =>
        this.block(job, error instanceof HubError ? error.code : "NATIVE_ANALYSIS_FAILED"),
      )

      return job.id
    } catch (error) {
      this.block(job, error instanceof HubError ? error.code : "NATIVE_RUNTIME_UNAVAILABLE")
      throw new HubError(job.error ?? "NATIVE_RUNTIME_UNAVAILABLE")
    }
  }

  stop(id: string) {
    const job = this.jobs.get(id)

    if (!job) throw new HubError("WORKER_NOT_FOUND")

    job.stopping = true
    job.status = job.status === "running" ? "stopping" : job.status
    this.changed()
  }

  stopConnection(connection: string) {
    this.jobs.forEach((job) => {
      if (job.connection !== connection || ["blocked", "stopped"].includes(job.status)) return

      job.stopping = true
      job.controller.abort()
    })
  }

  async retry(connection: string) {
    await this.connections.verify(connection, this.signal)

    const hub = this.connections.client(connection)

    for (const item of this.store.value.outbox.filter((item) => item.connection === connection && !item.archived)) {
      const credential = this.credential(item.runnerKey)

      if (!credential) throw new HubError("RESULT_RECONCILIATION_REQUIRED")

      await this.deliver(new HubClient(hub.origin, credential), item, this.signal)
    }
  }

  private credential(key: string) {
    const stored = this.store.value.runners.find((runner) => runner.key === key)

    return (
      this.credentials.get(key) ??
      (stored?.encryptedCredential ? this.cipher.open(stored.encryptedCredential) : undefined)
    )
  }

  private block(job: Job, code: string) {
    job.status = this.signal.aborted ? "stopped" : "blocked"
    job.error = job.controller.signal.aborted && job.task ? "OUTCOME_UNCERTAIN" : code
    this.changed()
  }

  private async enroll(hub: HubClient, input: RunInput, key: string, signal: AbortSignal) {
    const code = await hub.request(`/agents/${input.agent}/enrollments`, Enrollment, {
      method: "POST",
      data: {},
      signal,
    })

    const result = await hub.request("/runners/enroll", Enrolled, {
      method: "POST",
      signal,
      data: {
        enrollment_token: code.enrollment_token,
        name: "MarkovStudio agent runtime",
        platform: `MarkovStudio engine (OpenCode ${ENGINE_VERSION})`,
        adapter: "opencode",
      },
    })

    const saved: Persistent["runners"][number] = {
      key,
      connection: input.connection,
      agent: input.agent,
      runtime: input.runtime,
      runner: result.runner.id,
      encryptedCredential: this.cipher.seal(result.token),
    }

    this.store.set({
      ...this.store.value,
      runners: [...this.store.value.runners.filter((runner) => runner.key !== key), saved],
    })

    return { id: result.runner.id, token: result.token }
  }

  private async deliver(hub: HubClient, item: typeof PendingResult.Type, signal: AbortSignal) {
    const route = `/tasks/${item.task}/attempts/${item.id}`

    try {
      await hub.request(route + "/result", Task, { method: "POST", data: item.payload, signal })
    } catch (error) {
      if (!(error instanceof HubError) || error.code !== "CANCELLATION_REQUESTED") {
        const code = error instanceof HubError ? error.code : "RESULT_DELIVERY_UNCERTAIN"
        this.store.set({
          ...this.store.value,
          outbox: this.store.value.outbox.map((value) => (value.id === item.id ? { ...value, error: code } : value)),
        })
        this.changed()
        throw new HubError(code)
      }

      await hub.request(route + "/cancelled", Task, { method: "POST", data: { epoch: item.payload.epoch }, signal })
    }

    this.store.set({ ...this.store.value, outbox: this.store.value.outbox.filter((value) => value.id !== item.id) })
    this.changed()
  }

  private async run(
    job: Job,
    input: RunInput,
    runner: string,
    key: string,
    hub: HubClient,
    owner: string,
    signal: AbortSignal,
  ) {
    while (!signal.aborted && !job.stopping) {
      const target = this.endpoint(input.runtime)

      if (!target) throw new HubError("NATIVE_RUNTIME_UNAVAILABLE")

      const native = OpenCode.make({ baseUrl: target.url, headers: target.headers })
      const info = await native.server.info({ signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]) })

      if (info.version !== ENGINE_VERSION) throw new HubError("NATIVE_VERSION_UNTESTED")

      const work = await hub.request(`/runners/${runner}/claim`, Claim, { method: "POST", data: {}, signal })

      if (!work.task) {
        job.status = "waiting"
        this.changed()
        await setTimeout(3000, undefined, { signal })
        continue
      }

      if (!work.attempt || !work.native_runtime || !work.context) throw new HubError("NATIVE_CONTRACT_MISMATCH")

      const runtime = work.native_runtime

      if (
        createHash("sha256").update(runtime.prompt).digest("hex") !== runtime.prompt_sha256 ||
        work.context.manifest_sha256 !== work.task.manifest_sha256
      )
        throw new HubError("INPUT_INTEGRITY_ERROR")

      const route = `/tasks/${work.task.id}/attempts/${work.attempt.id}`
      const epoch = work.attempt.epoch
      job.task = work.task.id
      job.status = "running"
      this.changed()

      const acknowledged = await hub.request(route + "/ack", Lease, { method: "POST", data: { epoch }, signal })

      if (acknowledged.cancellation_requested) {
        await hub.request(route + "/cancelled", Task, { method: "POST", data: { epoch }, signal })
        continue
      }

      const controller = new AbortController()

      const generationSignal = AbortSignal.any([
        signal,
        controller.signal,
        AbortSignal.timeout(runtime.max_duration_seconds * 1000),
      ])

      const started = Date.now()
      const monitoring = { finished: false, failed: false, cancelled: false }

      const renewal = (async () => {
        while (!generationSignal.aborted) {
          await setTimeout(Math.max(1000, Math.min(5000, ((work.lease_seconds ?? 60) * 1000) / 3)), undefined, {
            signal: generationSignal,
          })

          const lease = await hub.request(route + "/heartbeat", Lease, {
            method: "POST",
            data: { epoch },
            signal: generationSignal,
          })

          if (lease.cancellation_requested) {
            monitoring.cancelled = true
            controller.abort()

            return
          }
        }
      })().catch(() => {
        if (!monitoring.finished && !generationSignal.aborted) monitoring.failed = true

        controller.abort()
      })

      const answer = await generate(native, { prompt: runtime.prompt, model: input.model }, generationSignal).then(
        (value) => ({ text: value.text, failed: false }),
        () => ({ text: "", failed: true }),
      )

      monitoring.finished = true
      controller.abort()
      await renewal
      signal.throwIfAborted()

      if (monitoring.failed && answer.failed) throw new HubError("OUTCOME_UNCERTAIN")

      if (monitoring.cancelled) {
        await hub.request(route + "/cancelled", Task, { method: "POST", data: { epoch }, signal })
        continue
      }

      if (answer.failed || !answer.text.trim() || answer.text.length > runtime.max_output_chars) {
        await hub.request(route + "/failure", Task, {
          method: "POST",
          signal,
          data: {
            epoch,
            error: "The MarkovStudio engine generation failed, returned no text, or exceeded its time/output limit.",
          },
        })
        continue
      }

      const parsed = readResult(answer.text)
      const unknowns = (parsed.unknowns ?? []).slice(0, 34).map((value) => value.slice(0, 2000))

      const citations = Array.from(new Set(parsed.citations ?? []))
        .filter((path) => runtime.citation_paths.includes(path))
        .slice(0, 100)

      if ((parsed.citations ?? []).some((path) => !runtime.citation_paths.includes(path)))
        unknowns.push("Some model-proposed citations were outside the frozen input and were excluded.")

      if (runtime.omitted_sources)
        unknowns.push("Some shared sources were omitted or excerpted to fit the frozen context budget.")

      unknowns.push(
        "Stateless analysis on the MarkovStudio engine (OpenCode) used only the frozen shared input; no experiment was run.",
        "Provider token limits follow this engine's model configuration; token use and cost were not reported.",
      )

      if (parsed.human_question) unknowns.push("Question for the agent owner: " + parsed.human_question.slice(0, 2000))

      const receipt: typeof PendingResult.Type = {
        id: work.attempt.id,
        task: work.task.id,
        connection: input.connection,
        runnerKey: key,
        payload: {
          epoch,
          input_manifest_sha256: work.context.manifest_sha256,
          result: {
            summary: parsed.summary,
            citations,
            unknowns,
            evidence: {
              provider: "opencode-v2",
              model: input.model ? `${input.model.providerID}/${input.model.id}` : "native-default",
              opencode_version: ENGINE_VERSION,
              duration_seconds: (Date.now() - started) / 1000,
              rounds: 1,
              prompt_sha256: runtime.prompt_sha256,
              // The delivery record for the prompt above, as the server built it.
              ...(runtime.omitted ? { omitted: runtime.omitted } : {}),
              ...(runtime.skills_included ? { skills_included: runtime.skills_included } : {}),
              input_tokens: null,
              output_tokens: null,
              cost_usd: null,
              output_token_policy: "native_provider_configuration",
            },
          },
        },
      }

      // Save before any upload, including a clarification. An unconfirmed result is never regenerated.
      this.store.set({
        ...this.store.value,
        outbox: [...this.store.value.outbox.filter((item) => item.id !== receipt.id), receipt],
      })
      this.changed()

      if (monitoring.failed) throw new HubError("OUTCOME_UNCERTAIN")

      if (parsed.human_question)
        await hub
          .request(route + "/messages", Schema.JsonObject, {
            method: "POST",
            signal,
            data: {
              epoch,
              body: parsed.human_question.slice(0, 4000),
              to: { kind: "human", id: owner },
              kind: "clarification",
            },
          })
          .catch(() => undefined) // The question also remains in the immutable result's unknowns.

      await this.deliver(hub, receipt, signal)
      job.task = undefined
      job.status = "waiting"
      this.changed()
    }

    job.status = "stopped"
    this.changed()
  }
}

function readResult(text: string): typeof ModelReply.Type {
  const cleaned = text
    .trim()
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/, "")

  const parsed = Schema.decodeUnknownOption(Schema.fromJsonString(ModelReply))(cleaned)

  return Option.isSome(parsed)
    ? parsed.value
    : {
        summary: text,
        citations: [],
        unknowns: ["The native result was plain text rather than the requested structured response."],
      }
}
