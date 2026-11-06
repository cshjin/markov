import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'

export function useResearchEvents(workspaceId: string) {
  const client = useQueryClient()
  const [connected, setConnected] = useState(false)
  useEffect(() => {
    const stream = new EventSource(`/v1/workspaces/${workspaceId}/events/stream`)
    const refresh = () => {
      void client.invalidateQueries()
    }
    stream.onopen = () => setConnected(true)
    stream.onerror = () => setConnected(false)
    stream.addEventListener('change', refresh)
    stream.addEventListener('reset', refresh)
    stream.addEventListener('access_lost', () => {
      setConnected(false)
      stream.close()
      client.removeQueries({ predicate: (query) => query.queryKey.includes(workspaceId) })
      refresh()
    })
    return () => stream.close()
  }, [client, workspaceId])
  return connected
}
