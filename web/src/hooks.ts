import { useContext } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ToastContext } from './notifications'

export const useToast = () => useContext(ToastContext)

export function useAction<T, V = void>(
  fn: (variables: V) => Promise<T>,
  onSuccess?: (result: T) => void,
  message?: string,
  onError?: (error: unknown) => void,
) {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: fn,
    networkMode: 'always',
    retry: false,
    onSuccess: (result) => {
      void queryClient.invalidateQueries()
      if (message) toast(message)
      onSuccess?.(result)
    },
    onError: (error) => {
      toast(error instanceof Error ? error.message : 'Unable to complete that action.', true)
      onError?.(error)
    },
  })
}
