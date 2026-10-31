import { createContext } from 'react'

export const ToastContext = createContext<(message: string, error?: boolean) => void>(() => {})
