/**
 * Pure helpers for scientific & engineering Markdown rendering:
 * - Code-aware LaTeX delimiter normalization (`\(...\)`, `\[...\]`, single-line `$$...$$`)
 * - Pandoc-style currency dollar protection so `$5 to $10` stays plain text while `$E = mc^2$` renders
 * - Defense-in-depth SVG sanitization for Mermaid diagrams (`DOMParser` + `XMLSerializer`)
 */

export const MERMAID_MAX_CHARS = 50_000

interface FenceState {
  char: '`' | '~'
  length: number
}

interface LinePrefixInfo {
  blockquotePrefix: string
  afterPrefixIndex: number
}

function readLineEnd(text: string, from: number): number {
  let idx = from
  while (idx < text.length && text[idx] !== '\n' && text[idx] !== '\r') {
    idx += 1
  }
  return idx
}

function readAfterNewline(text: string, lineEnd: number): number {
  if (lineEnd >= text.length) return lineEnd
  if (text[lineEnd] === '\r' && text[lineEnd + 1] === '\n') return lineEnd + 2
  return lineEnd + 1
}

function parseBlockquotePrefix(text: string, lineStart: number): LinePrefixInfo {
  let cursor = lineStart
  while (cursor < text.length) {
    let spaces = 0
    let probe = cursor
    while (probe < text.length && text[probe] === ' ' && spaces < 3) {
      spaces += 1
      probe += 1
    }
    if (probe < text.length && text[probe] === '>') {
      probe += 1
      if (probe < text.length && text[probe] === ' ') probe += 1
      cursor = probe
    } else {
      break
    }
  }
  return {
    blockquotePrefix: text.slice(lineStart, cursor),
    afterPrefixIndex: cursor,
  }
}

function matchFenceOpen(text: string, lineStart: number, lineEnd: number): FenceState | null {
  const { afterPrefixIndex } = parseBlockquotePrefix(text, lineStart)
  let idx = afterPrefixIndex
  let spaces = 0
  while (idx < lineEnd && text[idx] === ' ' && spaces < 3) {
    spaces += 1
    idx += 1
  }
  if (idx >= lineEnd) return null
  const ch = text[idx]
  if (ch !== '`' && ch !== '~') return null
  let count = 0
  while (idx < lineEnd && text[idx] === ch) {
    count += 1
    idx += 1
  }
  if (count < 3) return null
  if (ch === '`') {
    // CommonMark: backtick fence info strings cannot contain backticks.
    for (let j = idx; j < lineEnd; j += 1) {
      if (text[j] === '`') return null
    }
  }
  return { char: ch, length: count }
}

function matchFenceClose(
  text: string,
  lineStart: number,
  lineEnd: number,
  fence: FenceState,
): boolean {
  const { afterPrefixIndex } = parseBlockquotePrefix(text, lineStart)
  let idx = afterPrefixIndex
  let spaces = 0
  while (idx < lineEnd && text[idx] === ' ' && spaces < 3) {
    spaces += 1
    idx += 1
  }
  let count = 0
  while (idx < lineEnd && text[idx] === fence.char) {
    count += 1
    idx += 1
  }
  if (count < fence.length) return false
  while (idx < lineEnd) {
    if (text[idx] !== ' ' && text[idx] !== '\t') return false
    idx += 1
  }
  return true
}

function matchDisplayMathFenceOpen(
  text: string,
  lineStart: number,
  lineEnd: number,
): number | null {
  const { afterPrefixIndex } = parseBlockquotePrefix(text, lineStart)
  let idx = afterPrefixIndex
  let spaces = 0
  while (idx < lineEnd && text[idx] === ' ' && spaces < 3) {
    spaces += 1
    idx += 1
  }
  let count = 0
  while (idx < lineEnd && text[idx] === '$') {
    count += 1
    idx += 1
  }
  if (count < 2) return null
  // Only treat as a multiline flow fence when the opening line has no other `$` and ends at EOL.
  while (idx < lineEnd) {
    if (text[idx] !== ' ' && text[idx] !== '\t') return null
    idx += 1
  }
  return count
}

function matchDisplayMathFenceClose(
  text: string,
  lineStart: number,
  lineEnd: number,
  minLength: number,
): boolean {
  const { afterPrefixIndex } = parseBlockquotePrefix(text, lineStart)
  let idx = afterPrefixIndex
  let spaces = 0
  while (idx < lineEnd && text[idx] === ' ' && spaces < 3) {
    spaces += 1
    idx += 1
  }
  let count = 0
  while (idx < lineEnd && text[idx] === '$') {
    count += 1
    idx += 1
  }
  if (count < minLength) return false
  while (idx < lineEnd) {
    if (text[idx] !== ' ' && text[idx] !== '\t') return false
    idx += 1
  }
  return true
}

function isBlankLineAt(text: string, pos: number): boolean {
  if (pos >= text.length) return false
  let idx = pos
  if (text[idx] === '\r' && text[idx + 1] === '\n') idx += 2
  else if (text[idx] === '\n') idx += 1
  else return false

  while (idx < text.length && (text[idx] === ' ' || text[idx] === '\t')) {
    idx += 1
  }
  return idx < text.length && (text[idx] === '\n' || text[idx] === '\r')
}

function findInlineCodeSpanEnd(text: string, openIndex: number): number {
  let runLen = 0
  while (openIndex + runLen < text.length && text[openIndex + runLen] === '`') {
    runLen += 1
  }
  let idx = openIndex + runLen
  while (idx < text.length) {
    if (text[idx] === '\n' || text[idx] === '\r') {
      if (isBlankLineAt(text, idx)) return -1
      idx = readAfterNewline(text, idx)
      continue
    }
    if (text[idx] === '`') {
      let closeLen = 0
      while (idx + closeLen < text.length && text[idx + closeLen] === '`') {
        closeLen += 1
      }
      if (closeLen === runLen) return idx + closeLen
      idx += closeLen
      continue
    }
    idx += 1
  }
  return -1
}

function findDelimitedClose(
  text: string,
  contentStart: number,
  closeToken: string,
  allowBlankLines: boolean,
): number {
  let idx = contentStart
  while (idx < text.length) {
    const ch = text[idx]
    if (ch === '\n' || ch === '\r') {
      if (!allowBlankLines && isBlankLineAt(text, idx)) return -1
      const nextLineStart = readAfterNewline(text, idx)
      const nextLineEnd = readLineEnd(text, nextLineStart)
      if (matchFenceOpen(text, nextLineStart, nextLineEnd)) return -1
      idx = nextLineStart
      continue
    }
    // Consume escaped backslashes (and LaTeX row breaks `\\` such as `\\[4pt]`) as a unit.
    if (ch === '\\' && idx + 1 < text.length) {
      if (closeToken === '\\]' && text[idx + 1] === ']') return idx
      if (closeToken === '\\)' && text[idx + 1] === ')') return idx
      if (text[idx + 1] === '\\' || text[idx + 1] === '$') {
        idx += 2
        continue
      }
    }
    if (closeToken === '$$' && ch === '$' && text[idx + 1] === '$') {
      // Avoid matching inside a 3+ dollar run like `$$$`.
      if (text[idx + 2] === '$') {
        while (idx < text.length && text[idx] === '$') idx += 1
        continue
      }
      return idx
    }
    idx += 1
  }
  return -1
}

function hasUnescapedDollar(inner: string): boolean {
  for (let i = 0; i < inner.length; i += 1) {
    if (inner[i] === '\\' && i + 1 < inner.length) {
      i += 1
      continue
    }
    if (inner[i] === '$') return true
  }
  return false
}

function formatDisplayBlock(rawInner: string, blockquotePrefix: string): string {
  const lines = rawInner.split(/\r?\n/)
  const cleanedLines = blockquotePrefix
    ? lines.map((line) => {
        const trimmed = line.replace(/^(?:[ ]{0,3}>[ ]?)+/, '')
        return trimmed
      })
    : lines
  const trimmed = cleanedLines.join('\n').trim()
  if (!trimmed) return ''
  if (!blockquotePrefix) {
    return `\n$$\n${trimmed}\n$$\n`
  }
  const prefixedBody = trimmed
    .split('\n')
    .map((line) => `${blockquotePrefix}${line}`)
    .join('\n')
  return `\n${blockquotePrefix}$$\n${prefixedBody}\n${blockquotePrefix}$$\n`
}

/**
 * Normalizes LLM-style LaTeX math delimiters outside fenced code blocks, inline code spans,
 * and escaped backslashes (`\\(` / `\\[`), without corrupting ordinary currency prose:
 * - `\[ ... \]` (single-line or multi-line) -> `\n$$\n...\n$$\n`
 * - Single-line `$$ ... $$` -> `\n$$\n...\n$$\n` (so `remark-math` emits true display math)
 * - `\( ... \)` (single-paragraph inline math) -> `$...$` (trimmed)
 */
export function normalizeLatexDelimiters(markdown: string): string {
  if (!markdown) return markdown

  const out: string[] = []
  let i = 0
  let atLineStart = true
  let currentLineStart = 0
  let openFence: FenceState | null = null
  let openDisplayMathFenceLen: number | null = null

  while (i < markdown.length) {
    if (atLineStart) {
      currentLineStart = i
      const lineEnd = readLineEnd(markdown, i)
      const nextLine = readAfterNewline(markdown, lineEnd)

      if (openFence) {
        out.push(markdown.slice(i, nextLine))
        if (matchFenceClose(markdown, i, lineEnd, openFence)) {
          openFence = null
        }
        i = nextLine
        atLineStart = true
        continue
      }

      if (openDisplayMathFenceLen !== null) {
        out.push(markdown.slice(i, nextLine))
        if (matchDisplayMathFenceClose(markdown, i, lineEnd, openDisplayMathFenceLen)) {
          openDisplayMathFenceLen = null
        }
        i = nextLine
        atLineStart = true
        continue
      }

      const fence = matchFenceOpen(markdown, i, lineEnd)
      if (fence) {
        openFence = fence
        out.push(markdown.slice(i, nextLine))
        i = nextLine
        atLineStart = true
        continue
      }

      const displayFence = matchDisplayMathFenceOpen(markdown, i, lineEnd)
      if (displayFence !== null) {
        openDisplayMathFenceLen = displayFence
        out.push(markdown.slice(i, nextLine))
        i = nextLine
        atLineStart = true
        continue
      }

      atLineStart = false
    }

    const ch = markdown[i]

    if (ch === '\n' || ch === '\r') {
      const nextLine = readAfterNewline(markdown, i)
      out.push(markdown.slice(i, nextLine))
      i = nextLine
      atLineStart = true
      continue
    }

    // Preserve inline code spans verbatim (matching exact backtick run length).
    if (ch === '`') {
      const closeEnd = findInlineCodeSpanEnd(markdown, i)
      if (closeEnd !== -1) {
        out.push(markdown.slice(i, closeEnd))
        i = closeEnd
        continue
      }
      let runEnd = i
      while (runEnd < markdown.length && markdown[runEnd] === '`') runEnd += 1
      out.push(markdown.slice(i, runEnd))
      i = runEnd
      continue
    }

    // Backslash escapes and `\(...\)` / `\[...\]` delimiters.
    if (ch === '\\' && i + 1 < markdown.length) {
      const next = markdown[i + 1]
      if (next === '\\' || next === '`' || next === '$') {
        out.push(markdown.slice(i, i + 2))
        i += 2
        continue
      }

      if (next === '[') {
        const closeIdx = findDelimitedClose(markdown, i + 2, '\\]', true)
        if (closeIdx !== -1) {
          const { blockquotePrefix } = parseBlockquotePrefix(markdown, currentLineStart)
          const formatted = formatDisplayBlock(markdown.slice(i + 2, closeIdx), blockquotePrefix)
          if (formatted) {
            out.push(formatted)
            i = closeIdx + 2
            continue
          }
        }
        out.push('\\[')
        i += 2
        continue
      }

      if (next === '(') {
        const closeIdx = findDelimitedClose(markdown, i + 2, '\\)', false)
        if (closeIdx !== -1) {
          const inner = markdown
            .slice(i + 2, closeIdx)
            .replace(/\r?\n[ \t]*/g, ' ')
            .trim()
          if (inner && !hasUnescapedDollar(inner)) {
            out.push(`$${inner}$`)
            i = closeIdx + 2
            continue
          }
        }
        out.push('\\(')
        i += 2
        continue
      }
    }

    // Single-line `$$ ... $$` -> multiline display block so remark-math renders `.katex-display`.
    if (ch === '$' && markdown[i + 1] === '$') {
      if (markdown[i + 2] === '$') {
        let runEnd = i
        while (runEnd < markdown.length && markdown[runEnd] === '$') runEnd += 1
        out.push(markdown.slice(i, runEnd))
        i = runEnd
        continue
      }
      const closeIdx = findDelimitedClose(markdown, i + 2, '$$', false)
      if (closeIdx !== -1) {
        const { blockquotePrefix } = parseBlockquotePrefix(markdown, currentLineStart)
        const formatted = formatDisplayBlock(markdown.slice(i + 2, closeIdx), blockquotePrefix)
        if (formatted) {
          out.push(formatted)
          i = closeIdx + 2
          continue
        }
      }
      out.push('$$')
      i += 2
      continue
    }

    out.push(ch)
    i += 1
  }

  return out.join('')
}

function matchBareUrlEnd(text: string, index: number): number {
  if (!text.startsWith('http://', index) && !text.startsWith('https://', index)) {
    return -1
  }
  let end = index
  while (end < text.length && !/[\s<>()"'`]/.test(text[end])) {
    end += 1
  }
  return end > index ? end : -1
}

function findNextSingleDollar(text: string, from: number): number {
  let idx = from
  while (idx < text.length) {
    const ch = text[idx]
    if (ch === '\n' || ch === '\r') {
      if (isBlankLineAt(text, idx)) return -1
      const nextLineStart = readAfterNewline(text, idx)
      const nextLineEnd = readLineEnd(text, nextLineStart)
      if (
        matchFenceOpen(text, nextLineStart, nextLineEnd) ||
        matchDisplayMathFenceOpen(text, nextLineStart, nextLineEnd) !== null
      ) {
        return -1
      }
      idx = nextLineStart
      continue
    }
    if (ch === '`') {
      const spanEnd = findInlineCodeSpanEnd(text, idx)
      if (spanEnd !== -1) {
        idx = spanEnd
        continue
      }
      while (idx < text.length && text[idx] === '`') idx += 1
      continue
    }
    if (ch === '\\' && idx + 1 < text.length) {
      idx += 2
      continue
    }
    if (ch === '$') {
      if (text[idx + 1] === '$') {
        // Multi-dollar sequence cannot close a single-dollar inline math span.
        while (idx < text.length && text[idx] === '$') idx += 1
        continue
      }
      return idx
    }
    idx += 1
  }
  return -1
}

function isValidInlineMathSpan(text: string, openIdx: number, closeIdx: number): boolean {
  if (closeIdx <= openIdx + 1) return false
  // Pandoc rule 1: opening `$` cannot be followed immediately by whitespace.
  if (/\s/.test(text[openIdx + 1])) return false
  // Pandoc rule 2: closing `$` cannot be preceded immediately by whitespace.
  if (/\s/.test(text[closeIdx - 1])) return false
  // Guard European trailing currency (`10$–20$`): opening `$` cannot follow an ASCII digit.
  if (openIdx > 0 && /[0-9]/.test(text[openIdx - 1])) return false
  // Pandoc rule 3: closing `$` cannot be followed immediately by an ASCII digit (`$5-$10`, `$5 to $10`).
  if (closeIdx + 1 < text.length && /[0-9]/.test(text[closeIdx + 1])) return false
  // Guard currency followed by parenthesized/quoted inline math (`costs $500 ($x + y$)`).
  const inner = text.slice(openIdx + 1, closeIdx)
  if (/\s[([{"'\u201c\u2018]$/.test(inner)) return false
  return true
}

/**
 * Escapes non-math currency/prose `$` delimiters as `\$` (outside fenced code blocks,
 * inline code spans, display math blocks, and bare URLs) so `remark-math` never mangles
 * prose like `"costs $5 and saves $10"` while keeping genuine math like `$E = mc^2$`,
 * `$\alpha + \beta$`, `$O(n \log n)$`, and `$x_i \in \mathbb{R}^d$` intact.
 */
export function escapeCurrencyDollars(markdown: string): string {
  if (!markdown || !markdown.includes('$')) return markdown

  const out: string[] = []
  let i = 0
  let atLineStart = true
  let openFence: FenceState | null = null
  let openDisplayMathFenceLen: number | null = null

  while (i < markdown.length) {
    if (atLineStart) {
      const lineEnd = readLineEnd(markdown, i)
      const nextLine = readAfterNewline(markdown, lineEnd)

      if (openFence) {
        out.push(markdown.slice(i, nextLine))
        if (matchFenceClose(markdown, i, lineEnd, openFence)) {
          openFence = null
        }
        i = nextLine
        atLineStart = true
        continue
      }

      if (openDisplayMathFenceLen !== null) {
        out.push(markdown.slice(i, nextLine))
        if (matchDisplayMathFenceClose(markdown, i, lineEnd, openDisplayMathFenceLen)) {
          openDisplayMathFenceLen = null
        }
        i = nextLine
        atLineStart = true
        continue
      }

      const fence = matchFenceOpen(markdown, i, lineEnd)
      if (fence) {
        openFence = fence
        out.push(markdown.slice(i, nextLine))
        i = nextLine
        atLineStart = true
        continue
      }

      const displayFence = matchDisplayMathFenceOpen(markdown, i, lineEnd)
      if (displayFence !== null) {
        openDisplayMathFenceLen = displayFence
        out.push(markdown.slice(i, nextLine))
        i = nextLine
        atLineStart = true
        continue
      }

      atLineStart = false
    }

    const ch = markdown[i]

    if (ch === '\n' || ch === '\r') {
      const nextLine = readAfterNewline(markdown, i)
      out.push(markdown.slice(i, nextLine))
      i = nextLine
      atLineStart = true
      continue
    }

    if (ch === '`') {
      const closeEnd = findInlineCodeSpanEnd(markdown, i)
      if (closeEnd !== -1) {
        out.push(markdown.slice(i, closeEnd))
        i = closeEnd
        continue
      }
      let runEnd = i
      while (runEnd < markdown.length && markdown[runEnd] === '`') runEnd += 1
      out.push(markdown.slice(i, runEnd))
      i = runEnd
      continue
    }

    if (ch === '\\' && i + 1 < markdown.length) {
      out.push(markdown.slice(i, i + 2))
      i += 2
      continue
    }

    if (ch === 'h') {
      const urlEnd = matchBareUrlEnd(markdown, i)
      if (urlEnd !== -1) {
        out.push(markdown.slice(i, urlEnd))
        i = urlEnd
        continue
      }
    }

    if (ch === '$') {
      if (markdown[i + 1] === '$') {
        let runEnd = i
        while (runEnd < markdown.length && markdown[runEnd] === '$') runEnd += 1
        out.push(markdown.slice(i, runEnd))
        i = runEnd
        continue
      }
      const closeIdx = findNextSingleDollar(markdown, i + 1)
      if (closeIdx === -1) {
        // Lone `$` in paragraph cannot form math; keep unchanged.
        out.push('$')
        i += 1
        continue
      }
      if (isValidInlineMathSpan(markdown, i, closeIdx)) {
        out.push(markdown.slice(i, closeIdx + 1))
        i = closeIdx + 1
        continue
      }
      out.push('\\$')
      i += 1
      continue
    }

    out.push(ch)
    i += 1
  }

  return out.join('')
}

/**
 * Full scientific Markdown preprocessing pipeline run before `<ReactMarkdown>`:
 * normalizes LaTeX delimiters and protects ordinary currency prose from `remark-math`.
 */
export function prepareScientificMarkdown(markdown: string): string {
  return escapeCurrencyDollars(normalizeLatexDelimiters(markdown))
}

const MERMAID_TYPE_LABELS: ReadonlyArray<readonly [RegExp, string]> = [
  [/^(?:flowchart|graph)\b/i, 'flowchart'],
  [/^sequenceDiagram\b/i, 'sequence'],
  [/^stateDiagram(?:-v2)?\b/i, 'state'],
  [/^classDiagram(?:-v2)?\b/i, 'class'],
  [/^erDiagram\b/i, 'er'],
  [/^gantt\b/i, 'gantt'],
  [/^mindmap\b/i, 'mindmap'],
  [/^pie\b/i, 'pie'],
  [/^timeline\b/i, 'timeline'],
  [/^gitGraph\b/i, 'gitGraph'],
  [/^journey\b/i, 'journey'],
  [/^quadrantChart\b/i, 'quadrant'],
  [/^requirementDiagram\b/i, 'requirement'],
  [/^C4(?:Context|Container|Component|Dynamic|Deployment)\b/i, 'c4'],
  [/^sankey-beta\b/i, 'sankey'],
  [/^xychart-beta\b/i, 'xychart'],
  [/^block-beta\b/i, 'block'],
  [/^architecture-beta\b/i, 'architecture'],
  [/^kanban\b/i, 'kanban'],
]

/**
 * Detects a short human-readable diagram badge label from Mermaid source or Mermaid's diagramType.
 */
export function detectMermaidDiagramLabel(code: string, renderedType?: string): string | null {
  if (renderedType) {
    const cleaned = renderedType
      .toLowerCase()
      .replace(/-v\d+$/, '')
      .replace(/-beta$/, '')
      .replace(/diagram$/, '')
      .trim()
    if (cleaned) return cleaned
  }
  const lines = code.split(/\r?\n/)
  let inFrontMatter = false
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i].trim()
    if (!line || line.startsWith('%%')) continue
    if (i === 0 && line === '---') {
      inFrontMatter = true
      continue
    }
    if (inFrontMatter) {
      if (line === '---') inFrontMatter = false
      continue
    }
    for (const [pattern, label] of MERMAID_TYPE_LABELS) {
      if (pattern.test(line)) return label
    }
    return null
  }
  return null
}

const BLOCKED_SVG_ELEMENTS = new Set([
  'script',
  'foreignobject',
  'iframe',
  'object',
  'embed',
  'audio',
  'video',
  'applet',
  'base',
  'link',
  'meta',
  'animate',
  'set',
  'animatemotion',
  'animatetransform',
])

const URL_ATTRIBUTES = new Set(['href', 'src', 'action', 'formaction'])

function stripControlAndSpace(value: string): string {
  // Strip ASCII control characters and whitespace to defeat `java\tscript:` / `&#x09;` bypasses.
  let out = ''
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i)
    if (code > 0x20 && code !== 0x7f) {
      out += value[i]
    }
  }
  return out
}

function isSafeSvgHref(rawValue: string, tagName: string): boolean {
  const normalized = stripControlAndSpace(rawValue)
  if (!normalized) return true
  if (normalized.startsWith('#')) return true
  const lower = normalized.toLowerCase()
  if (
    lower.startsWith('javascript:') ||
    lower.startsWith('vbscript:') ||
    lower.startsWith('file:') ||
    lower.startsWith('blob:') ||
    lower.startsWith('//')
  ) {
    return false
  }
  if (lower.startsWith('data:')) {
    // Allow only non-SVG raster data URLs on <image>, never data:text/html or data:image/svg+xml.
    if (tagName === 'image') {
      return /^data:image\/(?:png|jpeg|jpg|gif|webp);base64,[a-z0-9+/=]+$/i.test(normalized)
    }
    return false
  }
  if (tagName === 'a') {
    return (
      lower.startsWith('https://') ||
      lower.startsWith('http://') ||
      lower.startsWith('mailto:') ||
      normalized.startsWith('/')
    )
  }
  // For non-anchor elements (<use>, <image>, <feImage>, etc.), block external URL fetches.
  return false
}

function isSafeCssValue(css: string): boolean {
  const lower = stripControlAndSpace(css).toLowerCase()
  if (
    lower.includes('javascript:') ||
    lower.includes('vbscript:') ||
    lower.includes('expression(') ||
    lower.includes('@import')
  ) {
    return false
  }
  // Allow internal fragment url(#...) references (markers/gradients) but block external/data URLs.
  const urlMatches = css.matchAll(/url\s*\(([^)]*)\)/gi)
  for (const match of urlMatches) {
    const target = match[1].trim().replace(/^['"]|['"]$/g, '')
    if (!target.startsWith('#')) return false
  }
  return true
}

function sanitizeStyleText(css: string): string {
  // Remove any `@import` rules and unsafe url(...) / expression(...) declarations.
  let cleaned = css.replace(/@import\b[^;]*;?/gi, '')
  cleaned = cleaned.replace(/expression\s*\([^)]*\)/gi, '')
  cleaned = cleaned.replace(/javascript\s*:/gi, '')
  cleaned = cleaned.replace(/vbscript\s*:/gi, '')
  cleaned = cleaned.replace(/url\s*\(([^)]*)\)/gi, (full, inner: string) => {
    const target = inner.trim().replace(/^['"]|['"]$/g, '')
    return target.startsWith('#') ? full : 'none'
  })
  return cleaned
}

/**
 * Defense-in-depth SVG sanitizer on top of Mermaid's `securityLevel: 'strict'`.
 * Parses via `DOMParser('image/svg+xml')`, rejects non-`<svg>` roots or XML parser errors,
 * removes dangerous elements, strips `on*` handlers and unsafe URLs, guarantees safe
 * responsive viewBox/sizing & WCAG accessible name, and serializes via `XMLSerializer`.
 */
export function sanitizeMermaidSvg(svg: string, fallbackAriaLabel = 'Mermaid diagram'): string {
  if (typeof svg !== 'string' || !svg.trim()) {
    throw new Error('Empty Mermaid SVG output.')
  }
  if (typeof DOMParser === 'undefined' || typeof XMLSerializer === 'undefined') {
    throw new Error('DOMParser and XMLSerializer are required to sanitize SVG.')
  }

  const parser = new DOMParser()
  const doc = parser.parseFromString(svg, 'image/svg+xml')
  if (
    doc.getElementsByTagName('parsererror').length > 0 ||
    doc.getElementsByTagNameNS('*', 'parsererror').length > 0
  ) {
    throw new Error('Malformed Mermaid SVG output.')
  }

  const root = doc.documentElement
  if (
    !root ||
    root.localName.toLowerCase() !== 'svg' ||
    (root.namespaceURI !== null && root.namespaceURI !== 'http://www.w3.org/2000/svg')
  ) {
    throw new Error('Mermaid output did not produce an <svg> root element.')
  }

  // Snapshot all descendants before mutating the tree.
  const queue: Element[] = [root]
  while (queue.length > 0) {
    const el = queue.shift()!
    const tag = el.localName.toLowerCase()

    if (el !== root && BLOCKED_SVG_ELEMENTS.has(tag)) {
      el.remove()
      continue
    }

    if (tag === 'style') {
      el.textContent = sanitizeStyleText(el.textContent ?? '')
    }

    for (const attr of Array.from(el.attributes)) {
      const local = attr.localName.toLowerCase()
      const name = attr.name.toLowerCase()
      if (local.startsWith('on') || name.startsWith('on')) {
        el.removeAttributeNode(attr)
        continue
      }
      if (URL_ATTRIBUTES.has(local) || name === 'xlink:href') {
        if (!isSafeSvgHref(attr.value, tag)) {
          el.removeAttributeNode(attr)
        }
        continue
      }
      if (local === 'style' && !isSafeCssValue(attr.value)) {
        el.removeAttributeNode(attr)
      }
    }

    if (tag === 'a') {
      const href =
        el.getAttribute('href') ?? el.getAttributeNS('http://www.w3.org/1999/xlink', 'href')
      if (href && /^https?:\/\//i.test(href.trim())) {
        el.setAttribute('target', '_blank')
        el.setAttribute('rel', 'noopener noreferrer')
      }
    }

    for (const child of Array.from(el.children)) {
      queue.push(child)
    }
  }

  if (!root.getAttribute('xmlns')) {
    root.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
  }

  // Ensure a valid responsive viewBox if only numeric width/height attributes were supplied.
  if (!root.getAttribute('viewBox')) {
    const rawW = Number.parseFloat(root.getAttribute('width') ?? '')
    const rawH = Number.parseFloat(root.getAttribute('height') ?? '')
    if (Number.isFinite(rawW) && rawW > 0 && Number.isFinite(rawH) && rawH > 0) {
      root.setAttribute('viewBox', `0 0 ${rawW} ${rawH}`)
    }
  }

  if (root.getAttribute('viewBox')) {
    root.removeAttribute('height')
    if (!root.getAttribute('width')) {
      root.setAttribute('width', '100%')
    }
  }

  // Guarantee an accessible name on `<svg role="img">` for WCAG 2.1 AA compliance.
  const hasDirectTitle = Array.from(root.children).some(
    (child) => child.localName.toLowerCase() === 'title' && Boolean(child.textContent?.trim()),
  )
  if (
    root.getAttribute('role') === 'img' &&
    !root.getAttribute('aria-label') &&
    !root.getAttribute('aria-labelledby') &&
    !hasDirectTitle
  ) {
    root.setAttribute('aria-label', fallbackAriaLabel)
  }

  return new XMLSerializer().serializeToString(root)
}
