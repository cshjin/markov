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
import remarkMath from 'remark-math'
import {
  detectMermaidDiagramLabel,
  escapeCurrencyDollars,
  normalizeLatexDelimiters,
  prepareScientificMarkdown,
} from '../src/scientificMarkdown'
import type { Message } from '../src/types'

const headers = { 'X-Markov-Client': 'web' }
const thisDir = path.dirname(fileURLToPath(import.meta.url))
const scientificMarkdownPath = path.resolve(thisDir, '../src/scientificMarkdown.ts')

function renderMarkdownSsr(markdown: string): string {
  const prepared = prepareScientificMarkdown(markdown)
  return renderToStaticMarkup(
    React.createElement(
      ReactMarkdown,
      {
        skipHtml: true,
        remarkPlugins: [remarkGfm, remarkMath],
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
      prepared,
    ),
  )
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
) {
  const res = await page.request.post(`/v1/workspaces/${workspaceId}/messages`, {
    headers: { ...headers, 'Idempotency-Key': `scimd-${keySuffix}-${Date.now()}` },
    data: { body },
  })
  expect(res.status()).toBe(201)
  return (await res.json()) as Message
}

test('normalizeLatexDelimiters and currency safety convert LLM math delimiters without touching code or currency prose', () => {
  // Inline \(...\) trims inner whitespace and handles wrapped single-paragraph equations.
  expect(
    normalizeLatexDelimiters('Given \\( x + 1 \\) and \\(\\alpha + \\beta = \\gamma\\).'),
  ).toBe('Given $x + 1$ and $\\alpha + \\beta = \\gamma$.')
  expect(normalizeLatexDelimiters('Wrapped \\(\\alpha +\n  \\beta\\) works.')).toBe(
    'Wrapped $\\alpha + \\beta$ works.',
  )

  // Single-line and multiline \[...\] normalize to display $$ blocks, preserving LaTeX `\\` row breaks.
  expect(
    normalizeLatexDelimiters(
      'Law: \\[\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}\\]',
    ),
  ).toBe('Law: \n$$\n\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}\n$$\n')

  const aligned =
    'Before\n\\[\n\\begin{aligned}\na &= b \\\\[4pt]\nc &= d\n\\end{aligned}\n\\]\nAfter'
  expect(normalizeLatexDelimiters(aligned)).toBe(
    'Before\n\n$$\n\\begin{aligned}\na &= b \\\\[4pt]\nc &= d\n\\end{aligned}\n$$\n\nAfter',
  )

  // Single-line $$...$$ normalizes to flow display block so remark-math emits `.katex-display`.
  expect(
    normalizeLatexDelimiters('$$\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}$$'),
  ).toBe('\n$$\n\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}\n$$\n')

  // Fenced code blocks (``` and ~~~, variable length and indent) stay 100% verbatim.
  const fencedSamples = [
    '```latex\n\\[E = mc^2\\]\n\\(\\alpha + \\beta\\)\ncosts $5 to $10\n```',
    '  ~~~python\n  expr = r"\\(x + y\\) and \\[a = b\\]"\n  price = "$5 to $10"\n  ~~~',
    '````markdown\n```latex\n\\[inner\\]\n```\n````',
  ]
  for (const sample of fencedSamples) {
    expect(normalizeLatexDelimiters(sample)).toBe(sample)
    expect(escapeCurrencyDollars(sample)).toBe(sample)
  }

  // Inline code spans (single and double backticks) stay 100% verbatim.
  const inlineCode = 'Use `\\[foo\\]` or ``\\(bar\\)`` and `$5 to $10` literally.'
  expect(normalizeLatexDelimiters(inlineCode)).toBe(inlineCode)
  expect(escapeCurrencyDollars(inlineCode)).toBe(inlineCode)

  // Escaped backslashes stay verbatim (`\\(` and `\\[`).
  const escaped = 'Literal \\\\(not math\\\\) and \\\\[also not math\\\\].'
  expect(normalizeLatexDelimiters(escaped)).toBe(escaped)

  // Currency prose is NEVER corrupted by normalizeLatexDelimiters, and renders as plain text (zero `.katex`).
  const currencySamples = [
    'Plan costs $5 to $10 per seat.',
    'Migration costs $100 and saves $50 per month.',
    'Budget is $5-$10 or $100 total.',
    'European range 10$–20$ stays plain text.',
    'Shell variables $HOME and $PATH stay plain text.',
  ]
  for (const prose of currencySamples) {
    expect(normalizeLatexDelimiters(prose)).toBe(prose)
    const html = renderMarkdownSsr(prose)
    expect(html, `currency sample should not produce katex: ${prose}`).not.toContain(
      'class="katex"',
    )
    expect(html).toContain('$')
  }

  // Genuine single-dollar math renders crisply, even alongside currency in the same paragraph!
  const mathSamples = [
    '$E = mc^2$',
    '$\\alpha + \\beta$',
    '$O(n \\log n)$',
    '$x_i \\in \\mathbb{R}^d$',
    '$x + y$',
    '$O(n)$',
    '$a_1, a_2$',
    '$\\sum_{i=1}^n x_i$',
    'Budget is $500 and error is $x + y$.',
    'Costs $500 ($x + y$) in total.',
    'Costs $5 to $10, with complexity $O(n \\log n)$.',
  ]
  for (const sample of mathSamples) {
    const html = renderMarkdownSsr(sample)
    expect(html, `math sample should produce katex: ${sample}`).toContain('class="katex"')
  }
  expect(renderMarkdownSsr('Costs $500 ($x + y$) in total.')).toContain('Costs $500 (')
  expect(renderMarkdownSsr('Costs $5 to $10, with complexity $O(n \\log n)$.')).toContain(
    'Costs $5 to $10, with complexity',
  )

  // Diagram type detector handles frontmatter/comments and common diagram types.
  expect(detectMermaidDiagramLabel('flowchart LR\n  A --> B')).toBe('flowchart')
  expect(detectMermaidDiagramLabel('%% comment\nsequenceDiagram\n  A->>B: hi')).toBe('sequence')
  expect(detectMermaidDiagramLabel('stateDiagram-v2\n  [*] --> Active')).toBe('state')
  expect(detectMermaidDiagramLabel('gantt\n  title Plan')).toBe('gantt')
})

test('sanitizeMermaidSvg strips dangerous elements, event handlers, and unsafe URLs using real browser DOMParser', async ({
  page,
}) => {
  // Compile the real src/scientificMarkdown.ts module with esbuild and run it in Chromium.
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

  // Every dangerous tag, event handler, and unsafe URL is completely stripped.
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

test('Discussion and Markdown Artifact preview render Mermaid, KaTeX, copyable code blocks, degrade gracefully, block XSS, use zero CDNs, and pass mobile reflow + Axe WCAG 2.1 AA', async ({
  page,
  context,
}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])

  // Track every network request to guarantee ZERO external CDN traffic.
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

  const flowchartSource = [
    'flowchart LR',
    '  A[Checkpoint c1] --> B{Verify}',
    '  B -->|Pass| C[Publish Evidence]',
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

  // 1. Post messages covering Mermaid (flowchart + sequence + invalid + XSS), KaTeX ($, $$, \(...\), \[...\], currency, malformed), and fenced code.
  const flowchartMsg = await postMessage(
    page,
    workspace.id,
    `Architecture flow:\n\n\`\`\`mermaid\n${flowchartSource}\n\`\`\``,
    'flowchart',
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
      'Inline energy $E = mc^2$ and LLM inline \\(\\alpha + \\beta = \\gamma\\).',
      '',
      '$$\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}$$',
      '',
      '\\[\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}\\]',
      '',
      'Wide display equation for mobile horizontal scroll:',
      '',
      '$$\\mathcal{L}(\\theta) = \\sum_{i=1}^{N} \\left\\| f_{\\theta}(x_i) - y_i \\right\\|_2^2 + \\lambda_1 \\|\\theta\\|_1 + \\lambda_2 \\|\\theta\\|_2^2 + \\gamma \\int_{\\Omega} |\\nabla u(x)|^2 \\, dx$$',
    ].join('\n'),
    'math',
  )
  const currencyAndMalformedMsg = await postMessage(
    page,
    workspace.id,
    'Plain currency stays text: it costs $5 to $10 and saves $100 overall.',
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
    flowchartSource,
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

  // Navigate to Discussion.
  await page.goto(`/explorations/${workspace.id}?tab=discussion`)

  // Expand any clamped messages so every figure/equation/code block is fully interactive.
  const expandMessageIfClamped = async (msgId: string) => {
    const card = page.locator(`article.message[data-message-id="${msgId}"]`)
    await expect(card).toBeVisible()
    const showMore = card.locator('button.message-expand-btn')
    if ((await showMore.count()) > 0) {
      await showMore.click()
    }
    return card
  }

  // --- A. Mermaid flowchart & sequence diagram ---
  const flowCard = await expandMessageIfClamped(flowchartMsg.id)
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

  // Source / Diagram segmented toggle works cleanly.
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
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(flowchartSource)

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

  // Expand modal opens with zoom +, −, Reset controls, passes Axe, and closes on Escape.
  await flowFigure.getByRole('button', { name: 'Expand', exact: true }).click()
  const modal = page.getByRole('dialog', { name: 'Mermaid diagram' })
  await expect(modal).toBeVisible()
  await expect(modal.locator('.mermaid-modal-stage svg')).toBeVisible()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('100%')
  const zoomInBtn = modal.getByRole('button', { name: 'Zoom in', exact: true })
  const zoomOutBtn = modal.getByRole('button', { name: 'Zoom out', exact: true })
  const resetZoomBtn = modal.getByRole('button', { name: 'Reset', exact: true })
  await expect(resetZoomBtn).toBeDisabled()
  await zoomInBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('125%')
  await zoomInBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('150%')
  await zoomOutBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('125%')
  await resetZoomBtn.click()
  await expect(modal.locator('.mermaid-zoom-value')).toHaveText('100%')

  const modalAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    modalAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  await page.keyboard.press('Escape')
  await expect(modal).toHaveCount(0)

  // --- B. Invalid Mermaid syntax degrades gracefully without stray DOM nodes ---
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

  // --- C. XSS defense across Markdown, Mermaid, and KaTeX ---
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

  // --- D. LaTeX / KaTeX math + currency safety + malformed math resilience ---
  const mathCard = await expandMessageIfClamped(mathMsg.id)
  await expect(mathCard.locator('.katex')).toHaveCount(5)
  await expect(mathCard.locator('.katex-display')).toHaveCount(3)
  await expect(mathCard.locator('.markdown')).toContainText('E')
  await expect(mathCard.locator('.markdown')).toContainText('α')

  const currencyCard = await expandMessageIfClamped(currencyAndMalformedMsg.id)
  await expect(currencyCard.locator('.katex')).toHaveCount(0)
  await expect(currencyCard.locator('.markdown')).toContainText(
    'it costs $5 to $10 and saves $100 overall.',
  )

  const malformedCard = await expandMessageIfClamped(malformedMathMsg.id)
  await expect(malformedCard.locator('.katex-error')).toHaveCount(1)

  // --- E. Fenced code block header + copy button ---
  const codeCard = await expandMessageIfClamped(codeMsg.id)
  const codeBlock = codeCard.locator('.markdown-code-block')
  await expect(codeBlock.locator('.code-block-header .code-block-lang')).toHaveText('python')
  await expect(codeBlock.locator('.katex')).toHaveCount(0)
  const copyCodeBtn = codeBlock.locator('.code-block-header .copy-button')
  await expect(copyCodeBtn).toHaveText('Copy')
  await copyCodeBtn.click()
  await expect(copyCodeBtn).toHaveText('Copied')
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(pythonSnippet)

  // Desktop Axe WCAG 2.1 AA check with all Mermaid diagrams, KaTeX equations, warnings, and code blocks visible!
  const desktopAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    desktopAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  // --- F. Mobile 390x844 & 320px reflow + Axe WCAG 2.1 AA ---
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

  // --- G. Markdown Artifact preview renders Mermaid, KaTeX, and copyable code blocks ---
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.goto(`/explorations/${workspace.id}?artifact=${mdArtifact.id}`)
  const artifactDialog = page.getByRole('dialog', { name: 'analysis.md' })
  await expect(artifactDialog).toBeVisible()
  await expect(artifactDialog.locator('.artifact-preview .katex')).toHaveCount(2)
  await expect(artifactDialog.locator('.artifact-preview .katex-display')).toHaveCount(1)
  await expect(artifactDialog.locator('.artifact-preview .mermaid-canvas svg')).toBeVisible()
  await expect(artifactDialog.locator('.artifact-preview .mermaid-canvas svg')).toContainText(
    'Checkpoint c1',
  )
  await expect(artifactDialog.locator('.artifact-preview .code-block-lang')).toHaveText('python')

  const artifactAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    artifactAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  // Verify zero external CDN requests and local KaTeX font loading from `'self'`!
  expect(externalRequests).toEqual([])
  expect(requestedPaths.some((p) => p.startsWith('/assets/KaTeX_') && p.endsWith('.woff2'))).toBe(
    true,
  )
})

test('5 concurrent Mermaid blocks render cleanly via serialized queue and pages without Mermaid skip loading Mermaid chunks', async ({
  page,
}) => {
  await enterDemo(page)
  const { workspace: plainWs } = await createIsolatedWorkspace(page, 'No-Mermaid Lazy Check')
  await postMessage(page, plainWs.id, 'Math-only note: $E = mc^2$ and `$5 to $10`.', 'plain-math')

  // Track JS asset requests on a fresh reload of the math-only workspace (zero Mermaid blocks).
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

  // Mermaid's flowchart parser chunk must not be downloaded when no Mermaid block exists.
  expect(plainAssets.some((p) => p.includes('flow-parser'))).toBe(false)

  // Now create a workspace with 5 simultaneous Mermaid diagrams in one Discussion view.
  const { workspace: multiWs } = await createIsolatedWorkspace(page, 'Five Concurrent Mermaid E2E')
  for (let i = 1; i <= 5; i += 1) {
    await postMessage(
      page,
      multiWs.id,
      `Diagram #${i}:\n\n\`\`\`mermaid\nflowchart LR\n  S${i}[Stage ${i}] --> E${i}[Done ${i}]\n\`\`\``,
      `multi-${i}`,
    )
  }

  await page.goto(`/explorations/${multiWs.id}?tab=discussion`)
  await expect(page.locator('.mermaid-figure .mermaid-canvas svg')).toHaveCount(5)
  for (let i = 1; i <= 5; i += 1) {
    await expect(page.locator('.mermaid-figure .mermaid-canvas svg').nth(i - 1)).toContainText(
      `Stage ${i}`,
    )
  }
})
