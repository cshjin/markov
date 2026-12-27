import { createContext } from 'react'

export const ToastContext = createContext<(message: string, error?: boolean) => void>(() => {})

export interface DialogToastHostRegistry {
  push: (node: HTMLDivElement) => void
  pop: (node: HTMLDivElement) => void
}

export const DialogToastHostContext = createContext<DialogToastHostRegistry>({
  push: () => {},
  pop: () => {},
})
