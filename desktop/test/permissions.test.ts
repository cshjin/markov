import assert from "node:assert/strict"
import { test } from "node:test"
import { allowEmbeddedPermission } from "../src/native/permissions.ts"

test("embedded workspace permission handler allows only same-origin clipboard-sanitized-write", () => {
  const origin = "http://127.0.0.1:8000"

  // Exact match: clipboard-sanitized-write from the bound hub origin.
  assert.equal(
    allowEmbeddedPermission("clipboard-sanitized-write", `${origin}/explorations/ws1`, `${origin}/`, origin),
    true,
  )
  // Falls back to contents.getURL() when requestingUrl is empty/omitted.
  assert.equal(allowEmbeddedPermission("clipboard-sanitized-write", "", `${origin}/explorations/ws1`, origin), true)
  assert.equal(
    allowEmbeddedPermission("clipboard-sanitized-write", undefined, `${origin}/explorations/ws1`, origin),
    true,
  )

  // Denies cross-origin requestingUrl even when pageUrl is same-origin.
  assert.equal(
    allowEmbeddedPermission("clipboard-sanitized-write", "https://evil.example/frame", `${origin}/`, origin),
    false,
  )
  // Denies different port / scheme / malformed URL.
  assert.equal(
    allowEmbeddedPermission("clipboard-sanitized-write", "http://127.0.0.1:9999/", `${origin}/`, origin),
    false,
  )
  assert.equal(
    allowEmbeddedPermission("clipboard-sanitized-write", "https://127.0.0.1:8000/", `${origin}/`, origin),
    false,
  )
  assert.equal(allowEmbeddedPermission("clipboard-sanitized-write", "not-a-url", `${origin}/`, origin), false)
  assert.equal(allowEmbeddedPermission("clipboard-sanitized-write", "", "", origin), false)

  // Denies every other Electron permission even from the same origin.
  for (const denied of [
    "clipboard-read",
    "media",
    "geolocation",
    "notifications",
    "openExternal",
    "pointerLock",
    "fullscreen",
    "midi",
  ]) {
    assert.equal(allowEmbeddedPermission(denied, `${origin}/explorations/ws1`, `${origin}/`, origin), false)
  }
})
