function safeId(id) {
  return typeof id === "string" && /^[a-f0-9]{32}$/.test(id)
}
function pathFor(id, root = "outbox") {
  if (!safeId(id) || typeof root !== "string" || !/^[A-Za-z0-9._/-]+$/.test(root) || root.includes(".."))
    throw new Error("INVALID_ATTEMPT_ID")
  return `${root}/${id}.json`
}
function createOutbox(app, root = "outbox") {
  async function persist(receipt) {
    const path = pathFor(receipt && receipt.attemptId, root)
    const text = JSON.stringify(receipt)
    const result = await app.WriteDataFileAsync(path, text)
    if (!result || result.ok !== true) throw new Error((result && result.error) || "OUTBOX_WRITE_FAILED")
    return path
  }
  async function list() {
    const entries = await app.ListDataDirAsync(root)
    return (entries || [])
      .filter((entry) => entry && entry.isDir !== true && /^[a-f0-9]{32}\.json$/.test(entry.name))
      .sort((a, b) => a.name.localeCompare(b.name))
  }
  async function read(entry) {
    const attemptId = entry.name.slice(0, -5)
    if (!safeId(attemptId)) throw new Error("INVALID_ATTEMPT_ID")
    const raw = await app.ReadDataFileAsync(pathFor(attemptId, root))
    if (typeof raw !== "string") throw new Error("OUTBOX_RECEIPT_MISSING")
    const receipt = JSON.parse(raw)
    if (!receipt || receipt.attemptId !== attemptId || typeof receipt.route !== "string" || !receipt.payload)
      throw new Error("OUTBOX_RECEIPT_INVALID")
    return receipt
  }
  async function replay(deliver) {
    const completed = []
    for (const entry of await list()) {
      const receipt = await read(entry)
      await deliver(receipt)
      const removed = await app.DeleteDataFileAsync(pathFor(receipt.attemptId, root))
      if (!removed) throw new Error("OUTBOX_DELETE_FAILED")
      completed.push(receipt.attemptId)
    }
    return completed
  }
  async function archiveAfterReconciliation(attemptId) {
    return app.DeleteDataFileAsync(pathFor(attemptId, root))
  }
  return { persist, list, read, replay, archiveAfterReconciliation }
}
module.exports = { createOutbox, safeId, pathFor }
