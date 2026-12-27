import { useEffect, useRef } from 'react'
import { useQueryClient, type QueryKey } from '@tanstack/react-query'
import { api, ApiError } from './api'

/**
 * Long-poll a Markov `/wait` endpoint and invalidate the given query keys
 * whenever an event lands. Falls back to slow polling on repeated failure.
 * A wait re-checks access on every pass, so losing access ends it with 401, 403
 * or 404; the views refresh at once to drop what the reader can no longer see.
 */
export function useWait(path: string, keys: QueryKey[], enabled = true) {
  const queryClient = useQueryClient()
  const cursor = useRef<number | null>(null)
  const failures = useRef(0)

  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    let timer: number | undefined

    const invalidate = () => {
      for (const key of keys) queryClient.invalidateQueries({ queryKey: key })
    }

    const loop = async () => {
      while (!cancelled) {
        const separator = path.includes('?') ? '&' : '?'
        const after = cursor.current ?? 0
        const controller = new AbortController()
        const timeout = window.setTimeout(() => controller.abort(), 40_000)
        try {
          // Cursor 0 means "tell me the current tip on first poll"; the server
          // returns any events already past 0, which is fine for a cold start.
          const result = await api<{ events: { seq: number }[]; cursor: number }>(
            `${path}${separator}after=${after}&wait=25`,
            { signal: controller.signal },
          )
          failures.current = 0
          const hadEvents = result.events.length > 0
          cursor.current = Math.max(result.cursor ?? after, after)
          if (hadEvents) invalidate()
        } catch (error) {
          if (cancelled) return
          if (error instanceof DOMException && error.name === 'AbortError') continue
          if (error instanceof ApiError && [401, 403, 404].includes(error.status)) invalidate()
          failures.current += 1
          const backoff = Math.min(30000, 1000 * 2 ** failures.current)
          await new Promise((resolve) => {
            timer = window.setTimeout(resolve, backoff)
          })
          if (failures.current >= 5) invalidate()
        } finally {
          window.clearTimeout(timeout)
        }
      }
    }
    void loop()
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, enabled])
}
