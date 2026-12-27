import type { KeyboardEvent } from 'react'

/** Arrow, Home and End keys move between tabs (WAI-ARIA tabs, automatic activation). */
export function onTabKey(
  event: KeyboardEvent<HTMLElement>,
  ids: string[],
  active: string,
  select: (id: string) => void,
  prefix: string,
) {
  const focusedEl =
    event.target instanceof HTMLElement ? event.target.closest<HTMLElement>('[role="tab"]') : null
  const focusedId =
    focusedEl?.id && focusedEl.id.startsWith(`${prefix}-`)
      ? focusedEl.id.slice(prefix.length + 1)
      : undefined
  const currentId = focusedId && ids.includes(focusedId) ? focusedId : active
  const index = ids.indexOf(currentId)
  if (index === -1) return
  const target = {
    ArrowRight: ids[(index + 1) % ids.length],
    ArrowLeft: ids[(index - 1 + ids.length) % ids.length],
    Home: ids[0],
    End: ids[ids.length - 1],
  }[event.key]
  if (!target) return
  event.preventDefault()
  select(target)
  document.getElementById(`${prefix}-${target}`)?.focus()
}
