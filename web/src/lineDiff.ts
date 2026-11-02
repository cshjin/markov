import { diffLines } from 'diff'

const MAX_INPUT_CHARS = 1_048_576
const MAX_INPUT_LINES = 20_000
const MAX_VISIBLE_ROWS = 5_000
const CONTEXT_LINES = 3

export interface DiffLine {
  type: 'same' | 'add' | 'del'
  oldLineNumber?: number
  newLineNumber?: number
  text: string
}

export interface DiffRow {
  old?: DiffLine
  selected?: DiffLine
}

export interface LineComparison {
  status: 'ready' | 'identical' | 'limited'
  rows: DiffRow[]
  additions: number
  deletions: number
}

function tooManyLines(text: string): boolean {
  let lines = text && !text.endsWith('\n') ? 1 : 0
  for (let index = 0; index < text.length; index++) {
    if (text[index] === '\n' && ++lines > MAX_INPUT_LINES) return true
  }
  return false
}

function linesOf(text: string): string[] {
  if (!text) return []
  const lines = text.split('\n')
  if (text.endsWith('\n')) lines.pop()
  return lines
}

export function compareLines(oldText: string, newText: string): LineComparison {
  const empty = { rows: [], additions: 0, deletions: 0 }
  if (oldText === newText) return { ...empty, status: 'identical' }
  if (
    oldText.length + newText.length > MAX_INPUT_CHARS ||
    tooManyLines(oldText) ||
    tooManyLines(newText)
  ) {
    return { ...empty, status: 'limited' }
  }
  // A bounded Myers diff avoids the original O(m*n) matrix. Both algorithm work
  // and rendered DOM size have independent limits; source contents stay intact.
  const changes = diffLines(oldText, newText, { maxEditLength: 1000, timeout: 75 })
  if (!changes) return { ...empty, status: 'limited' }
  const rows: DiffRow[] = []
  let oldNumber = 1
  let newNumber = 1
  let additions = 0
  let deletions = 0
  for (let index = 0; index < changes.length;) {
    const change = changes[index]
    if (!change.added && !change.removed) {
      for (const text of linesOf(change.value)) {
        const line: DiffLine = {
          type: 'same',
          text,
          oldLineNumber: oldNumber++,
          newLineNumber: newNumber++,
        }
        rows.push({ old: line, selected: line })
      }
      index++
      continue
    }
    const removed: DiffLine[] = []
    const added: DiffLine[] = []
    while (index < changes.length && (changes[index].added || changes[index].removed)) {
      const next = changes[index++]
      for (const text of linesOf(next.value)) {
        if (next.removed) removed.push({ type: 'del', text, oldLineNumber: oldNumber++ })
        else added.push({ type: 'add', text, newLineNumber: newNumber++ })
      }
    }
    additions += added.length
    deletions += removed.length
    for (let offset = 0; offset < Math.max(removed.length, added.length); offset++) {
      // Explicit gaps keep every subsequent unchanged line aligned in Split view.
      rows.push({ old: removed[offset], selected: added[offset] })
    }
  }
  return { status: 'ready', rows, additions, deletions }
}

export type PreviewItem =
  | { kind: 'row'; index: number; row: DiffRow }
  | { kind: 'fold'; index: number; count: number; expanded: boolean }

export function unifiedItems(
  items: PreviewItem[],
): ({ kind: 'line'; key: string; line: DiffLine } | Extract<PreviewItem, { kind: 'fold' }>)[] {
  const result: (
    { kind: 'line'; key: string; line: DiffLine } | Extract<PreviewItem, { kind: 'fold' }>
  )[] = []
  let removed: DiffLine[] = []
  let added: DiffLine[] = []
  const flush = () => {
    for (const line of [...removed, ...added])
      result.push({
        kind: 'line',
        key: `${line.type}-${line.oldLineNumber ?? line.newLineNumber}`,
        line,
      })
    removed = []
    added = []
  }
  for (const item of items) {
    if (item.kind === 'fold') {
      flush()
      result.push(item)
    } else if (item.row.old?.type === 'same') {
      flush()
      result.push({ kind: 'line', key: `same-${item.row.old.oldLineNumber}`, line: item.row.old })
    } else {
      if (item.row.old) removed.push(item.row.old)
      if (item.row.selected) added.push(item.row.selected)
    }
  }
  flush()
  return result
}

export function foldRows(
  rows: DiffRow[],
  expanded: ReadonlySet<number>,
): { items: PreviewItem[]; truncated: boolean } {
  const items: PreviewItem[] = []
  const append = (start: number, end: number) => {
    for (let index = start; index < end; index++)
      items.push({ kind: 'row', index, row: rows[index] })
  }
  for (let start = 0; start < rows.length;) {
    if (rows[start].old?.type !== 'same') {
      append(start, start + 1)
      start++
      continue
    }
    let end = start
    while (end < rows.length && rows[end].old?.type === 'same') end++
    const count = end - start
    if (count <= 2 * CONTEXT_LINES + 1) {
      append(start, end)
    } else if (expanded.has(start)) {
      items.push({ kind: 'fold', index: start, count, expanded: true })
      append(start, end)
    } else {
      const before = start === 0 ? 0 : CONTEXT_LINES
      const after = end === rows.length ? 0 : CONTEXT_LINES
      append(start, start + before)
      items.push({ kind: 'fold', index: start, count: count - before - after, expanded: false })
      append(end - after, end)
    }
    start = end
  }
  return { items: items.slice(0, MAX_VISIBLE_ROWS), truncated: items.length > MAX_VISIBLE_ROWS }
}

export function lineEndings(text: string): string {
  if (!text) return 'empty'
  const crlf = text.includes('\r\n')
  const lf = text.replaceAll('\r\n', '').includes('\n')
  return crlf && lf ? 'mixed CRLF/LF' : crlf ? 'CRLF' : lf ? 'LF' : 'no line breaks'
}
