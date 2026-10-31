import { createContext, useContext } from 'react'
import type { Me, Project, ProjectState, InboxItem } from './types'

export interface AppContextValue {
  me: Me
  projects: Project[]
  project?: ProjectState
  projectId: string
  setProjectId: (id: string) => void
  inbox: InboxItem[]
  openNewExploration: () => void
  openNewProject: () => void
}

export const AppContext = createContext<AppContextValue | null>(null)
export function useApp(): AppContextValue {
  const context = useContext(AppContext)
  if (!context) throw new Error('App context is not available')
  return context
}
