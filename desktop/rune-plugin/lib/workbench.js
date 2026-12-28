function createWorkbench({ store, connections, personal, jobs, changed = () => {} }) {
  const state = { local: "stopped", workers: new Map(), embeds: new Map(), disposed: false }
  function publicState() {
    const selected = store && store.Get ? store.Get("selected", "personal") : "personal"
    return {
      selected,
      local: state.local,
      connections: connections.list(),
      workers: [...state.workers.values()].map(({ id, agent, status, error }) => ({ id, agent, status, error })),
      credentialStorage: connections.storageMode ? connections.storageMode() : "memory",
    }
  }
  async function ensurePersonal() {
    if (state.disposed) throw new Error("DESKTOP_CLOSED")
    const ready = await personal.ensure()
    state.local = "ready"
    connections.setPersonal(ready.url, ready.token, { id: ready.user_id, handle: "local-owner", name: "Local owner" })
    changed()
    return ready
  }
  async function selectLocation(id) {
    if (id === "personal") await ensurePersonal()
    else if (!connections.list().some((c) => c.id === id)) throw new Error("CONNECTION_NOT_FOUND")
    if (store && store.Set) store.Set("selected", id)
    changed()
    return publicState()
  }
  async function useInSession(payload, composer) {
    if (!payload || !payload.workspace || !payload.target || !payload.label) throw new Error("INVALID_ATTACHMENT")
    const text = `Markov ${payload.kind}: ${payload.label}\nExploration: ${payload.workspace}\nReference: ${payload.target}`
    const attached = composer.AttachNote({ text, title: payload.label, href: payload.href, origin: "markovstudio" })
    if (!attached) throw new Error("SESSION_NOT_AVAILABLE")
    return { attached: true }
  }
  async function dispose() {
    state.disposed = true
    if (jobs && jobs.stopAll) await jobs.stopAll()
    if (personal && personal.stop) await personal.stop()
    changed()
  }
  return { state, publicState, ensurePersonal, selectLocation, useInSession, dispose }
}
module.exports = { createWorkbench }
