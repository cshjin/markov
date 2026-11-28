import type { KeyboardEvent } from 'react'

/** Arrow, Home and End keys move between tabs (WAI-ARIA tabs, automatic activation). */
export function onTabKey(
  event: KeyboardEvent<HTMLElement>,
  ids: string[],
  active: string,
  select: (id: string) => void,
  prefix: string,
) {
  const index = ids.indexOf(active)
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
