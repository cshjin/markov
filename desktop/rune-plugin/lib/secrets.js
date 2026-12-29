const { sha256, utf8Bytes } = require("./sha256.js")

const MAX_KEY_BYTES = 128
const MAX_VALUE_BYTES = 2560

function utf8Size(value) {
  return utf8Bytes(String(value)).length
}

function validKey(key) {
  return (
    typeof key === "string" &&
    !key.startsWith("-") &&
    !key.includes("..") &&
    /^[A-Za-z0-9._-]{1,128}$/.test(key) &&
    utf8Size(key) <= MAX_KEY_BYTES
  )
}

function createSecrets(service) {
  const memory = new Map()
  let degraded = false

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
          degraded = false
          return { stored: true, storage: "system" }
        }
      } catch {
        /* use explicit session-memory fallback */
      }
      degraded = true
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

  return {
    get,
    set,
    remove,
    storage: () => (service && service.Available() && !degraded ? "system" : "memory"),
  }
}

function profileKey(profileDir, kind, id) {
  const digest = sha256(`${String(profileDir || "default")}\0${String(kind)}\0${String(id)}`).slice(0, 48)
  const key = `ms-v1-${digest}`
  if (!validKey(key)) throw new Error("INVALID_SECRET_KEY")
  return key
}

module.exports = { createSecrets, profileKey, validKey, utf8Size, MAX_KEY_BYTES, MAX_VALUE_BYTES }
