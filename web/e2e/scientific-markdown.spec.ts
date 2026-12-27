import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import * as esbuild from 'esbuild'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ReactMarkdown from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import { detectMermaidDiagramLabel, remarkScientificMath } from '../src/scientificMarkdown'
import type { Message } from '../src/types'

const headers = { 'X-Markov-Client': 'web' }
const thisDir = path.dirname(fileURLToPath(import.meta.url))
const scientificMarkdownPath = path.resolve(thisDir, '../src/scientificMarkdown.ts')

function renderMarkdownSsr(markdown: string): string {
  return renderToStaticMarkup(
    React.createElement(
      ReactMarkdown,
      {
        skipHtml: true,
        remarkPlugins: [remarkGfm, remarkScientificMath],
        rehypePlugins: [
          [
            rehypeKatex,
            {
              strict: 'ignore',
              throwOnError: false,
              trust: false,
              maxExpand: 200,
              maxSize: 10,
              errorColor: '#9e2a18',
            },
          ],
        ],
      },
      markdown,
    ),
  )
}

function countMatches(haystack: string, pattern: RegExp): number {
  return (haystack.match(pattern) ?? []).length
}

async function enterDemo(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

async function createIsolatedWorkspace(page: Page, name: string) {
  const projects = await (await page.request.get('/v1/projects')).json()
  const tenant = projects[0].tenant_id
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: tenant, name },
    })
  ).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: `${name} exploration`,
        goal: 'Verify scientific Markdown: Mermaid diagrams, bundled KaTeX math, copyable code blocks, and XSS safety.',
      },
    })
  ).json()
  return { project, workspace }
}

async function postMessage(
  page: Page,
  workspaceId: string,
  body: string,
  keySuffix = Math.random().toString(36).slice(2),
  parentMessageId?: string,
) {
  const res = await page.request.post(`/v1/workspaces/${workspaceId}/messages`, {
    headers: { ...headers, 'Idempotency-Key': `scimd-${keySuffix}-${Date.now()}` },
    data: {
      body,
      ...(parentMessageId ? { parent_message_id: parentMessageId } : {}),
    },
  })
  expect(res.status()).toBe(201)
  return (await res.json()) as Message
}

test('remarkScientificMath handles CommonMark code, links, containers, currency, shell vars, and adjacent math delimiters', () => {
  // 1. Adjacent & digit-prefixed LaTeX inline delimiters.
  const adjacentHtml = renderMarkdownSsr('\\(x\\)\\(y\\)')
  expect(countMatches(adjacentHtml, /class="katex"/g)).toBe(2)

  const digitLatexHtml = renderMarkdownSsr('2\\(x+1\\)')
  expect(countMatches(digitLatexHtml, /class="katex"/g)).toBe(1)
  expect(digitLatexHtml).toContain('<p>2<span class="katex">')

  // 2. CommonMark 4-space indented code, list-prefixed tilde fences with blank lines,
  //    literal `> ``` ` inside fenced code, and inline code spans stay 100% untouched (B2).
  const codeCases = [
    '    echo "\\(x\\)"',
    '    echo "$5 to $10"',
    '- ~~~sh\n  echo "\\(x\\)"\n\n  echo "$5 to $10"\n  ~~~',
    '```md\n> ```\n\\(x\\)\n```',
    'Use `\\[foo\\]` or ``\\(bar\\)`` and `$5 to $10` literally.',
    '```latex\n\\[E = mc^2\\]\n\\(\\alpha + \\beta\\)\ncosts $5 to $10\n```',
  ]
  for (const sample of codeCases) {
    const html = renderMarkdownSsr(sample)
    expect(html, `code sample must not produce katex: ${sample}`).not.toContain('class="katex"')
  }
  expect(renderMarkdownSsr('    echo "\\(x\\)"')).toContain('<pre><code>echo &quot;\\(x\\)&quot;')

  // 3. Escaped backslashes stay verbatim.
  const escapedHtml = renderMarkdownSsr('Literal \\\\(not math\\\\) and \\\\[also not math\\\\].')
  expect(escapedHtml).not.toContain('class="katex"')
  expect(escapedHtml).toContain('\\(not math\\)')

  // 4. Currency prose, shell variables, escaped dollars, inline code, emphasis, and links (B3).
  const zeroMathCases = [
    'Plan costs $5 to $10 per seat.',
    'Migration costs $100 and saves $50 per month.',
    'Budget is $5-$10 or $100 total.',
    'European range 10$–20$ stays plain text.',
    'Pay $5, then run `echo $HOME`.',
    'Pay $5 and \\$10.',
    '$HOME/${FOO}',
    '$HOME/$FOO',
    'Price $2, see [data](https://example.org/?$select=name)',
    '[doc](https://example.org/$$x$$)',
    'See https://example.org/$$x$$ now.',
  ]
  for (const sample of zeroMathCases) {
    const html = renderMarkdownSsr(sample)
    expect(html, `prose/url sample must not produce katex: ${sample}`).not.toContain(
      'class="katex"',
    )
  }
  expect(renderMarkdownSsr('Pay $5, then run `echo $HOME`.')).toContain('<code>echo $HOME</code>')
  expect(renderMarkdownSsr('Pay $5 and \\$10.')).toContain('Pay $5 and $10.')
  expect(renderMarkdownSsr('Price $2, see [data](https://example.org/?$select=name)')).toContain(
    'href="https://example.org/?$select=name"',
  )
  expect(renderMarkdownSsr('[doc](https://example.org/$$x$$)')).toContain(
    'href="https://example.org/$$x$$"',
  )

  // Currency next to bold/parenthesized inline math preserves currency AND renders math!
  const boldMathHtml = renderMarkdownSsr('Price $5 **$x$**')
  expect(countMatches(boldMathHtml, /class="katex"/g)).toBe(1)
  expect(boldMathHtml).toContain('Price $5 <strong><span class="katex">')

  const parenMathHtml = renderMarkdownSsr('Costs $500 ($x + y$) in total.')
  expect(countMatches(parenMathHtml, /class="katex"/g)).toBe(1)
  expect(parenMathHtml).toContain('Costs $500 (<span class="katex">')

  // Escaped `\$` INSIDE math renders cleanly without ending the math span prematurely!
  const escapedDollarInMath = renderMarkdownSsr('$\\text{Cost: \\$5}$')
  expect(countMatches(escapedDollarInMath, /class="katex"/g)).toBe(1)
  expect(escapedDollarInMath).toContain('\\text{Cost: \\$5}')

  // 5. Container preservation: lists, blockquotes (including `>0`!), and GFM tables (B4).
  const listDollar = renderMarkdownSsr('- $$x+1$$')
  expect(listDollar).toContain('<ul>')
  expect(listDollar).toContain('<li><span class="katex-display">')

  const listBracket = renderMarkdownSsr('- \\[x+1\\]')
  expect(listBracket).toContain('<ul>')
  expect(listBracket).toContain('<li><span class="katex-display">')

  const quoteDollar = renderMarkdownSsr('> Result: $$x+1$$. Next.')
  expect(countMatches(quoteDollar, /<blockquote>/g)).toBe(1)
  expect(quoteDollar).toContain('katex-display')
  expect(quoteDollar).toContain('. Next.</p>\n</blockquote>')

  const quoteBracket = renderMarkdownSsr('> Result: \\[x+1\\]. Next.')
  expect(countMatches(quoteBracket, /<blockquote>/g)).toBe(1)
  expect(quoteBracket).toContain('katex-display')
  expect(quoteBracket).toContain('. Next.</p>\n</blockquote>')

  const quoteGtZeroDollar = renderMarkdownSsr('> $$>0$$')
  expect(countMatches(quoteGtZeroDollar, /<blockquote>/g)).toBe(1)
  expect(quoteGtZeroDollar).toContain('<annotation encoding="application/x-tex">&gt;0</annotation>')

  const quoteGtZeroBracket = renderMarkdownSsr('> \\[>0\\]')
  expect(countMatches(quoteGtZeroBracket, /<blockquote>/g)).toBe(1)
  expect(quoteGtZeroBracket).toContain(
    '<annotation encoding="application/x-tex">&gt;0</annotation>',
  )

  const tableMath = renderMarkdownSsr(
    '| Metric | Formula |\n| --- | --- |\n| A | $$x+1$$ |\n| B | \\[y+2\\] |\n| C | $z$ |',
  )
  expect(countMatches(tableMath, /<table>/g)).toBe(1)
  expect(countMatches(tableMath, /class="katex"/g)).toBe(3)
  expect(countMatches(tableMath, /katex-display/g)).toBe(2)

  // Multiline aligned display math with `\\[4pt]` row break preserves `\\`.
  const aligned = renderMarkdownSsr(
    '\\[\n\\begin{aligned}\na &= b \\\\[4pt]\nc &= d\n\\end{aligned}\n\\]',
  )
  expect(countMatches(aligned, /katex-display/g)).toBe(1)
  expect(aligned).toContain('\\\\[4pt]')

  // Genuine scientific math samples all render cleanly.
  for (const sample of [
    '$E = mc^2$',
    '$\\alpha + \\beta$',
    '$O(n \\log n)$',
    '$x_i \\in \\mathbb{R}^d$',
    '$x + y$',
    '$O(n)$',
    '$a_1, a_2$',
    '$\\sum_{i=1}^n x_i$',
    '$$\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}$$',
    'Costs $5 to $10, with complexity $O(n \\log n)$.',
  ]) {
    expect(renderMarkdownSsr(sample), `math sample must render katex: ${sample}`).toContain(
      'class="katex"',
    )
  }

  // Diagram type detector handles frontmatter/comments and common diagram types.
  expect(detectMermaidDiagramLabel('flowchart LR\n  A --> B')).toBe('flowchart')
  expect(detectMermaidDiagramLabel('%% comment\nsequenceDiagram\n  A->>B: hi')).toBe('sequence')
  expect(detectMermaidDiagramLabel('stateDiagram-v2\n  [*] --> Active')).toBe('state')
  expect(detectMermaidDiagramLabel('gantt\n  title Plan')).toBe('gantt')
})

test('sanitizeMermaidSvg strips dangerous elements, event handlers, and unsafe URLs using real browser DOMParser', async ({
  page,
}) => {
  const built = await esbuild.build({
    entryPoints: [scientificMarkdownPath],
    bundle: true,
    write: false,
    format: 'iife',
    globalName: 'ScientificMarkdown',
    platform: 'browser',
  })
  const bundleCode = built.outputFiles[0].text

  await page.setContent('<!doctype html><html><body></body></html>')
  await page.addScriptTag({ content: bundleCode })

  const results = await page.evaluate(() => {
    const mod = (
      window as unknown as {
        ScientificMarkdown: { sanitizeMermaidSvg: (svg: string, label?: string) => string }
      }
    ).ScientificMarkdown

    const maliciousSvg = [
      '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" role="img" width="320" height="120" onload="window.__xss=1">',
      '  <style>@import url("https://evil.example/a.css"); .node { fill: #eef4f0; background: url(https://evil.example/p.png); marker-end: url(#arrow); }</style>',
      '  <script>window.__xss=2</script>',
      '  <foreignObject width="100" height="40"><div xmlns="http://www.w3.org/1999/xhtml"><img src="x" onerror="window.__xss=3"/></div></foreignObject>',
      '  <iframe src="https://evil.example"/>',
      '  <object data="https://evil.example"/>',
      '  <embed src="https://evil.example"/>',
      '  <audio src="x"/><video src="x"/>',
      '  <set attributeName="href" to="javascript:alert(1)"/>',
      '  <g onclick="window.__xss=4">',
      '    <rect x="10" y="10" width="120" height="50" fill="#eef4f0" stroke="#2b4c3d" onmouseover="window.__xss=5"/>',
      '    <path d="M 130 35 L 200 35" stroke="#2b4c3d"/>',
      '    <text x="70" y="40">Safe Node</text>',
      '    <a href="javascript:alert(1)" xlink:href="vbscript:msgbox(1)"><text x="220" y="40">Bad Link</text></a>',
      '    <a href="java&#x09;script:alert(1)"><text x="220" y="60">Tab Link</text></a>',
      '    <a href="data:text/html,&lt;script&gt;alert(1)&lt;/script&gt;"><text x="220" y="80">Data Link</text></a>',
      '    <a href="https://example.org/docs"><text x="220" y="100">Good Link</text></a>',
      '  </g>',
      '</svg>',
    ].join('\n')

    const clean = mod.sanitizeMermaidSvg(maliciousSvg, 'Mermaid flowchart diagram')

    const rejectedNonSvg = (() => {
      try {
        mod.sanitizeMermaidSvg('<div>not svg</div>')
        return false
      } catch {
        return true
      }
    })()

    const rejectedMalformed = (() => {
      try {
        mod.sanitizeMermaidSvg('<svg><rect></svg>')
        return false
      } catch {
        return true
      }
    })()

    return { clean, rejectedNonSvg, rejectedMalformed }
  })

  expect(results.rejectedNonSvg).toBe(true)
  expect(results.rejectedMalformed).toBe(true)

  const { clean } = results
  expect(clean).toContain('<rect')
  expect(clean).toContain('<path')
  expect(clean).toContain('Safe Node')
  expect(clean).toContain('viewBox="0 0 320 120"')
  expect(clean).toContain('aria-label="Mermaid flowchart diagram"')
  expect(clean).toContain('url(#arrow)')
  expect(clean).toContain('https://example.org/docs')
  expect(clean).toContain('rel="noopener noreferrer"')

  for (const forbidden of [
    '<script',
    '<foreignObject',
    '<foreignobject',
    '<iframe',
    '<object',
    '<embed',
    '<audio',
    '<video',
    '<set',
    'onload=',
    'onclick=',
    'onmouseover=',
    'onerror=',
    'javascript:',
    'vbscript:',
    'data:text/html',
    '@import',
    'evil.example',
  ]) {
    expect(clean.toLowerCase(), `sanitized SVG must not contain ${forbidden}`).not.toContain(
      forbidden.toLowerCase(),
    )
  }
})

test('Discussion and Markdown Artifact preview render Mermaid, KaTeX 0.16, copyable code blocks, degrade gracefully, block XSS, keep zero CSP violations, and pass mobile reflow + Axe WCAG 2.1 AA', async ({
  page,
  context,
}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])

  // Capture any browser CSP violations (verifies S2: non-inlined KaTeX_Size3-Regular.woff2).
  await page.addInitScript(() => {
    const violations: Array<{ directive: string; blockedURI: string }> = []
    ;(window as unknown as { __cspViolations?: typeof violations }).__cspViolations = violations
    document.addEventListener('securitypolicyviolation', (ev) => {
      violations.push({ directive: ev.violatedDirective, blockedURI: ev.blockedURI })
    })
  })

  const externalRequests: string[] = []
  const requestedPaths: string[] = []
  page.on('request', (req) => {
    const url = req.url()
    if (url.startsWith('data:') || url.startsWith('blob:') || url.startsWith('about:')) return
    const parsed = new URL(url)
    requestedPaths.push(parsed.pathname)
    if (parsed.hostname !== '127.0.0.1' && parsed.hostname !== 'localhost') {
      externalRequests.push(url)
    }
  })

  await enterDemo(page)
  const { workspace } = await createIsolatedWorkspace(page, 'Scientific Markdown E2E')

  const compactFlowSource = ['flowchart LR', '  A[Hi] --> B[Ok]'].join('\n')

  const wideFlowSource = [
    'flowchart LR',
    '  S1[Checkpoint c1] --> S2{Verify} --> S3[Analyze] --> S4[Review] --> S5[Decide] --> S6[Publish Evidence]',
  ].join('\n')

  const sequenceSource = [
    'sequenceDiagram',
    '  Human->>Agent: Freeze manifest',
    '  Agent-->>Human: Return evidence',
  ].join('\n')

  const invalidMermaidSource = ['flowchart LR', '  A --> --> --> ???'].join('\n')

  const xssMermaidSource = [
    'flowchart LR',
    '  A[Untrusted] --> B[Node]',
    '  click A "javascript:window.__xss=1" "attack"',
  ].join('\n')

  const pythonSnippet = [
    'def compute_energy(mass_kg: float, c_mps: float = 299_792_458.0) -> float:',
    '    # Raw LaTeX inside fenced code must stay untouched: \\[E = mc^2\\] and \\(x + 1\\)',
    '    return mass_kg * (c_mps ** 2)  # wide engineering comment to verify horizontal scroll inside mobile viewports without overflowing the page',
  ].join('\n')

  const compactFlowMsg = await postMessage(
    page,
    workspace.id,
    `Compact graph:\n\n\`\`\`mermaid\n${compactFlowSource}\n\`\`\``,
    'compact-flow',
  )
  const wideFlowMsg = await postMessage(
    page,
    workspace.id,
    `Architecture pipeline:\n\n\`\`\`mermaid\n${wideFlowSource}\n\`\`\``,
    'wide-flow',
  )
  const sequenceMsg = await postMessage(
    page,
    workspace.id,
    `Protocol handshake:\n\n\`\`\`mermaid\n${sequenceSource}\n\`\`\``,
    'sequence',
  )
  const invalidMermaidMsg = await postMessage(
    page,
    workspace.id,
    `Broken diagram test:\n\n\`\`\`mermaid\n${invalidMermaidSource}\n\`\`\``,
    'invalid-mermaid',
  )
  const xssMsg = await postMessage(
    page,
    workspace.id,
    [
      'XSS check:',
      '<script>window.__xss="script"</script>',
      '<img src="x" onerror="window.__xss=\'img\'" />',
      '<div onclick="window.__xss=\'div\'">raw</div>',
      'Math link: $\\href{javascript:alert(1)}{x}$',
      '',
      '```mermaid',
      xssMermaidSource,
      '```',
    ].join('\n'),
    'xss',
  )
  const mathMsg = await postMessage(
    page,
    workspace.id,
    [
      'Inline energy $E = mc^2$, LLM inline \\(\\alpha + \\beta = \\gamma\\), adjacent \\(x\\)\\(y\\), and $2\\(x+1\\)$ check: 2\\(x+1\\).',
      '',
      'KaTeX 0.16 metrics check: $10^{-6}$, $\\overline{X}$, $\\underline{x}$, and $\\bigg(x\\bigg)$.',
      '',
      'Wide inline path: $\\texttt{analysis\\_2026\\_temperature\\_observations\\_station\\_database.csv}$ and $x_i^2$.',
      '',
      '$$\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}$$',
      '',
      '\\[\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}\\]',
      '',
      '$$\\mathcal{L}(\\theta) = \\sum_{i=1}^{N} \\left\\| f_{\\theta}(x_i) - y_i \\right\\|_2^2 + \\lambda_1 \\|\\theta\\|_1 + \\lambda_2 \\|\\theta\\|_2^2 + \\gamma \\int_{\\Omega} |\\nabla u(x)|^2 \\, dx$$',
    ].join('\n'),
    'math',
  )
  const currencyMsg = await postMessage(
    page,
    workspace.id,
    'Plain currency stays text: it costs $5 to $10, Pay $5 and \\$10., $HOME/${FOO}, and Price $5 **$x$**.',
    'currency',
  )
  const malformedMathMsg = await postMessage(
    page,
    workspace.id,
    'Malformed TeX degrades safely: $\\frac{1}{$',
    'malformed-math',
  )
  const codeMsg = await postMessage(
    page,
    workspace.id,
    `Python implementation:\n\n\`\`\`python\n${pythonSnippet}\n\`\`\``,
    'code',
  )

  // Publish a checkpoint with a Markdown artifact containing Mermaid + KaTeX + code block.
  const artifactContent = [
    '# Scientific Note',
    '',
    'Inline \\(E = mc^2\\) and display:',
    '',
    '\\[\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}\\]',
    '',
    '```mermaid',
    wideFlowSource,
    '```',
    '',
    '```python',
    'print("artifact code")',
    '```',
  ].join('\n')

  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Scientific Markdown checkpoint',
        summary: 'Checkpoint verifying Mermaid and KaTeX in Markdown artifact previews.',
        files: [{ path: 'analysis.md', content: artifactContent }],
      },
    })
  ).json()
  const cp = await (
    await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
      headers: { ...headers, 'Idempotency-Key': `scimd-cp-${Date.now()}` },
      data: { manifest_sha256: draft.draft.manifest_sha256 },
    })
  ).json()
  const mdArtifact = cp.artifacts.find((a: { path: string }) => a.path === 'analysis.md')
  expect(mdArtifact).toBeTruthy()

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)

  const expandMessageIfClamped = async (msgId: string) => {
    const card = page.locator(`article.message[data-message-id="${msgId}"]`)
    await expect(card).toBeVisible()
    const showMore = card.locator('button.message-expand-btn')
    if ((await showMore.count()) > 0) {
      await showMore.click()
    }
    return card
  }

  // --- A. Mermaid inline natural width (S3) + flowchart/sequence + Source/Diagram + Copy + Download ---
  const compactCard = await expandMessageIfClamped(compactFlowMsg.id)
  const compactSvg = compactCard.locator('.mermaid-figure .mermaid-canvas svg')
  await expect(compactSvg).toBeVisible()
  const compactBox = await compactSvg.boundingBox()
  expect(compactBox).not.toBeNull()
  // Natural width of 2-node graph stays compact (not upscaled to ~920px container width).
  expect(compactBox!.width).toBeLessThan(500)

  const flowCard = await expandMessageIfClamped(wideFlowMsg.id)
  const flowFigure = flowCard.locator('.mermaid-figure')
  await expect(flowFigure.locator('.mermaid-canvas svg')).toBeVisible()
  await expect(flowFigure.locator('.mermaid-canvas svg')).toContainText(/Checkpoint\s*c1/)
  await expect(flowFigure.locator('.mermaid-canvas svg')).toContainText(/Publish\s*Evidence/)
  await expect(flowFigure.locator('.mermaid-canvas svg foreignObject')).toHaveCount(0)

  const seqCard = await expandMessageIfClamped(sequenceMsg.id)
  const seqFigure = seqCard.locator('.mermaid-figure')
  await expect(seqFigure.locator('.mermaid-canvas svg')).toBeVisible()
  await expect(seqFigure.locator('.mermaid-canvas svg')).toContainText('Freeze manifest')
  await expect(seqFigure.locator('.mermaid-canvas svg')).toContainText('Return evidence')

  // Source / Diagram segmented toggle.
  const diagramBtn = flowFigure.getByRole('button', { name: 'Diagram', exact: true })
  const sourceBtn = flowFigure.getByRole('button', { name: 'Source', exact: true })
  await expect(diagramBtn).toHaveAttribute('aria-pressed', 'true')
  await expect(sourceBtn).toHaveAttribute('aria-pressed', 'false')
  await sourceBtn.click()
  await expect(sourceBtn).toHaveAttribute('aria-pressed', 'true')
  await expect(flowFigure.locator('pre.mermaid-source')).toBeVisible()
  await expect(flowFigure.locator('pre.mermaid-source')).toContainText('flowchart LR')
  await expect(flowFigure.locator('.mermaid-canvas svg')).toHaveCount(0)
  await diagramBtn.click()
  await expect(diagramBtn).toHaveAttribute('aria-pressed', 'true')
  await expect(flowFigure.locator('.mermaid-canvas svg')).toBeVisible()

  // Copy code button copies exact Mermaid source and displays "Copied".
  const copyMermaidBtn = flowFigure.locator('.copy-button')
  await expect(copyMermaidBtn).toHaveText('Copy code')
  await copyMermaidBtn.click()
  await expect(copyMermaidBtn).toHaveText('Copied')
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(wideFlowSource)

  // Download SVG triggers a real sanitized `diagram.svg` download.
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    flowFigure.getByRole('button', { name: 'Download SVG', exact: true }).click(),
  ])
  expect(download.suggestedFilename()).toBe('diagram.svg')
  const downloadedPath = await download.path()
  expect(downloadedPath).toBeTruthy()
  const downloadedSvg = await fs.readFile(downloadedPath!, 'utf8')
  expect(downloadedSvg).toContain('<svg')
  expect(downloadedSvg).toContain('Checkpoint c1')

  // --- B. Expand modal: monotonic zoom baseline (S3), zero duplicate SVG IDs (S6), focus restore (S1) ---
  const expandBtn = flowFigure.getByRole('button', { name: 'Expand', exact: true })
  await expandBtn.click()
  const modal = page.getByRole('dialog', { name: 'Mermaid diagram' })
  await expect(modal).toBeVisible()
  await expect(modal.locator('.mermaid-modal-stage svg')).toBeVisible()
  await expect(flowFigure.locator('.mermaid-expanded-placeholder')).toBeVisible()
  await expect(flowFigure.locator('.mermaid-canvas svg')).toHaveCount(0)

  // Verify zero duplicate IDs in the DOM while the modal is open (S6).
  const duplicateSvgIds = await page.evaluate(() => {
    const ids = Array.from(document.querySelectorAll('[id^="markov-mermaid-"]')).map((el) => el.id)
    return ids.length - new Set(ids).size
  })
  expect(duplicateSvgIds).toBe(0)

  // Monotonic zoom checks against a single Fit baseline (S3): − ALWAYS shrinks, + ALWAYS grows!
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('Fit (100%)')
  const zoomInBtn = modal.getByRole('button', { name: 'Zoom in', exact: true })
  const zoomOutBtn = modal.getByRole('button', { name: 'Zoom out', exact: true })
  const fitBtn = modal.getByRole('button', { name: 'Fit', exact: true })
  await expect(fitBtn).toBeDisabled()

  const modalSvg = modal.locator('.mermaid-modal-stage svg')
  const wFit = (await modalSvg.boundingBox())!.width
  await zoomOutBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('75%')
  const w75 = (await modalSvg.boundingBox())!.width
  expect(w75).toBeLessThan(wFit - 10)

  await zoomOutBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('50%')
  const w50 = (await modalSvg.boundingBox())!.width
  expect(w50).toBeLessThan(w75 - 10)
  await expect(zoomOutBtn).toBeDisabled()

  await zoomInBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('75%')
  await zoomInBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('100%')
  await zoomInBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('125%')
  const w125 = (await modalSvg.boundingBox())!.width
  expect(w125).toBeGreaterThan(wFit + 10)

  await fitBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('Fit (100%)')

  const modalAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    modalAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  await page.keyboard.press('Escape')
  await expect(modal).toHaveCount(0)
  await expect(expandBtn).toBeFocused()

  // --- C. Invalid Mermaid syntax degrades gracefully without stray DOM nodes ---
  const invalidCard = await expandMessageIfClamped(invalidMermaidMsg.id)
  const invalidFigure = invalidCard.locator('.mermaid-figure')
  await expect(invalidFigure.locator('.mermaid-warning')).toBeVisible()
  await expect(invalidFigure.locator('.mermaid-warning')).toContainText(
    'Could not render Mermaid diagram — showing source',
  )
  await expect(invalidFigure.locator('pre.mermaid-source')).toContainText('A --> --> --> ???')
  await expect(invalidFigure.locator('.mermaid-canvas svg')).toHaveCount(0)
  await expect(invalidFigure.getByRole('button', { name: 'Expand', exact: true })).toBeDisabled()
  await expect(
    invalidFigure.getByRole('button', { name: 'Download SVG', exact: true }),
  ).toBeDisabled()
  const strayMermaidNodes = await page.evaluate(() =>
    Array.from(document.body.children)
      .filter((el) => /^d?markov-mermaid-/.test(el.id))
      .map((el) => el.id),
  )
  expect(strayMermaidNodes).toEqual([])

  // --- D. XSS defense across Markdown, Mermaid, and KaTeX ---
  const xssCard = await expandMessageIfClamped(xssMsg.id)
  await expect(xssCard.locator('.mermaid-canvas svg')).toBeVisible()
  const xssCheck = await page.evaluate(() => {
    const markdownRoots = Array.from(document.querySelectorAll('.markdown'))
    const dangerousTags = markdownRoots.flatMap((root) =>
      Array.from(root.querySelectorAll('script, foreignObject, iframe, object, embed, img')),
    )
    const jsLinks = markdownRoots.flatMap((root) =>
      Array.from(root.querySelectorAll('a[href]')).filter((a) =>
        (a.getAttribute('href') ?? '').trim().toLowerCase().startsWith('javascript:'),
      ),
    )
    const eventHandlerAttrs: string[] = []
    for (const root of markdownRoots) {
      for (const el of Array.from(root.querySelectorAll('*'))) {
        for (const attr of Array.from(el.attributes)) {
          if (attr.name.toLowerCase().startsWith('on')) {
            eventHandlerAttrs.push(`${el.tagName}:${attr.name}`)
          }
        }
      }
    }
    return {
      xssVar: (window as unknown as { __xss?: unknown }).__xss,
      dangerousTagCount: dangerousTags.length,
      jsLinkCount: jsLinks.length,
      eventHandlerAttrs,
    }
  })
  expect(xssCheck.xssVar).toBeUndefined()
  expect(xssCheck.dangerousTagCount).toBe(0)
  expect(xssCheck.jsLinkCount).toBe(0)
  expect(xssCheck.eventHandlerAttrs).toEqual([])

  // --- E. KaTeX 0.16 CSS/JS metrics verification (B1) + currency + malformed math ---
  const mathCard = await expandMessageIfClamped(mathMsg.id)
  await expect(mathCard.locator('.katex-display')).toHaveCount(3)

  const katexMetrics = await mathCard.evaluate((card) => {
    const katexEls = Array.from(card.querySelectorAll<HTMLElement>('.katex'))
    const tenPowEl = katexEls.find((el) => el.textContent?.includes('10−6'))
    const baseNum = tenPowEl?.querySelector<HTMLElement>('.mord')
    const supNum = tenPowEl?.querySelector<HTMLElement>('.msupsub .mord')
    const baseFontSize = baseNum ? Number.parseFloat(getComputedStyle(baseNum).fontSize) : 0
    const supFontSize = supNum ? Number.parseFloat(getComputedStyle(supNum).fontSize) : 0

    const overlineEl = card.querySelector<HTMLElement>('.overline-line')
    const underlineEl = card.querySelector<HTMLElement>('.underline-line')
    const overlineRect = overlineEl?.getBoundingClientRect()
    const underlineRect = underlineEl?.getBoundingClientRect()

    return {
      baseFontSize,
      supFontSize,
      overlineWidth: overlineRect?.width ?? 0,
      overlineHeight: overlineRect?.height ?? 0,
      underlineWidth: underlineRect?.width ?? 0,
      underlineHeight: underlineRect?.height ?? 0,
    }
  })
  // B1: superscript font size is genuinely scaled down (< 85% of base), and overline/underline bars are visible!
  expect(katexMetrics.baseFontSize).toBeGreaterThan(12)
  expect(katexMetrics.supFontSize).toBeGreaterThan(0)
  expect(katexMetrics.supFontSize).toBeLessThan(katexMetrics.baseFontSize * 0.85)
  expect(katexMetrics.overlineWidth).toBeGreaterThan(4)
  expect(katexMetrics.overlineHeight).toBeGreaterThan(0)
  expect(katexMetrics.underlineWidth).toBeGreaterThan(4)
  expect(katexMetrics.underlineHeight).toBeGreaterThan(0)

  const currencyCard = await expandMessageIfClamped(currencyMsg.id)
  // Only `**$x$**` renders as KaTeX; `$5 to $10`, `Pay $5 and $10.`, `$HOME/${FOO}` stay plain text.
  await expect(currencyCard.locator('.katex')).toHaveCount(1)
  await expect(currencyCard.locator('.markdown')).toContainText('it costs $5 to $10')
  await expect(currencyCard.locator('.markdown')).toContainText('Pay $5 and $10.')
  await expect(currencyCard.locator('.markdown')).toContainText('$HOME/${FOO}')

  const malformedCard = await expandMessageIfClamped(malformedMathMsg.id)
  await expect(malformedCard.locator('.katex-error')).toHaveCount(1)

  // --- F. Fenced code block header + Copy + plain HTTP execCommand fallback (B5) ---
  const codeCard = await expandMessageIfClamped(codeMsg.id)
  const codeBlock = codeCard.locator('.markdown-code-block')
  await expect(codeBlock.locator('.code-block-header .code-block-lang')).toHaveText('python')
  await expect(codeBlock.locator('.katex')).toHaveCount(0)
  const copyCodeBtn = codeBlock.locator('.code-block-header .copy-button')
  await expect(copyCodeBtn).toHaveText('Copy')
  await copyCodeBtn.click()
  await expect(copyCodeBtn).toHaveText('Copied')
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(pythonSnippet)

  // Verify B5 execCommand fallback when navigator.clipboard is unavailable (plain HTTP origin).
  await page.evaluate(() => {
    ;(window as unknown as { __execCopied?: string }).__execCopied = ''
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    const origExec = document.execCommand.bind(document)
    document.execCommand = ((cmd: string) => {
      if (cmd === 'copy') {
        const active = document.activeElement
        if (active instanceof HTMLTextAreaElement) {
          ;(window as unknown as { __execCopied?: string }).__execCopied = active.value
        }
        return true
      }
      return origExec(cmd)
    }) as typeof document.execCommand
  })
  const seqCopyBtn = seqFigure.locator('.copy-button')
  await seqCopyBtn.click()
  await expect(seqCopyBtn).toHaveText('Copied')
  expect(
    await page.evaluate(() => (window as unknown as { __execCopied?: string }).__execCopied),
  ).toBe(sequenceSource)

  // Desktop Axe WCAG 2.1 AA check.
  const desktopAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    desktopAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  // --- G. Mobile 390x844 & 320px reflow (including wide inline KaTeX S4!) + Axe WCAG 2.1 AA ---
  await page.setViewportSize({ width: 390, height: 844 })
  const overflow390 = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }))
  expect(overflow390.scrollWidth).toBeLessThanOrEqual(overflow390.innerWidth)

  const mobileAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    mobileAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  await page.setViewportSize({ width: 320, height: 640 })
  const overflow320 = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }))
  expect(overflow320.scrollWidth).toBeLessThanOrEqual(overflow320.innerWidth)

  // --- H. Markdown Artifact preview + Nested Dialog Escape isolation & focus restore (S1) ---
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.goto(`/explorations/${workspace.id}?artifact=${mdArtifact.id}`)
  const artifactDialog = page.getByRole('dialog', { name: 'analysis.md' })
  await expect(artifactDialog).toBeVisible()
  await expect(artifactDialog.locator('.artifact-preview .katex')).toHaveCount(2)
  await expect(artifactDialog.locator('.artifact-preview .katex-display')).toHaveCount(1)
  await expect(artifactDialog.locator('.artifact-preview .mermaid-canvas svg')).toBeVisible()
  await expect(artifactDialog.locator('.artifact-preview .code-block-lang')).toHaveText('python')

  const artifactExpandBtn = artifactDialog
    .locator('.artifact-preview .mermaid-figure')
    .getByRole('button', { name: 'Expand', exact: true })
  await artifactExpandBtn.click()
  const nestedMermaidModal = page.getByRole('dialog', { name: 'Mermaid diagram' })
  await expect(nestedMermaidModal).toBeVisible()

  // Press Escape: ONLY the nested Mermaid modal closes; parent Artifact dialog STAYS OPEN, focus returns to Expand!
  await page.keyboard.press('Escape')
  await expect(nestedMermaidModal).toHaveCount(0)
  await expect(artifactDialog).toBeVisible()
  await expect(artifactExpandBtn).toBeFocused()

  const artifactAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    artifactAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  // S2: Verify zero external CDN requests, local KaTeX WOFF2 fonts (including Size3!), and ZERO CSP violations!
  expect(externalRequests).toEqual([])
  expect(requestedPaths.some((p) => p.startsWith('/assets/KaTeX_') && p.endsWith('.woff2'))).toBe(
    true,
  )
  expect(
    requestedPaths.some(
      (p) => p.startsWith('/assets/KaTeX_Size3-Regular-') && p.endsWith('.woff2'),
    ),
  ).toBe(true)
  const cspViolations = await page.evaluate(
    () =>
      (window as unknown as { __cspViolations?: Array<{ directive: string; blockedURI: string }> })
        .__cspViolations ?? [],
  )
  expect(cspViolations).toEqual([])
})

test('depth-4 blockquote Mermaid toolbar stays within figure bounds at 320px, 5 concurrent blocks render cleanly, non-Mermaid pages skip Mermaid, and loader failure recovers on Retry', async ({
  page,
}) => {
  await enterDemo(page)

  // 1. Pages without Mermaid skip loading Mermaid chunks.
  const { workspace: plainWs } = await createIsolatedWorkspace(page, 'No-Mermaid Lazy Check')
  await postMessage(page, plainWs.id, 'Math-only note: $E = mc^2$ and `$5 to $10`.', 'plain-math')

  const plainAssets: string[] = []
  const onReq = (req: { url: () => string }) => {
    const url = req.url()
    if (url.includes('/assets/') && url.endsWith('.js')) {
      plainAssets.push(new URL(url).pathname)
    }
  }
  page.on('request', onReq)
  await page.goto(`/explorations/${plainWs.id}?tab=discussion`)
  await expect(page.locator('.markdown .katex')).toHaveCount(1)
  page.off('request', onReq)
  expect(plainAssets.some((p) => p.includes('flow-parser'))).toBe(false)

  // 2. S7: Transient Mermaid loader failure clears cached promise, shows Retry, and recovers cleanly!
  const { workspace: retryWs } = await createIsolatedWorkspace(page, 'Mermaid Loader Retry E2E')
  await postMessage(
    page,
    retryWs.id,
    '```mermaid\nflowchart LR\n  A[Start] --> B[Recovered]\n```',
    'retry-mermaid',
  )

  // Discover the built Mermaid core chunk referenced by Markdown-*.js via dist/assets on disk.
  const distAssetsDir = path.resolve(thisDir, '../dist/assets')
  const assetFiles = await fs.readdir(distAssetsDir)
  const markdownAsset = assetFiles.find((f) => /^Markdown-.*\.js$/.test(f))
  expect(markdownAsset).toBeTruthy()
  const markdownJs = await fs.readFile(path.join(distAssetsDir, markdownAsset!), 'utf8')
  const mermaidImportMatch = markdownJs.match(/import\("\.\/([^"]+\.js)"\)/)
  expect(mermaidImportMatch).toBeTruthy()
  const mermaidCoreAsset = mermaidImportMatch![1]

  let abortOnce = true
  await page.route(`**/assets/${mermaidCoreAsset}`, async (route) => {
    if (abortOnce) {
      abortOnce = false
      await route.abort('failed')
      return
    }
    await route.continue()
  })

  await page.goto(`/explorations/${retryWs.id}?tab=discussion`)
  const retryFigure = page.locator('.mermaid-figure')
  await expect(retryFigure.locator('.mermaid-warning')).toContainText(
    'Could not load Mermaid renderer — showing source',
  )
  const retryBtn = retryFigure.getByRole('button', { name: 'Retry', exact: true })
  await expect(retryBtn).toBeVisible()
  await retryBtn.click()
  await expect(retryFigure.locator('.mermaid-canvas svg')).toBeVisible()
  await expect(retryFigure.locator('.mermaid-canvas svg')).toContainText('Recovered')
  await page.unroute(`**/assets/${mermaidCoreAsset}`)

  // 3. 5 concurrent Mermaid blocks + S5 depth-4 blockquote toolbar containment at 320px!
  const { workspace: multiWs } = await createIsolatedWorkspace(
    page,
    'Concurrent & Narrow Mermaid E2E',
  )
  for (let i = 1; i <= 5; i += 1) {
    await postMessage(
      page,
      multiWs.id,
      `Diagram #${i}:\n\n\`\`\`mermaid\nflowchart LR\n  S${i}[Stage ${i}] --> E${i}[Done ${i}]\n\`\`\``,
      `multi-${i}`,
    )
  }

  let parentId: string | undefined
  let depth4Id = ''
  for (let depth = 0; depth <= 4; depth += 1) {
    const body =
      depth === 4
        ? [
            '> Quoted narrow architecture diagram:',
            '> ```mermaid',
            '> flowchart LR',
            '>   X[In] --> Y[Out]',
            '> ```',
          ].join('\n')
        : `Depth ${depth} discussion turn`
    const msg = await postMessage(page, multiWs.id, body, `d4-${depth}`, parentId)
    if (depth === 4) depth4Id = msg.id
    parentId = msg.id
  }

  await page.goto(`/explorations/${multiWs.id}?tab=discussion`)
  await expect(page.locator('.mermaid-figure .mermaid-canvas svg')).toHaveCount(6)

  // S5: At 320px inside a depth-4 blockquote, every toolbar button stays strictly inside figure bounds.
  await page.setViewportSize({ width: 320, height: 640 })
  const depth4Card = page.locator(`article.message[data-message-id="${depth4Id}"]`)
  const depth4Expand = depth4Card.locator('button.message-expand-btn')
  if ((await depth4Expand.count()) > 0) await depth4Expand.click()

  const narrowFigure = depth4Card.locator('.mermaid-figure')
  await expect(narrowFigure.locator('.mermaid-canvas svg')).toBeVisible()

  const boundsCheck = await narrowFigure.evaluate((fig) => {
    const figRect = fig.getBoundingClientRect()
    const buttons = Array.from(fig.querySelectorAll<HTMLButtonElement>('.mermaid-toolbar button'))
    const violations = buttons
      .map((btn) => {
        const r = btn.getBoundingClientRect()
        return { text: btn.textContent?.trim(), right: r.right, figRight: figRect.right }
      })
      .filter((item) => item.right > item.figRight + 0.5)
    return {
      buttonCount: buttons.length,
      violations,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }
  })
  expect(boundsCheck.buttonCount).toBeGreaterThanOrEqual(5)
  expect(boundsCheck.violations).toEqual([])
  expect(boundsCheck.scrollWidth).toBeLessThanOrEqual(boundsCheck.innerWidth)
})
