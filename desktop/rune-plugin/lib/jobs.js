const { sha256 } = require("./sha256.js")
const ENGINE_VERSION = "2.6.7"

function createJobs({
  server,
  outbox,
  runtimeVersion = ENGINE_VERSION,
  now = () => Date.now(),
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
}) {
  let accepting = false
  let replayed = false
  const workers = new Map()
  async function replayOutbox() {
    await outbox.replay(async (receipt) =>
      server.request(receipt.route, { method: receipt.method || "POST", data: receipt.payload }),
    )
    replayed = true
    accepting = true
  }
  async function verifyEngine() {
    const info = await server.engineInfo()
    if (!info || info.version !== runtimeVersion) throw new Error("NATIVE_VERSION_UNTESTED")
  }
  async function executeClaim(claim) {
    if (!replayed || !accepting) throw new Error("OUTBOX_REPLAY_REQUIRED")
    if (!claim || !claim.task || !claim.attempt || !claim.native_runtime || !claim.context)
      throw new Error("NATIVE_CONTRACT_MISMATCH")
    const runtime = claim.native_runtime
    if (runtime.protocol !== "opencode-v2.2.5/stateless-generation") throw new Error("NATIVE_CONTRACT_MISMATCH")
    if (
      sha256(runtime.prompt) !== runtime.prompt_sha256 ||
      claim.context.manifest_sha256 !== claim.task.manifest_sha256
    )
      throw new Error("INPUT_INTEGRITY_ERROR")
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
    let answer = ""
    let generationFailed = false
    try {
      const response = await server.generate({
        prompt: runtime.prompt,
        model: claim.model,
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
        data: { epoch, error: "Native generation failed, returned no text, or exceeded the output limit." },
      })
      return { status: "failed" }
    }
    const receipt = {
      attemptId: claim.attempt.id,
      taskId: claim.task.id,
      epoch,
      route: `${route}/result`,
      payload: {
        epoch,
        input_manifest_sha256: claim.context.manifest_sha256,
        result: {
          summary: answer,
          citations: [],
          unknowns: [
            "Stateless analysis used only frozen shared inputs; no experiment was run. Provider usage and cost were not reported.",
          ],
          evidence: {
            provider: "opencode-v2",
            model: claim.model ? `${claim.model.providerID}/${claim.model.id}` : "native-default",
            opencode_version: runtimeVersion,
            duration_seconds: Math.max(0, (now() - startedAt) / 1000),
            rounds: 1,
            prompt_sha256: runtime.prompt_sha256,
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
    // Persist first, and refuse upload unless the host confirms atomic disk persistence.
    await outbox.persist(receipt)
    if (monitor.failed) return { status: "OUTCOME_UNCERTAIN", receipt }
    await server.request(receipt.route, { method: "POST", data: receipt.payload })
    await outbox.archiveAfterReconciliation(receipt.attemptId)
    return { status: "succeeded" }
  }
  async function start(id, poll) {
    if (!replayed) await replayOutbox()
    await verifyEngine()
    accepting = true
    const worker = { stopped: false, promise: null }
    worker.promise = (async () => {
      while (accepting && !worker.stopped) {
        const claim = await poll()
        if (claim && claim.task) await executeClaim(claim)
        else await sleep(3000)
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
module.exports = { createJobs, ENGINE_VERSION }
