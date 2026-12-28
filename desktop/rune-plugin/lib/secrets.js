const MAX_KEY_BYTES = 128
const MAX_VALUE_BYTES = 2560
function utf8Size(value) {
  if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(value).length
  return unescape(encodeURIComponent(value)).length
}
function validKey(key) {
  return typeof key === "string" && /^[A-Za-z0-9._-]{1,128}$/.test(key) && utf8Size(key) <= MAX_KEY_BYTES
}
function createSecrets(service) {
  const memory = new Map()
  async function get(key) {
    if (!validKey(key)) throw new Error("INVALID_SECRET_KEY")
    if (!service || !service.Available()) return memory.get(key) || null
    try {
      return (await service.GetAsync(key)) || memory.get(key) || null
    } catch {
      return memory.get(key) || null
    }
  }
  async function set(key, value) {
    if (!validKey(key)) throw new Error("INVALID_SECRET_KEY")
    if (typeof value !== "string" || utf8Size(value) > MAX_VALUE_BYTES) throw new Error("SECRET_LIMIT_EXCEEDED")
    if (service && service.Available()) {
      try {
        if (await service.SetAsync(key, value)) {
          memory.delete(key)
          return { stored: true, storage: "system" }
        }
      } catch {
        /* use explicit session-memory fallback */
      }
    }
    memory.set(key, value)
    return { stored: true, storage: "memory" }
  }
  async function remove(key) {
    if (!validKey(key)) throw new Error("INVALID_SECRET_KEY")
    memory.delete(key)
    if (service && service.Available()) {
      try {
        return await service.DeleteAsync(key)
      } catch {
        return false
      }
    }
    return true
  }
  return { get, set, remove, storage: () => (service && service.Available() ? "system" : "memory") }
}
function profileKey(profile, kind, id) {
  const clean = [profile, kind, id].map((x) => String(x).replace(/[^A-Za-z0-9._-]/g, "_")).join("-")
  const key = `ms-v1-${clean}`
  if (!validKey(key)) throw new Error("SECRET_KEY_TOO_LONG")
  return key
}
module.exports = { createSecrets, profileKey, validKey, utf8Size, MAX_KEY_BYTES, MAX_VALUE_BYTES }
