const { sha256 } = require("./sha256.js")

const ENGINE_VERSION = "2.6.7"
const LOADING_ERRORS = new Set(["ModelNotFoundError", "ServiceUnavailableError"])

function readResult(text) {
  const cleaned = String(text || "")
    .trim()
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/, "")
  try {
    const parsed = JSON.parse(cleaned)
    if (parsed && typeof parsed === "object" && typeof parsed.summary === "string" && parsed.summary.trim()) {
      return {
        summary: parsed.summary,
        citations: Array.isArray(parsed.citations) ? parsed.citations.filter((x) => typeof x === "string") : [],
        unknowns: Array.isArray(parsed.unknowns) ? parsed.unknowns.filter((x) => typeof x === "string") : [],
        human_question:
          typeof parsed.human_question === "string" && parsed.human_question.trim() ? parsed.human_question : null,
      }
    }
  } catch {
    /* fall back to plain text below */
  }
  return {
    summary: String(text || ""),
    citations: [],
    unknowns: ["The native result was plain text rather than the requested structured response."],
    human_question: null,
  }
}

function createJobs({
  server,
  outbox,
  connection = "",
  runnerKey = "",
  runnerId = "",
  owner = "",
  runtimeVersion = ENGINE_VERSION,
  now = () => Date.now(),
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  onOutboxChange = () => {},
  onStatusChange = (_patch) => {},
}) {
  let accepting = false
  let replayed = false
  let resolvedModel = null
  const workers = new Map()

  async function deliverReceipt(receipt) {
    const baseRoute = receipt.route.replace(/\/result$/, "")
    try {
      await server.request(receipt.route, { method: receipt.method || "POST", data: receipt.payload })
    } catch (error) {
      const code = (error && error.message) || "RESULT_DELIVERY_UNCERTAIN"
      if (code === "CANCELLATION_REQUESTED") {
        await server.request(`${baseRoute}/cancelled`, {
          method: "POST",
          data: { epoch: receipt.payload && receipt.payload.epoch },
        })
        return
      }
      throw error
    }
  }

  async function replayOutbox() {
    const filter = runnerKey ? (receipt) => !receipt.runnerKey || receipt.runnerKey === runnerKey : undefined
    try {
      await outbox.replay(async (receipt) => deliverReceipt(receipt), filter)
    } finally {
      try {
        await onOutboxChange()
      } catch {}
    }
    replayed = true
    accepting = true
  }

  async function verifyEngine() {
    const info = await server.engineInfo()
    if (!info || info.version !== runtimeVersion) throw new Error("NATIVE_VERSION_UNTESTED")
  }

  async function resolveDefaultModel() {
    if (typeof server.defaultModel !== "function") return null
    const deadline = now() + 15000
    while (true) {
      const found = await server.defaultModel()
      if (found && typeof found.providerID === "string" && typeof found.id === "string") {
        resolvedModel = { providerID: found.providerID, id: found.id }
        return resolvedModel
      }
      if (now() >= deadline) throw new Error("NATIVE_MODEL_UNAVAILABLE")
      await sleep(250)
    }
  }

  async function generateWithRetry(input) {
    const deadline = now() + 15000
    while (true) {
      try {
        return await server.generate(input)
      } catch (error) {
        const tag = (error && (error._tag || error.code || error.message)) || ""
        if (!LOADING_ERRORS.has(tag) || now() >= deadline || (input.isAborted && input.isAborted())) {
          throw error
        }
        await sleep(500)
      }
    }
  }

  async function executeClaim(claim) {
    if (!replayed || !accepting) throw new Error("OUTBOX_REPLAY_REQUIRED")
    if (!claim || !claim.task || !claim.attempt || !claim.native_runtime || !claim.context) {
      throw new Error("NATIVE_CONTRACT_MISMATCH")
    }
    const runtime = claim.native_runtime
    if (runtime.protocol !== "opencode-v2.2.5/stateless-generation") throw new Error("NATIVE_CONTRACT_MISMATCH")
    if (
      sha256(runtime.prompt) !== runtime.prompt_sha256 ||
      claim.context.manifest_sha256 !== claim.task.manifest_sha256
    ) {
      throw new Error("INPUT_INTEGRITY_ERROR")
    }
    const route = `/tasks/${claim.task.id}/attempts/${claim.attempt.id}`
    const epoch = claim.attempt.epoch
    const ack = await server.request(`${route}/ack`, { method: "POST", data: { epoch } })
    if (ack.cancellation_requested) {
      await server.request(`${route}/cancelled`, { method: "POST", data: { epoch } })
      return { status: "cancelled" }
    }

    const monitor = { cancelled: false, failed: false, finished: false }
    const startedAt = now()
    let generationAbort = false
    const heartbeat = async () => {
      try {
        const lease = await server.request(`${route}/heartbeat`, { method: "POST", data: { epoch } })
        if (lease.cancellation_requested) {
          monitor.cancelled = true
          generationAbort = true
        }
      } catch {
        if (!monitor.finished) {
          monitor.failed = true
          generationAbort = true
        }
      }
    }
    const renew = server.startHeartbeat ? server.startHeartbeat(heartbeat, claim.lease_seconds || 60) : null
    const activeModel = claim.model || resolvedModel
    let answer = ""
    let generationFailed = false
    try {
      const response = await generateWithRetry({
        prompt: runtime.prompt,
        model: activeModel,
        timeout: runtime.max_duration_seconds,
        isAborted: () => generationAbort,
      })
      answer = (response && response.text) || ""
    } catch {
      generationFailed = true
    }
    monitor.finished = true
    if (renew && typeof renew.stop === "function") await renew.stop()

    if (monitor.cancelled) {
      await server.request(`${route}/cancelled`, { method: "POST", data: { epoch } })
      return { status: "cancelled" }
    }
    if (monitor.failed && generationFailed) return { status: "OUTCOME_UNCERTAIN" }
    if (generationFailed || !answer.trim() || answer.length > runtime.max_output_chars) {
      if (monitor.failed) return { status: "OUTCOME_UNCERTAIN" }
      await server.request(`${route}/failure`, {
        method: "POST",
        data: {
          epoch,
          error: "The MarkovStudio engine generation failed, returned no text, or exceeded its time/output limit.",
        },
      })
      return { status: "failed" }
    }

    const parsed = readResult(answer)
    const allowedCitations = Array.isArray(runtime.citation_paths) ? runtime.citation_paths : []
    const unknowns = parsed.unknowns.slice(0, 34).map((value) => value.slice(0, 2000))
    const citations = Array.from(new Set(parsed.citations))
      .filter((path) => allowedCitations.includes(path))
      .slice(0, 100)

    if (parsed.citations.some((path) => !allowedCitations.includes(path))) {
      unknowns.push("Some model-proposed citations were outside the frozen input and were excluded.")
    }
    if (runtime.omitted_sources) {
      unknowns.push("Some shared sources were omitted or excerpted to fit the frozen context budget.")
    }
    unknowns.push(
      "Stateless analysis on the MarkovStudio engine (OpenCode) used only the frozen shared input; no experiment was run.",
      "Provider token limits follow this engine's model configuration; token use and cost were not reported.",
    )
    if (parsed.human_question) {
      unknowns.push(`Question for the agent owner: ${parsed.human_question.slice(0, 2000)}`)
    }

    const receipt = {
      id: claim.attempt.id,
      attemptId: claim.attempt.id,
      task: claim.task.id,
      taskId: claim.task.id,
      connection,
      runnerKey,
      runnerId,
      epoch,
      route: `${route}/result`,
      payload: {
        epoch,
        input_manifest_sha256: claim.context.manifest_sha256,
        result: {
          summary: parsed.summary,
          citations,
          unknowns,
          evidence: {
            provider: "opencode-v2",
            model: activeModel ? `${activeModel.providerID}/${activeModel.id}` : "native-default",
            opencode_version: runtimeVersion,
            duration_seconds: Math.max(0, (now() - startedAt) / 1000),
            rounds: 1,
            prompt_sha256: runtime.prompt_sha256,
            ...(runtime.omitted ? { omitted: runtime.omitted } : {}),
            ...(runtime.skills_included ? { skills_included: runtime.skills_included } : {}),
            input_tokens: null,
            output_tokens: null,
            cost_usd: null,
            output_token_policy: "native_provider_configuration",
          },
        },
      },
      createdAt: now(),
      status: monitor.failed ? "OUTCOME_UNCERTAIN" : "pending",
    }
    // Persist first, and refuse upload (including clarification) unless atomic persistence succeeded.
    const savedPath = await outbox.persist(receipt)
    receipt.relPath = savedPath
    try {
      await onOutboxChange()
    } catch {}

    if (monitor.failed) return { status: "OUTCOME_UNCERTAIN", receipt }

    if (parsed.human_question && owner) {
      await server
        .request(`${route}/messages`, {
          method: "POST",
          data: {
            epoch,
            body: parsed.human_question.slice(0, 4000),
            to: { kind: "human", id: owner },
            kind: "clarification",
          },
        })
        .catch(() => undefined)
    }

    try {
      await deliverReceipt(receipt)
    } catch (error) {
      const code = (error && error.message) || "RESULT_DELIVERY_UNCERTAIN"
      await outbox.persist({ ...receipt, error: code })
      try {
        await onOutboxChange()
      } catch {}
      throw error
    }
    await outbox.archiveAfterReconciliation(receipt.attemptId, receipt.relPath)
    try {
      await onOutboxChange()
    } catch {}
    return { status: "succeeded" }
  }

  async function start(id, poll) {
    if (!replayed) await replayOutbox()
    await verifyEngine()
    await resolveDefaultModel()
    accepting = true
    const worker = { stopped: false, promise: null }
    worker.promise = (async () => {
      try {
        onStatusChange({ status: "waiting", task: null, error: null })
        while (accepting && !worker.stopped) {
          const claim = await poll()
          if (claim && claim.task) {
            onStatusChange({ status: "running", task: claim.task.id, error: null })
            const outcome = await executeClaim(claim)
            if (outcome && outcome.status === "OUTCOME_UNCERTAIN") {
              onStatusChange({ status: "blocked", task: claim.task.id, error: "OUTCOME_UNCERTAIN" })
              return
            }
            onStatusChange({ status: "waiting", task: null, error: null })
          } else {
            await sleep(3000)
          }
        }
        onStatusChange({ status: "stopped", task: null, error: null })
      } catch (error) {
        const code = (error && error.message) || "NATIVE_ANALYSIS_FAILED"
        onStatusChange({ status: worker.stopped || !accepting ? "stopped" : "blocked", error: code })
      }
    })()
    workers.set(id, worker)
    return {
      stop: async () => {
        worker.stopped = true
        await worker.promise
        workers.delete(id)
      },
    }
  }

  return {
    replayOutbox,
    verifyEngine,
    resolveDefaultModel,
    deliverReceipt,
    executeClaim,
    start,
    stopAll: async () => {
      accepting = false
      await Promise.all(
        [...workers.values()].map((w) => {
          w.stopped = true
          return w.promise
        }),
      )
    },
  }
}

module.exports = { createJobs, readResult, ENGINE_VERSION }
