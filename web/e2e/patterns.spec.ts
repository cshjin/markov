import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test } from '@playwright/test'
import * as patterns from '../src/patterns'

const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../src')

function walk(dir: string): string[] {
  const out: string[] = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walk(full))
    else if (/\.(ts|tsx)$/.test(entry.name)) out.push(full)
  }
  return out
}

test('every HTML5 pattern attribute in web/src compiles under RegExp /v and /u', () => {
  const exported = Object.entries(patterns)
  expect(exported.length).toBeGreaterThanOrEqual(4)
  for (const [name, value] of exported) {
    expect(typeof value, name).toBe('string')
    expect(() => new RegExp(`^(?:${value})$`, 'v'), `${name} (/v)`).not.toThrow()
    expect(() => new RegExp(`^(?:${value})$`, 'u'), `${name} (/u)`).not.toThrow()
  }

  // Also scan every literal pattern="..." attribute in TSX so a future inline regex cannot regress.
  const literalRegex = /\bpattern="([^"]+)"/g
  const found: Array<{ file: string; pattern: string }> = []
  for (const file of walk(srcDir)) {
    const content = fs.readFileSync(file, 'utf8')
    for (const match of content.matchAll(literalRegex)) {
      found.push({ file: path.relative(srcDir, file), pattern: match[1] })
    }
  }
  expect(found.length).toBeGreaterThan(0)
  for (const item of found) {
    expect(
      () => new RegExp(`^(?:${item.pattern})$`, 'v'),
      `${item.file}: ${item.pattern} (/v)`,
    ).not.toThrow()
    expect(
      () => new RegExp(`^(?:${item.pattern})$`, 'u'),
      `${item.file}: ${item.pattern} (/u)`,
    ).not.toThrow()
  }

  // Sanity-check handle patterns match valid inputs and reject invalid ones under /v.
  const handle = new RegExp(`^(?:${patterns.HANDLE_PATTERN})$`, 'v')
  expect(handle.test('hongwei-agent_1')).toBe(true)
  expect(handle.test('Bad Handle!')).toBe(false)

  const skill = new RegExp(`^(?:${patterns.SKILL_HANDLE_PATTERN})$`, 'v')
  expect(skill.test('units-audit')).toBe(true)
  expect(skill.test('units_audit')).toBe(false)
})
