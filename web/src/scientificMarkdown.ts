/**
 * Pure helpers & CommonMark-native remark plugin for scientific & engineering Markdown:
 * - `remarkScientificMath`: micromark syntax extension that tokenizes `\(...\)`, `\[...\]`,
 *   `$$...$$` (block & container-safe inline display), and Pandoc/currency-safe `$...$`
 *   directly inside CommonMark's own parser — automatically respecting 4-space indented code,
 *   list/blockquote fenced code blocks, inline code spans, link destinations, blockquotes,
 *   lists, and GFM tables without ever mutating raw Markdown strings or splitting containers.
 * - `sanitizeMermaidSvg`: defense-in-depth SVG sanitizer (`DOMParser` + `XMLSerializer`).
 * - `detectMermaidDiagramLabel`: diagram-type badge detector.
 */

export const MERMAID_MAX_CHARS = 50_000

type Code = number | null
type State = (code: Code) => State | undefined

interface MicromarkToken {
  type: string
}

interface MicromarkEffects {
  enter(type: string, fields?: Record<string, unknown>): MicromarkToken
  exit(type: string): MicromarkToken
  consume(code: Code): void
  attempt(construct: MicromarkConstruct, ok: State, nok: State): State
  check(construct: MicromarkConstruct, ok: State, nok: State): State
}

interface MicromarkTokenizeContext {
  previous: Code
  interrupt?: boolean
  events: Array<[string, MicromarkToken, MicromarkTokenizeContext]>
  parser: { lazy: Record<number, boolean> }
  now(): { line: number; column: number; offset: number }
  sliceSerialize(token: MicromarkToken, expandTabs?: boolean): string
}

interface MicromarkConstruct {
  name?: string
  concrete?: boolean
  partial?: boolean
  previous?: (this: MicromarkTokenizeContext, code: Code) => boolean
  tokenize: (
    this: MicromarkTokenizeContext,
    effects: MicromarkEffects,
    ok: State,
    nok: State,
  ) => State
}

interface FromMarkdownContext {
  stack: Array<{
    type: string
    value?: string
    data?: {
      hName?: string
      hProperties?: Record<string, unknown>
      hChildren?: Array<{ type: string; value: string }>
    }
  }>
  config: {
    enter: { data: (this: FromMarkdownContext, token: MicromarkToken) => void }
    exit: { data: (this: FromMarkdownContext, token: MicromarkToken) => void }
  }
  enter(node: Record<string, unknown>, token: MicromarkToken): void
  exit(token: MicromarkToken): void
  buffer(): void
  resume(): string
}

interface UnifiedProcessorLike {
  data(): object
}

const isEol = (code: Code): boolean => code === -5 || code === -4 || code === -3
const isSpace = (code: Code): boolean => code === 32 || code === 9 || code === -2 || code === -1
const isDigit = (code: Code): boolean => code !== null && code >= 48 && code <= 57
const isAsciiWord = (code: Code): boolean =>
  code !== null && ((code >= 65 && code <= 90) || (code >= 97 && code <= 122) || code === 95)

function isInsideBareUrl(
  events: Array<[string, MicromarkToken, MicromarkTokenizeContext]>,
  context: MicromarkTokenizeContext,
): boolean {
  let recent = ''
  for (let idx = events.length - 1; idx >= 0 && recent.length < 256; idx -= 1) {
    const [kind, token] = events[idx]
    if (kind !== 'exit') continue
    if (token.type === 'lineEnding') break
    if (token.type === 'data') {
      recent = context.sliceSerialize(token) + recent
    }
  }
  return /https?:\/\/[^\s<>()"'`]*$/i.test(recent)
}

function makeDisplayFlowConstruct(openKind: 'dollar' | 'bracket'): MicromarkConstruct {
  const isDollar = openKind === 'dollar'

  const nonLazyContinuation: MicromarkConstruct = {
    partial: true,
    tokenize(effects, ok, nok) {
      return (code) => {
        if (code === null) return nok(code)
        effects.enter('lineEnding')
        effects.consume(code)
        effects.exit('lineEnding')
        return (nextCode) => (this.parser.lazy[this.now().line] ? nok(nextCode) : ok(nextCode))
      }
    },
  }

  return {
    name: isDollar ? 'sciMathFlowDollar' : 'sciMathFlowBracket',
    concrete: true,
    tokenize(effects, ok, nok) {
      const isInterrupt = Boolean(this.interrupt)
      const tail = this.events[this.events.length - 1]
      const initialSize =
        tail && tail[1].type === 'linePrefix' ? tail[2].sliceSerialize(tail[1], true).length : 0
      let sizeOpen = 0
      let hasNonSpace = false

      const closeConstruct: MicromarkConstruct = {
        partial: true,
        tokenize(eff, ok2, nok2) {
          let spaces = 0
          let closed = 0
          return leadSpace

          function leadSpace(code: Code): State | undefined {
            if (spaces < 3 && isSpace(code)) {
              spaces += 1
              eff.consume(code)
              return leadSpace
            }
            if (isDollar) {
              if (code !== 36) return nok2(code)
              eff.enter('sciFlowFence')
              return closeDollar(code)
            }
            if (code !== 92) return nok2(code)
            eff.enter('sciFlowFence')
            eff.consume(code)
            return closeBracket
          }

          function closeDollar(code: Code): State | undefined {
            if (code === 36) {
              closed += 1
              eff.consume(code)
              return closeDollar
            }
            if (closed < sizeOpen) return nok2(code)
            return closeTrailingSpace(code)
          }

          function closeBracket(code: Code): State | undefined {
            if (code !== 93) return nok2(code)
            eff.consume(code)
            return closeTrailingSpace
          }

          function closeTrailingSpace(code: Code): State | undefined {
            if (isSpace(code)) {
              eff.consume(code)
              return closeTrailingSpace
            }
            if (code === null || isEol(code)) {
              eff.exit('sciFlowFence')
              return ok2(code)
            }
            return nok2(code)
          }
        },
      }

      return start

      function start(code: Code): State | undefined {
        // Never interrupt a paragraph with an unverified block fence; inline text constructs
        // handle `$$\n...\n$$` and `\[\n...\n\]` inside paragraphs cleanly without splitting text.
        if (isInterrupt) return nok(code)
        if (isDollar ? code !== 36 : code !== 92) return nok(code)
        effects.enter('sciDisplayFlow')
        effects.enter('sciFlowFence')
        if (isDollar) return openDollar(code)
        effects.consume(code)
        return openBracket
      }

      function openDollar(code: Code): State | undefined {
        if (code === 36) {
          effects.consume(code)
          sizeOpen += 1
          return openDollar
        }
        if (sizeOpen < 2) return nok(code)
        return openTrailingSpace(code)
      }

      function openBracket(code: Code): State | undefined {
        if (code !== 91) return nok(code)
        effects.consume(code)
        return openTrailingSpace
      }

      function openTrailingSpace(code: Code): State | undefined {
        if (isSpace(code)) {
          effects.consume(code)
          return openTrailingSpace
        }
        if (isEol(code)) {
          effects.exit('sciFlowFence')
          return effects.attempt(nonLazyContinuation, beforeLine, nok)(code)
        }
        return nok(code)
      }

      function beforeLine(code: Code): State | undefined {
        return effects.attempt(closeConstruct, finishClosed, contentStart)(code)
      }

      function contentStart(code: Code): State | undefined {
        if (code === null) return nok(code)
        if (isEol(code)) {
          return effects.attempt(nonLazyContinuation, beforeLine, nok)(code)
        }
        let skipped = 0
        const skipIndent: State = (c) => {
          if (skipped < initialSize && isSpace(c)) {
            skipped += 1
            effects.consume(c)
            return skipIndent
          }
          return beforeChunk(c)
        }
        return skipIndent(code)
      }

      function beforeChunk(code: Code): State | undefined {
        if (code === null) return nok(code)
        if (isEol(code)) {
          return effects.attempt(nonLazyContinuation, beforeLine, nok)(code)
        }
        effects.enter('sciMathData')
        return chunk(code)
      }

      function chunk(code: Code): State | undefined {
        if (code === null) return nok(code)
        if (isEol(code)) {
          effects.exit('sciMathData')
          return beforeChunk(code)
        }
        if (!isSpace(code)) hasNonSpace = true
        effects.consume(code)
        return chunk
      }

      function finishClosed(code: Code): State | undefined {
        if (!hasNonSpace) return nok(code)
        effects.exit('sciDisplayFlow')
        return ok(code)
      }
    },
  }
}

const latexTextConstruct: MicromarkConstruct = {
  name: 'sciLatexText',
  tokenize(effects, ok, nok) {
    const inBareUrl = isInsideBareUrl(this.events, this)
    let isDisplay = false
    let closeChar = 0
    let hasNonSpace = false
    let inData = false

    const checkClose: MicromarkConstruct = {
      partial: true,
      tokenize(eff, ok2, nok2) {
        return (code) => {
          if (code !== 92) return nok2(code)
          eff.consume(code)
          return (nextCode) =>
            nextCode === closeChar ? (eff.consume(nextCode), ok2) : nok2(nextCode)
        }
      },
    }

    return start

    function start(code: Code): State | undefined {
      if (code !== 92 || inBareUrl) return nok(code)
      effects.enter('sciMathSeq')
      effects.consume(code)
      return afterSlash
    }

    function afterSlash(code: Code): State | undefined {
      if (code !== 40 && code !== 91) return nok(code)
      isDisplay = code === 91
      closeChar = isDisplay ? 93 : 41
      effects.consume(code)
      effects.exit('sciMathSeq')
      effects.enter(isDisplay ? 'sciDisplayInline' : 'sciInlineMath')
      return between
    }

    function ensureData() {
      if (!inData) {
        effects.enter('sciMathData')
        inData = true
      }
    }

    function closeData() {
      if (inData) {
        effects.exit('sciMathData')
        inData = false
      }
    }

    function between(code: Code): State | undefined {
      if (code === null) return nok(code)
      if (isEol(code)) {
        closeData()
        effects.enter('lineEnding')
        effects.consume(code)
        effects.exit('lineEnding')
        return between
      }
      if (code === 92) {
        return effects.check(checkClose, closeSeq, innerSlash)(code)
      }
      if (!isSpace(code)) hasNonSpace = true
      ensureData()
      effects.consume(code)
      return between
    }

    function innerSlash(code: Code): State | undefined {
      hasNonSpace = true
      ensureData()
      effects.consume(code)
      return (nextCode) => {
        if (nextCode === null) return nok(nextCode)
        // Consume `\\` (LaTeX row separator such as `\\[4pt]`) as a 2-char unit.
        if (nextCode === 92) {
          effects.consume(nextCode)
          return between
        }
        return between(nextCode)
      }
    }

    function closeSeq(code: Code): State | undefined {
      if (!hasNonSpace) return nok(code)
      closeData()
      effects.exit(isDisplay ? 'sciDisplayInline' : 'sciInlineMath')
      effects.enter('sciMathSeq')
      effects.consume(code)
      return (nextCode) => {
        effects.consume(nextCode)
        effects.exit('sciMathSeq')
        return ok
      }
    }
  },
}

const checkDoubleDollarClose: MicromarkConstruct = {
  partial: true,
  tokenize(effects, ok, nok) {
    return (code) => {
      if (code !== 36) return nok(code)
      effects.consume(code)
      return (nextCode) => {
        if (nextCode !== 36) return nok(nextCode)
        effects.consume(nextCode)
        return (afterCode) => (afterCode === 36 ? nok(afterCode) : ok(afterCode))
      }
    }
  },
}

const dollarTextConstruct: MicromarkConstruct = {
  name: 'sciDollarText',
  previous(code) {
    if (code === 36) {
      const tail = this.events[this.events.length - 1]
      return Boolean(tail && tail[1].type === 'characterEscape')
    }
    return true
  },
  tokenize(effects, ok, nok) {
    const precededByDigit = isDigit(this.previous)
    const inBareUrl = isInsideBareUrl(this.events, this)

    let sizeOpen = 0
    let inData = false
    let innerText = ''
    let lastCode: Code = null

    return start

    function start(code: Code): State | undefined {
      if (code !== 36 || inBareUrl) return nok(code)
      effects.enter('sciMathSeq')
      return openSeq(code)
    }

    function openSeq(code: Code): State | undefined {
      if (code === 36) {
        effects.consume(code)
        sizeOpen += 1
        return openSeq
      }
      effects.exit('sciMathSeq')
      if (sizeOpen > 2) return nok(code)
      if (sizeOpen === 1) {
        // Guard European trailing currency (`10$–20$`) and Pandoc rule 1 (no leading whitespace).
        if (precededByDigit) return nok(code)
        if (code === null || isSpace(code) || isEol(code)) return nok(code)
        effects.enter('sciInlineMath')
        return singleBody(code)
      }
      effects.enter('sciDisplayInline')
      return doubleBody(code)
    }

    function ensureData() {
      if (!inData) {
        effects.enter('sciMathData')
        inData = true
      }
    }

    function closeData() {
      if (inData) {
        effects.exit('sciMathData')
        inData = false
      }
    }

    function doubleBody(code: Code): State | undefined {
      if (code === null) return nok(code)
      if (isEol(code)) {
        closeData()
        effects.enter('lineEnding')
        effects.consume(code)
        effects.exit('lineEnding')
        innerText += '\n'
        return doubleBody
      }
      if (code === 92) {
        ensureData()
        effects.consume(code)
        innerText += '\\'
        return (nextCode) => {
          if (nextCode === null) return nok(nextCode)
          if (nextCode === 92 || nextCode === 36) {
            effects.consume(nextCode)
            innerText += String.fromCharCode(nextCode)
            return doubleBody
          }
          return doubleBody(nextCode)
        }
      }
      if (code === 36) {
        return effects.check(checkDoubleDollarClose, closeDouble, (c) => {
          ensureData()
          effects.consume(c)
          innerText += '$'
          return doubleBody
        })(code)
      }
      ensureData()
      effects.consume(code)
      innerText += String.fromCharCode(code)
      return doubleBody
    }

    function closeDouble(code: Code): State | undefined {
      if (!innerText.trim()) return nok(code)
      closeData()
      effects.exit('sciDisplayInline')
      effects.enter('sciMathSeq')
      effects.consume(code)
      return (nextCode) => {
        effects.consume(nextCode)
        effects.exit('sciMathSeq')
        return ok
      }
    }

    function singleBody(code: Code): State | undefined {
      if (code === null) return nok(code)
      // Backtick inline code spans cannot sit inside single-dollar math (`Pay $5, then run \`echo $HOME\`.`).
      if (code === 96) return nok(code)
      if (isEol(code)) {
        closeData()
        effects.enter('lineEnding')
        effects.consume(code)
        effects.exit('lineEnding')
        innerText += '\n'
        lastCode = code
        return singleBody
      }
      if (code === 92) {
        ensureData()
        effects.consume(code)
        innerText += '\\'
        lastCode = code
        return (nextCode) => {
          if (nextCode === null) return nok(nextCode)
          // Preserve escaped `\\` and `\$` inside math (`$\text{Cost: \$5}$`).
          if (nextCode === 92 || nextCode === 36) {
            effects.consume(nextCode)
            innerText += String.fromCharCode(nextCode)
            lastCode = nextCode
            return singleBody
          }
          return singleBody(nextCode)
        }
      }
      if (code === 36) {
        // Validate against the VERY FIRST unescaped `$` — never skip past `$` to pair later.
        if (!innerText.length) return nok(code)
        // Pandoc rule 2: closing `$` cannot immediately follow whitespace.
        if (lastCode === null || isSpace(lastCode) || isEol(lastCode)) return nok(code)
        // Guard currency followed by emphasis/parenthesized/quoted math (`Price $5 **$x$**`, `Costs $500 ($x$)`).
        if (/\s(?:[([{"'\u201c\u2018]|[*_~]{1,2})$/.test(innerText)) return nok(code)
        // Guard currency paired with `$` inside URLs or Markdown link destinations (`Price $2, see [data](...)`).
        if (/https?:\/\/|mailto:|\]\([^)]*$/i.test(innerText)) return nok(code)
        closeData()
        effects.exit('sciInlineMath')
        effects.enter('sciMathSeq')
        effects.consume(code)
        effects.exit('sciMathSeq')
        return afterSingleClose
      }
      ensureData()
      effects.consume(code)
      innerText += String.fromCharCode(code)
      lastCode = code
      return singleBody
    }

    function afterSingleClose(code: Code): State | undefined {
      // Closing `$` cannot precede `$`, ASCII digit (`$5-$10`, `$5 to $10`), `{` (`$HOME/${FOO}`),
      // or an identifier after path separator (`$HOME/$FOO`).
      if (code === 36 || isDigit(code) || code === 123) return nok(code)
      if ((lastCode === 47 || lastCode === 92) && isAsciiWord(code)) return nok(code)
      return ok(code)
    }
  },
}

const dollarFlowConstruct = makeDisplayFlowConstruct('dollar')
const bracketFlowConstruct = makeDisplayFlowConstruct('bracket')

function enterMathNode(display: boolean) {
  return function (this: FromMarkdownContext, token: MicromarkToken) {
    this.enter(
      {
        type: display ? 'math' : 'inlineMath',
        value: '',
        data: {
          hName: display ? 'span' : 'code',
          hProperties: {
            className: ['language-math', display ? 'math-display' : 'math-inline'],
          },
          hChildren: [],
        },
      },
      token,
    )
    this.buffer()
  }
}

function exitMathNode(this: FromMarkdownContext, token: MicromarkToken) {
  const value = this.resume().trim()
  const node = this.stack[this.stack.length - 1]
  this.exit(token)
  node.value = value
  node.data?.hChildren?.push({ type: 'text', value })
}

function exitMathData(this: FromMarkdownContext, token: MicromarkToken) {
  this.config.enter.data.call(this, token)
  this.config.exit.data.call(this, token)
}

/**
 * CommonMark-native remark plugin supporting `$...$`, `$$...$$`, `\(...\)`, and `\[...\]`
 * with full Pandoc/currency safety and zero string-level pre-parse mutation.
 */
export function remarkScientificMath(this: UnifiedProcessorLike): void {
  const data = this.data() as Record<string, unknown>
  const micromarkExtensions =
    (data.micromarkExtensions as Array<Record<string, unknown>> | undefined) ??
    (data.micromarkExtensions = [] as Array<Record<string, unknown>>)
  const fromMarkdownExtensions =
    (data.fromMarkdownExtensions as Array<Record<string, unknown>> | undefined) ??
    (data.fromMarkdownExtensions = [] as Array<Record<string, unknown>>)

  micromarkExtensions.push({
    flow: {
      36: dollarFlowConstruct,
      92: bracketFlowConstruct,
    },
    text: {
      36: dollarTextConstruct,
      92: latexTextConstruct,
    },
  })

  fromMarkdownExtensions.push({
    enter: {
      sciDisplayFlow: enterMathNode(true),
      sciDisplayInline: enterMathNode(true),
      sciInlineMath: enterMathNode(false),
    },
    exit: {
      sciDisplayFlow: exitMathNode,
      sciDisplayInline: exitMathNode,
      sciInlineMath: exitMathNode,
      sciMathData: exitMathData,
    },
  })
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
