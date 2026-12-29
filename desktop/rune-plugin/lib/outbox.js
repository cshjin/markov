function safeId(id) {
  return typeof id === "string" && /^[a-f0-9]{32}$/.test(id)
}

function pathFor(id, root = "outbox") {
  if (!safeId(id) || typeof root !== "string" || !/^[A-Za-z0-9._/-]+$/.test(root) || root.includes("..")) {
    throw new Error("INVALID_ATTEMPT_ID")
  }
  return `${root}/${id}.json`
}

const CANONICAL_RESULT_ROUTE_RE = /^\/tasks\/[a-f0-9]{32}\/attempts\/[a-f0-9]{32}\/result$/

function normalizeReceipt(raw, expectedId, relPath) {
  if (!raw || typeof raw !== "object") throw new Error("OUTBOX_RECEIPT_INVALID")
  const id = typeof raw.id === "string" ? raw.id : typeof raw.attemptId === "string" ? raw.attemptId : ""
  const task = typeof raw.task === "string" ? raw.task : typeof raw.taskId === "string" ? raw.taskId : ""
  if (!safeId(id) || (expectedId && id !== expectedId) || !raw.payload || typeof raw.payload !== "object") {
    throw new Error("OUTBOX_RECEIPT_INVALID")
  }
  const canonical = safeId(task) ? `/tasks/${task}/attempts/${id}/result` : ""
  const route =
    typeof raw.route === "string" &&
    CANONICAL_RESULT_ROUTE_RE.test(raw.route) &&
    (!canonical || raw.route === canonical)
      ? raw.route
      : canonical
  if (!route) throw new Error("OUTBOX_RECEIPT_INVALID")
  return {
    id,
    attemptId: id,
    task: safeId(task) ? task : "",
    taskId: safeId(task) ? task : "",
    connection: typeof raw.connection === "string" ? raw.connection : "",
    runnerKey: typeof raw.runnerKey === "string" ? raw.runnerKey : "",
    runnerId: typeof raw.runnerId === "string" ? raw.runnerId : "",
    route,
    method: typeof raw.method === "string" ? raw.method : "POST",
    payload: raw.payload,
    createdAt: typeof raw.createdAt === "number" ? raw.createdAt : 0,
    status: typeof raw.status === "string" ? raw.status : raw.archived ? "archived" : "pending",
    error: typeof raw.error === "string" ? raw.error : null,
    archived: raw.archived === true,
    relPath: relPath || pathFor(id),
  }
}

function createOutbox(app, root = "outbox") {
  async function persist(receipt) {
    const normalized = normalizeReceipt(receipt, undefined, receipt && receipt.relPath)
    const targetPath =
      normalized.relPath && normalized.relPath.startsWith(`${root}/`)
        ? normalized.relPath
        : pathFor(normalized.id, root)
    const diskRecord = {
      id: normalized.id,
      attemptId: normalized.attemptId,
      task: normalized.task,
      taskId: normalized.taskId,
      connection: normalized.connection,
      runnerKey: normalized.runnerKey,
      runnerId: normalized.runnerId,
      route: normalized.route,
      method: normalized.method,
      payload: normalized.payload,
      createdAt: normalized.createdAt,
      status: normalized.status,
      ...(normalized.error ? { error: normalized.error } : {}),
      ...(normalized.archived ? { archived: true } : {}),
    }
    const result = await app.WriteDataFileAsync(targetPath, JSON.stringify(diskRecord))
    if (!result || result.ok !== true) throw new Error((result && result.error) || "OUTBOX_WRITE_FAILED")
    return targetPath
  }

  async function list() {
    const entries = (await app.ListDataDirAsync(root)) || []
    const files = []
    for (const entry of entries) {
      if (!entry || typeof entry.name !== "string") continue
      if (entry.isDir !== true && /^[a-f0-9]{32}\.json$/.test(entry.name)) {
        files.push({ name: entry.name, relPath: `${root}/${entry.name}`, runnerFolder: null })
      } else if (entry.isDir === true && safeId(entry.name)) {
        const sub = (await app.ListDataDirAsync(`${root}/${entry.name}`)) || []
        for (const child of sub) {
          if (child && child.isDir !== true && /^[a-f0-9]{32}\.json$/.test(child.name)) {
            files.push({ name: child.name, relPath: `${root}/${entry.name}/${child.name}`, runnerFolder: entry.name })
          }
        }
      }
    }
    return files.sort((a, b) => a.relPath.localeCompare(b.relPath))
  }

  async function read(entry) {
    const name = typeof entry === "string" ? entry : entry && entry.name
    if (typeof name !== "string" || !/^[a-f0-9]{32}\.json$/.test(name)) throw new Error("INVALID_ATTEMPT_ID")
    const attemptId = name.slice(0, -5)
    const relPath = (entry && typeof entry === "object" && entry.relPath) || pathFor(attemptId, root)
    const raw = await app.ReadDataFileAsync(relPath)
    if (typeof raw !== "string") throw new Error("OUTBOX_RECEIPT_MISSING")
    const parsed = JSON.parse(raw)
    const normalized = normalizeReceipt(parsed, attemptId, relPath)
    if (!normalized.runnerId && entry && typeof entry === "object" && entry.runnerFolder) {
      normalized.runnerId = entry.runnerFolder
    }
    return normalized
  }

  async function readAll() {
    const items = []
    for (const entry of await list()) {
      items.push(await read(entry))
    }
    return items
  }

  async function remove(attemptId, relPath) {
    const target = relPath || pathFor(attemptId, root)
    return app.DeleteDataFileAsync(target)
  }

  async function replay(deliver, filter) {
    const completed = []
    for (const entry of await list()) {
      const receipt = await read(entry)
      if (receipt.archived) continue
      if (typeof filter === "function" && !filter(receipt)) continue
      try {
        await deliver(receipt)
      } catch (error) {
        const code = (error && error.message) || "RESULT_DELIVERY_UNCERTAIN"
        await persist({ ...receipt, error: code })
        throw error
      }
      const removed = await remove(receipt.attemptId, receipt.relPath)
      if (!removed) throw new Error("OUTBOX_DELETE_FAILED")
      completed.push(receipt.attemptId)
    }
    return completed
  }

  async function archiveAfterReconciliation(attemptId, relPath) {
    return remove(attemptId, relPath)
  }

  return { persist, list, read, readAll, remove, replay, archiveAfterReconciliation }
}

module.exports = { createOutbox, normalizeReceipt, safeId, pathFor }
