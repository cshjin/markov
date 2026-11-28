import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'

/** 'offline' only after the stream failed; views keep refreshing on a timer meanwhile. */
export type LiveState = 'connecting' | 'connected' | 'offline'

export function useResearchEvents(workspaceId: string): LiveState {
  const client = useQueryClient()
  const [state, setState] = useState<LiveState>('connecting')
  useEffect(() => {
    const stream = new EventSource(`/v1/workspaces/${workspaceId}/events/stream`)
    const refresh = () => {
      void client.invalidateQueries()
    }
    stream.onopen = () => setState('connected')
    stream.onerror = () => setState('offline')
    stream.addEventListener('change', refresh)
    stream.addEventListener('reset', refresh)
    stream.addEventListener('access_lost', () => {
      setState('offline')
      stream.close()
      client.removeQueries({ predicate: (query) => query.queryKey.includes(workspaceId) })
      refresh()
    })
    return () => stream.close()
  }, [client, workspaceId])
  return state
}
