import { expect, test } from '@playwright/test'
import { compareLines, foldRows, lineEndings, unifiedItems } from '../src/lineDiff'

test('line diff aligns insertion gaps and preserves unified replacement order', () => {
  const inserted = compareLines('alpha\nbeta\ntail\n', 'alpha\ninserted\nbeta\ntail\n')
  expect(inserted.status).toBe('ready')
  expect(
    inserted.rows.map((row) => [
      row.old?.oldLineNumber ?? null,
      row.selected?.newLineNumber ?? null,
    ]),
  ).toEqual([
    [1, 1],
    [null, 2],
    [2, 3],
    [3, 4],
  ])
  const replaced = compareLines('head\nold one\nold two\ntail\n', 'head\nnew one\ntail\n')
  const lines = unifiedItems(foldRows(replaced.rows, new Set()).items).flatMap((item) =>
    item.kind === 'line' ? [`${item.line.type}:${item.line.text}`] : [],
  )
  expect(lines).toEqual(['same:head', 'del:old one', 'del:old two', 'add:new one', 'same:tail'])
  expect(replaced.additions).toBe(1)
  expect(replaced.deletions).toBe(2)
})

test('line diff handles empty files, final newlines, and CRLF without phantom lines', () => {
  expect(compareLines('', '').status).toBe('identical')
  expect(compareLines('', '\n').additions).toBe(1)
  expect(compareLines('one\n', '').deletions).toBe(1)
  const eof = compareLines('one\n', 'one')
  expect(eof.rows).toHaveLength(1)
  expect(eof.rows[0].old?.text).toBe('one')
  expect(eof.rows[0].selected?.text).toBe('one')
  const endings = compareLines('one\r\n', 'one\n')
  expect(endings.rows).toHaveLength(1)
  expect(lineEndings('one\r\n')).toBe('CRLF')
  expect(lineEndings('one\r\ntwo\n')).toBe('mixed CRLF/LF')
})

test('unchanged context can be folded and expanded with a bounded preview', () => {
  const prefix = Array.from({ length: 40 }, (_, index) => `context ${index}`).join('\n') + '\n'
  const diff = compareLines(prefix + 'old\n', prefix + 'new\n')
  const folded = foldRows(diff.rows, new Set())
  const fold = folded.items.find((item) => item.kind === 'fold')!
  expect(fold.kind).toBe('fold')
  const expanded = foldRows(diff.rows, new Set([fold.index]))
  expect(expanded.items.length).toBeGreaterThan(folded.items.length)
  expect(
    expanded.items.some((item) => item.kind === 'row' && item.row.old?.text === 'context 10'),
  ).toBe(true)
  const largePrefix = 'same\n'.repeat(8000)
  const large = compareLines(largePrefix + 'old\n', largePrefix + 'new\n')
  const limited = foldRows(large.rows, new Set([0]))
  expect(limited.truncated).toBe(true)
  expect(limited.items.length).toBeLessThanOrEqual(5000)
})

test('allowed-size pathological inputs bail out instead of allocating a quadratic matrix', () => {
  expect(compareLines('old\n'.repeat(20001), 'new\n'.repeat(20001)).status).toBe('limited')
  expect(compareLines('old\n'.repeat(3000), 'new\n'.repeat(3000)).status).toBe('limited')
})
