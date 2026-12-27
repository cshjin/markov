import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const headers = { 'X-Markov-Client': 'web' }

async function enterDemo(page: Page, persona: 'jin' | 'maya' = 'jin') {
  await page.goto('/')
  await page
    .getByRole('button', {
      name: persona === 'jin' ? 'Explore the demo workspace' : /Or join as Maya/,
    })
    .click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

async function getDemoProject(page: Page) {
  const projects = (await (await page.request.get('/v1/projects')).json()) as {
    id: string
    name: string
    tenant_id: string
  }[]
  const demo = projects.find((project) => project.name === 'Workflow engine') ?? projects[0]
  const state = (await (await page.request.get(`/v1/projects/${demo.id}`)).json()) as {
    project: { id: string; tenant_id: string }
    agents: { id: string; handle: string; name: string }[]
  }
  return state
}

async function createIsolatedExploration(
  page: Page,
  projectId: string,
  options: {
    title: string
    goal: string
    visibility?: 'project' | 'restricted'
    member_ids?: string[]
    withCheckpoint?: boolean
    checkpointTitle?: string
    checkpointSummary?: string
  },
) {
  const workspace = (await (
    await page.request.post(`/v1/projects/${projectId}/workspaces`, {
      headers,
      data: {
        title: options.title,
        goal: options.goal,
        visibility: options.visibility ?? 'project',
        member_ids: options.member_ids ?? [],
        tags: ['UX'],
      },
    })
  ).json()) as { id: string; title: string }

  if (options.withCheckpoint !== false) {
    const draft = (await (
      await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
        headers,
        data: {
          title: options.checkpointTitle ?? 'Initial isolated baseline',
          summary:
            options.checkpointSummary ??
            'An isolated checkpoint for verifying typography, org strip, and mention workflows.',
          files: [{ path: 'notes/baseline.md', content: '# Baseline\n\nNothing executed yet.\n' }],
          findings: ['Isolated test fixture prevents collisions with other specs.'],
          risks: ['No benchmark has been run yet.'],
        },
      })
    ).json()) as { draft: { id: string; manifest_sha256: string } }
    await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.draft.manifest_sha256 },
    })
  }
  return workspace
}

test('comfortable default typography and mobile 390px viewport have zero horizontal overflow across pages and 32-char handles', async ({
  page,
}) => {
  await enterDemo(page)
  const demo = await getDemoProject(page)
  const suffix = Date.now().toString(36).slice(-4)
  const longHandle = `very-long-32-char-handle-${suffix}`.slice(0, 32)
  const longProject = (await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: demo.project.tenant_id, name: `Typography ${suffix}` },
    })
  ).json()) as { id: string }
  await page.request.post('/v1/agents', {
    headers,
    data: {
      project_id: longProject.id,
      name: 'Long Handle Agent',
      handle: longHandle,
      execution_mode: 'hosted',
      policy: 'auto',
      tagline: 'Handles long identifiers without overflowing narrow mobile viewports.',
      capabilities: ['layout', 'responsiveness', 'long-handles'],
    },
  })
  const ws = await createIsolatedExploration(page, longProject.id, {
    title: `Typography check ${suffix}`,
    goal: 'Confirm comfortable default typography at 100% zoom and zero mobile horizontal overflow.',
  })

  await page.goto(`/explorations/${ws.id}`)
  await expect(page.getByRole('heading', { name: ws.title, exact: true })).toBeVisible()
  await expect(page.locator('.checkpoint-summary .markdown')).toBeVisible()

  const collectTinyNodes = () =>
    page.evaluate(() => {
      const tinyNodes: { tag: string; cls: string; text: string; size: number }[] = []
      const root = document.querySelector('.app-layout')
      if (!root) return tinyNodes
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
      const checked = new Set<Element>()
      let node: Node | null
      while ((node = walker.nextNode())) {
        if (!node.textContent || !node.textContent.trim()) continue
        const el = node.parentElement
        if (!el || checked.has(el)) continue
        checked.add(el)
        if (el.closest('.visually-hidden, svg')) continue
        const style = getComputedStyle(el)
        const rect = el.getBoundingClientRect()
        if (style.display === 'none' || style.visibility === 'hidden') continue
        if (rect.width === 0 || rect.height === 0) continue
        const size = parseFloat(style.fontSize)
        if (size > 0 && size < 12) {
          tinyNodes.push({
            tag: el.tagName.toLowerCase(),
            cls: el.className.toString(),
            text: node.textContent.trim().slice(0, 40),
            size,
          })
        }
      }
      return tinyNodes
    })

  const metrics = await page.evaluate(() => {
    const px = (selector: string) => {
      const el = document.querySelector(selector)
      return el ? parseFloat(getComputedStyle(el).fontSize) : null
    }
    return {
      body: parseFloat(getComputedStyle(document.body).fontSize),
      h1: px('.workspace-heading h1'),
      h2: px('.checkpoint-summary h2'),
      markdown: px('.checkpoint-summary .markdown'),
      tab: px('.workspace-tabs > button'),
      navLink: px('.sidebar .main-nav > a'),
    }
  })

  expect(metrics.body).toBeGreaterThanOrEqual(15)
  expect(metrics.h1!).toBeGreaterThanOrEqual(34)
  expect(metrics.h2!).toBeGreaterThanOrEqual(21)
  expect(metrics.markdown!).toBeGreaterThanOrEqual(15)
  expect(metrics.tab!).toBeGreaterThanOrEqual(14)
  expect(metrics.navLink!).toBeGreaterThanOrEqual(14)
  expect(await collectTinyNodes()).toEqual([])

  // Check Checkpoints tab & People & agents page have zero sub-12px text too (version-node & add-agent-card)
  await page.getByRole('tab', { name: 'Checkpoints' }).click()
  await expect(page.locator('.checkpoint-versions')).toBeVisible()
  expect(await collectTinyNodes()).toEqual([])

  await page.getByRole('link', { name: 'People & agents', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'People & agents', exact: true })).toBeVisible()
  expect(await collectTinyNodes()).toEqual([])

  // Switch to 390x844 mobile viewport and verify zero horizontal overflow across Capabilities, Outcomes, People, and Exploration with 32-char handle
  await page.setViewportSize({ width: 390, height: 844 })
  const assertNoOverflow = async (label: string) => {
    const { scrollWidth, innerWidth } = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }))
    expect(scrollWidth, `${label} overflowed (${scrollWidth} > ${innerWidth})`).toBeLessThanOrEqual(
      innerWidth,
    )
  }

  await page.goto('/capabilities')
  await expect(page.getByRole('heading', { name: 'Capabilities', exact: true })).toBeVisible()
  await assertNoOverflow('Capabilities mobile')

  await page.goto('/outcomes')
  await expect(page.getByRole('heading', { name: 'Outcomes', exact: true })).toBeVisible()
  await assertNoOverflow('Outcomes mobile')

  await page.goto(`/explorations/${ws.id}`)
  await expect(page.locator('.workspace-org')).toBeVisible()
  await assertNoOverflow('Exploration overview mobile (32-char handle)')

  await page
    .locator('.workspace-org')
    .getByRole('button', { name: new RegExp(`^@${longHandle}`) })
    .click()
  await expect(page.getByRole('region', { name: 'Long Handle Agent details' })).toBeVisible()
  await assertNoOverflow('Exploration open popover mobile (32-char handle)')
  await page.keyboard.press('Escape')

  await page.getByRole('tab', { name: 'Discussion' }).click()
  const composer = page.getByRole('textbox', { name: 'Write a message or request' })
  await composer.fill(`@${longHandle} Check layout wrapping on narrow mobile viewports.`)
  await expect(page.locator('.composer-mention-assist')).toBeVisible()
  await assertNoOverflow('Discussion mention assist mobile (32-char handle)')

  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(
    page
      .locator('.message-list article.message', { hasText: longHandle })
      .getByRole('button', { name: `Ask @${longHandle} to take this` }),
  ).toBeVisible()
  await assertNoOverflow('Discussion posted message mobile (32-char handle)')
})

test('exploration Team & agents org strip lifecycle (hover, pin, Close, Escape, focus restore, exploration-scoped counts, restricted audience)', async ({
  page,
}) => {
  await enterDemo(page)
  const demo = await getDemoProject(page)
  const suffix = Date.now().toString(36)
  const ws = await createIsolatedExploration(page, demo.project.id, {
    title: `Org strip lifecycle ${suffix}`,
    goal: 'Verify Team & agents grouping, popover interaction lifecycle, and exploration-scoped task counters.',
  })

  await page.goto(`/explorations/${ws.id}`)
  const orgStrip = page.getByRole('region', { name: 'Team and agents in this exploration' })
  await expect(orgStrip).toBeVisible()

  // You (@hongwei) first, Maya (@maya) second
  const groups = orgStrip.locator('.org-person-group')
  await expect(groups).toHaveCount(2)
  await expect(groups.nth(0)).toContainText('Hongwei Jin')
  await expect(groups.nth(0)).toContainText('You')
  await expect(groups.nth(0)).toContainText('@hongwei-agent')
  await expect(groups.nth(1)).toContainText('Maya Chen')
  await expect(groups.nth(1)).toContainText('@maya-agent')

  // Visible across tabs
  await page.getByRole('tab', { name: 'Discussion' }).click()
  await expect(orgStrip).toBeVisible()
  await page.getByRole('tab', { name: 'Overview' }).click()

  const mayaChip = orgStrip.getByRole('button', { name: /^@maya-agent/ })
  const hongweiChip = orgStrip.getByRole('button', { name: /^@hongwei-agent/ })
  const mayaCard = page.getByRole('region', { name: "Maya's agent details" })

  // Hover opens card; moving pointer into card and back to chip keeps it open past 180ms
  await mayaChip.hover()
  await expect(mayaCard).toBeVisible()
  await expect(mayaChip).toHaveAttribute('aria-expanded', 'true')
  await expect(mayaCard).toContainText('Hosted')
  await expect(mayaCard).toContainText('Automatic')
  // Task counters strictly scoped to this fresh exploration (0 succeeded · 0 accepted in this exploration)
  await expect(mayaCard).toContainText('0 succeeded · 0 accepted in this exploration')
  await mayaCard.hover()
  await mayaChip.hover()
  await page.waitForTimeout(260)
  await expect(mayaCard).toBeVisible()

  // Click Close (×) closes cleanly and does NOT immediately reopen on restored focus!
  await mayaCard.getByRole('button', { name: "Close Maya's agent details" }).click()
  await expect(mayaCard).not.toBeVisible()
  await expect(mayaChip).toHaveAttribute('aria-expanded', 'false')
  await expect(mayaChip).toBeFocused()

  // Click pins Maya's card; hovering another chip does NOT silently override the pinned card
  await mayaChip.click()
  await expect(mayaCard).toBeVisible()
  await hongweiChip.hover()
  await page.waitForTimeout(120)
  await expect(mayaCard).toBeVisible()

  // Moving pointer away while focus is inside the card does NOT drop focus to BODY
  const askMayaBtn = mayaCard.getByRole('button', { name: 'Ask @maya-agent' })
  await askMayaBtn.focus()
  await page.mouse.move(10, 10)
  await page.waitForTimeout(260)
  await expect(mayaCard).toBeVisible()
  await expect(askMayaBtn).toBeFocused()

  // Single Escape from inside the card closes cleanly, restores focus to chip, and does NOT reopen
  await page.keyboard.press('Escape')
  await expect(mayaCard).not.toBeVisible()
  await expect(mayaChip).toHaveAttribute('aria-expanded', 'false')
  await expect(mayaChip).toBeFocused()

  // Quick "Ask @maya-agent" opens NewRequestModal pre-selected, and closing restores focus to @maya-agent chip without reopening popover
  await mayaChip.click()
  await expect(mayaCard).toBeVisible()
  await mayaCard.getByRole('button', { name: 'Ask @maya-agent' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  const selectedAgentLabel = await dialog
    .getByLabel('Ask an agent')
    .evaluate((el: HTMLSelectElement) => el.options[el.selectedIndex]?.text ?? '')
  expect(selectedAgentLabel).toContain('@maya-agent')
  await page.keyboard.press('Escape')
  await expect(dialog).not.toBeVisible()
  await expect(mayaChip).toBeFocused()
  await expect(mayaCard).not.toBeVisible()

  // Restricted exploration excludes Maya and @maya-agent
  const restricted = await createIsolatedExploration(page, demo.project.id, {
    title: `Restricted org ${suffix}`,
    goal: 'Restricted audience must exclude teammates outside member_ids.',
    visibility: 'restricted',
    member_ids: [],
    withCheckpoint: false,
  })
  await page.goto(`/explorations/${restricted.id}`)
  const restrictedOrg = page.getByRole('region', { name: 'Team and agents in this exploration' })
  await expect(restrictedOrg.locator('.org-person-group')).toHaveCount(1)
  await expect(restrictedOrg).toContainText('Hongwei Jin')
  await expect(restrictedOrg).toContainText('@hongwei-agent')
  await expect(restrictedOrg).not.toContainText('Maya Chen')
  await expect(restrictedOrg).not.toContainText('@maya-agent')
})

test('@agent mention assist enforces case-sensitivity, never redirects invalidated targets, warns on staged attachments, and promotes explicitly', async ({
  page,
}) => {
  await enterDemo(page)
  const demo = await getDemoProject(page)
  const suffix = Date.now().toString(36)
  // Dedicated project with two agents so pausing one NEVER affects other specs
  const proj = (await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: demo.project.tenant_id, name: `Mentions ${suffix}` },
    })
  ).json()) as { id: string }
  const leadAgent = (await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: proj.id,
        name: 'Lead Reviewer',
        handle: 'lead-reviewer',
        execution_mode: 'hosted',
        policy: 'auto',
      },
    })
  ).json()) as { id: string; handle: string }
  await page.request.post('/v1/agents', {
    headers,
    data: {
      project_id: proj.id,
      name: 'Backup Reviewer',
      handle: 'backup-reviewer',
      execution_mode: 'hosted',
      policy: 'auto',
    },
  })
  const ws = await createIsolatedExploration(page, proj.id, {
    title: `Mentions check ${suffix}`,
    goal: 'Verify case-sensitive mention assist, invalidated target guard, and explicit message promotion.',
  })

  const fetchTaskCount = async () => {
    const data = (await (await page.request.get(`/v1/workspaces/${ws.id}`)).json()) as {
      tasks: unknown[]
    }
    return data.tasks.length
  }

  await page.goto(`/explorations/${ws.id}?tab=discussion`)
  const composer = page.getByRole('textbox', { name: 'Write a message or request' })
  await expect(composer).toBeVisible()

  // Uppercase @LEAD-REVIEWER does NOT match server's lowercase MENTION regex
  await composer.fill('@LEAD-REVIEWER uppercase should not trigger assist.')
  await expect(page.locator('.composer-mention-assist')).toHaveCount(0)

  // Stage an attachment and type a valid lowercase @lead-reviewer mention
  await page.locator('.composer input[type="file"]').setInputFiles({
    name: 'context.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('staged attachment'),
  })
  await expect(page.locator('.staged-attachments')).toContainText('context.txt')

  const draftedText =
    '@lead-reviewer Please check lease expiry edge cases and list untested assumptions.'
  await composer.fill(draftedText)

  const assistBar = page.locator('.composer-mention-assist')
  await expect(assistBar).toBeVisible()
  await expect(assistBar).toContainText(
    '@mentions stay discussion and do not start @lead-reviewer.',
  )

  // Clicking "Switch to Ask @lead-reviewer" keeps every single character and warns about staged attachments
  await assistBar.getByRole('button', { name: 'Switch to Ask @lead-reviewer' }).click()
  await expect(composer).toHaveValue(draftedText)
  await expect(page.getByRole('button', { name: 'Send request', exact: true })).toBeVisible()
  await expect(page.locator('.composer-warning')).toContainText(
    'Staged attachments stay on discussion messages',
  )
  await page.getByRole('button', { name: 'Clear attachments' }).click()
  await expect(page.locator('.staged-attachments')).toHaveCount(0)

  // Pause @lead-reviewer while composer is targeting it -> must NOT silently redirect to @backup-reviewer!
  await page.request.patch(`/v1/agents/${leadAgent.id}`, {
    headers,
    data: { paused: true },
  })
  // Trigger fresh workspace fetch by focusing window (TanStack Query refetchOnWindowFocus)
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  const alertBanner = page.locator('.composer-warning-alert')
  await expect(alertBanner).toBeVisible()
  await expect(alertBanner).toContainText('@lead-reviewer is no longer available')
  await expect(page.getByRole('button', { name: 'Send request', exact: true })).toBeDisabled()
  await composer.focus()
  await page.keyboard.press('Control+Enter')
  await page.waitForTimeout(300)
  expect(await fetchTaskCount()).toBe(0)

  // Unpause @lead-reviewer so we can finish the plain-mention + explicit promotion flow
  await page.request.patch(`/v1/agents/${leadAgent.id}`, {
    headers,
    data: { paused: false },
  })
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(alertBanner).not.toBeVisible()

  // Switch back to Message mode and send plain @mention -> creates ZERO tasks
  await page.getByRole('button', { name: 'Message', exact: true }).click()
  await expect(composer).toHaveValue(draftedText)
  await page.getByRole('button', { name: 'Send message', exact: true }).click()

  const postedMessage = page.locator('.message-list article.message', { hasText: draftedText })
  await expect(postedMessage).toBeVisible()
  expect(await fetchTaskCount()).toBe(0)

  // Promote posted message via explicit modal review + submission
  await postedMessage.getByRole('button', { name: 'Ask @lead-reviewer to take this' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByLabel('Request title')).toHaveValue(
    'Please check lease expiry edge cases and list untested assumptions.',
  )
  await expect(dialog.getByLabel('Goal & expected outcome')).toHaveValue(draftedText)
  expect(await fetchTaskCount()).toBe(0)

  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  expect(await fetchTaskCount()).toBe(1)

  // Confirm More options from composer clears composer draft on confirmed modal submission
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const secondDraft = 'Structured draft from composer that clears on submit.'
  await composer.fill(secondDraft)
  await expect(composer).toHaveValue(secondDraft)
  await page.getByRole('button', { name: 'More options' }).click()
  const secondDialog = page.getByRole('dialog')
  await expect(secondDialog.getByLabel('Goal & expected outcome')).toHaveValue(secondDraft)
  await secondDialog.getByRole('button', { name: 'Hand off work' }).click()
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(composer).toHaveValue('')
})

test('switching explorations via Ctrl+K and Browser Back never leaks drafts/modals, and 403/404 clears stale state immediately', async ({
  page,
  browser,
}) => {
  await enterDemo(page)
  const demo = await getDemoProject(page)
  const suffix = Date.now().toString(36)
  const tokenA = `AlphaSearchToken${suffix}`
  const tokenB = `BetaSearchToken${suffix}`

  const wsA = await createIsolatedExploration(page, demo.project.id, {
    title: `Restricted A ${tokenA}`,
    goal: 'Restricted exploration A for cross-exploration isolation check.',
    visibility: 'restricted',
    member_ids: [],
  })
  const wsB = await createIsolatedExploration(page, demo.project.id, {
    title: `Shared B ${tokenB}`,
    goal: 'Shared exploration B for cross-exploration isolation check.',
    visibility: 'project',
  })

  // Open Exploration A, type a private draft, and open NewRequestModal via More options
  await page.goto(`/explorations/${wsA.id}?tab=discussion`)
  const composerA = page.getByRole('textbox', { name: 'Write a message or request' })
  await composerA.fill('CONFIDENTIAL_A_DRAFT_NEVER_LEAK')
  await page.getByRole('button', { name: 'More options' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()

  // Navigate to Exploration B via Ctrl+K SearchModal
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.keyboard.press('Control+k')
  const searchDialog = page.getByRole('dialog')
  await searchDialog.getByRole('textbox', { name: 'Search shared work' }).fill(tokenB)
  await searchDialog
    .getByRole('button', { name: new RegExp(`Shared B ${tokenB}`) })
    .first()
    .click()

  await expect(page).toHaveURL(new RegExp(wsB.id))
  await expect(page.getByRole('heading', { name: `Shared B ${tokenB}`, exact: true })).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('tab', { name: 'Discussion' }).click()
  await expect(page.getByRole('textbox', { name: 'Write a message or request' })).toHaveValue('')

  // Type draft in B, then navigate back via Browser Back -> A opens clean without B's draft!
  await page
    .getByRole('textbox', { name: 'Write a message or request' })
    .fill('SHARED_B_DRAFT_NEVER_LEAK')
  await page.goBack()
  await expect(
    page.getByRole('heading', { name: `Restricted A ${tokenA}`, exact: true }),
  ).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Write a message or request' })).toHaveValue('')

  // Real live access revocation: Maya opens Exploration B with NewRequestModal open,
  // then Hongwei restricts Exploration B to exclude Maya -> Maya's stale content, org strip, and dialog clear immediately!
  const mayaCtx = await browser.newContext()
  const mayaPage = await mayaCtx.newPage()
  await enterDemo(mayaPage, 'maya')
  await mayaPage.goto(`/explorations/${wsB.id}`)
  await expect(
    mayaPage.getByRole('heading', { name: `Shared B ${tokenB}`, exact: true }),
  ).toBeVisible()
  await expect(mayaPage.locator('.workspace-org')).toBeVisible()
  await mayaPage
    .locator('.workspace-heading-actions')
    .getByRole('button', { name: 'Ask an agent', exact: true })
    .click()
  await expect(mayaPage.getByRole('dialog')).toBeVisible()

  // Hongwei restricts Exploration B (excluding Maya)
  const wsBState = (await (await page.request.get(`/v1/workspaces/${wsB.id}`)).json()) as {
    workspace: { version: number }
  }
  const patchRes = await page.request.patch(`/v1/workspaces/${wsB.id}`, {
    headers: { ...headers, 'If-Match': String(wsBState.workspace.version) },
    data: { visibility: 'restricted', member_ids: [] },
  })
  expect(patchRes.ok(), await patchRes.text()).toBe(true)

  // Maya's live wait wakes -> 404 -> stale content, WorkspaceOrg, and open dialog immediately clear!
  await expect(mayaPage.locator('.workspace-org')).toHaveCount(0)
  await expect(mayaPage.getByRole('dialog')).toHaveCount(0)
  await expect(mayaPage.getByRole('alert')).toBeVisible()
  await mayaCtx.close()
})

test('WCAG 2.1 AA contrast passes with file attachments, populated agent capabilities, popover card, and mention assist', async ({
  page,
}) => {
  await enterDemo(page)
  const demo = await getDemoProject(page)
  const suffix = Date.now().toString(36)
  const proj = (await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: demo.project.tenant_id, name: `Axe UX ${suffix}` },
    })
  ).json()) as { id: string }
  await page.request.post('/v1/agents', {
    headers,
    data: {
      project_id: proj.id,
      name: 'Contrast Agent',
      handle: 'contrast-agent',
      execution_mode: 'hosted',
      policy: 'auto',
      tagline: 'Audits recovery plans and cites exact artifact versions.',
      capabilities: ['recovery', 'citations', 'distributed-systems'],
    },
  })
  const ws = await createIsolatedExploration(page, proj.id, {
    title: `Axe contrast check ${suffix}`,
    goal: 'Verify WCAG 2.1 AA contrast across org strip, popover, capabilities menu, attachments, and mention assist.',
  })

  await page.goto(`/explorations/${ws.id}`)
  await expect(page.locator('.workspace-org')).toBeVisible()

  const reports: { view: string; rule: string; targets: string[] }[] = []
  async function inspect(view: string) {
    const results = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
      .analyze()
    for (const violation of results.violations) {
      if (violation.impact === 'serious' || violation.impact === 'critical') {
        reports.push({
          view,
          rule: violation.id,
          targets: violation.nodes.map((node) => node.target.join(' ')),
        })
      }
    }
  }

  await inspect('exploration overview with org strip')

  const orgStrip = page.getByRole('region', { name: 'Team and agents in this exploration' })
  await orgStrip.getByRole('button', { name: /^@contrast-agent/ }).click()
  await expect(page.getByRole('region', { name: 'Contrast Agent details' })).toBeVisible()
  await inspect('open agent popover with capabilities')
  await page.keyboard.press('Escape')

  await page.getByRole('tab', { name: 'Discussion' }).click()
  const composer = page.getByRole('textbox', { name: 'Write a message or request' })

  // Trigger mention autocomplete menu with populated `.mention-capabilities`
  await composer.fill('@con')
  await expect(page.locator('.mention-menu .mention-capabilities')).toBeVisible()
  await inspect('mention menu with capabilities')

  // Upload an attachment and send a message mentioning @contrast-agent so `.attachment-file small` + promote button are rendered
  await page.locator('.composer input[type="file"]').setInputFiles({
    name: 'audit-note.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('attachment contrast check'),
  })
  await composer.fill('@contrast-agent Accessibility check with attachment.')
  await expect(page.locator('.composer-mention-assist')).toBeVisible()
  await inspect('discussion mention assist with staged attachment')

  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page.locator('.attachment-file small').first()).toBeVisible()
  await expect(
    page
      .locator('.message-list article.message', {
        hasText: 'Accessibility check with attachment.',
      })
      .getByRole('button', { name: 'Ask @contrast-agent to take this' }),
  ).toBeVisible()
  await inspect('posted message with attachment and promote button')

  expect(reports).toEqual([])
})
