import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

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

async function openDemoExploration(page: Page) {
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await expect(
    page.getByRole('heading', { name: 'Rethinking the task scheduler', exact: true }),
  ).toBeVisible()
}

test('comfortable default typography and mobile viewport have zero horizontal overflow', async ({
  page,
}) => {
  await enterDemo(page)
  await openDemoExploration(page)
  await expect(page.locator('.checkpoint-summary .markdown')).toBeVisible()

  // Verify comfortable computed typography at 100% browser zoom
  const metrics = await page.evaluate(() => {
    const px = (selector: string) => {
      const el = document.querySelector(selector)
      return el ? parseFloat(getComputedStyle(el).fontSize) : null
    }
    // Scan visible text-bearing elements across main + sidebar for any sub-12px primary/secondary copy.
    const tinyNodes: { tag: string; cls: string; text: string; size: number }[] = []
    const root = document.querySelector('.app-layout')
    if (root) {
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
    }
    return {
      body: parseFloat(getComputedStyle(document.body).fontSize),
      h1: px('.workspace-heading h1'),
      h2: px('.checkpoint-summary h2'),
      markdown: px('.checkpoint-summary .markdown'),
      tab: px('.workspace-tabs > button'),
      navLink: px('.sidebar .main-nav > a'),
      tinyNodes,
    }
  })

  expect(metrics.body).toBeGreaterThanOrEqual(15)
  expect(metrics.h1).not.toBeNull()
  expect(metrics.h1!).toBeGreaterThanOrEqual(34)
  expect(metrics.h2).not.toBeNull()
  expect(metrics.h2!).toBeGreaterThanOrEqual(21)
  expect(metrics.markdown).not.toBeNull()
  expect(metrics.markdown!).toBeGreaterThanOrEqual(15)
  expect(metrics.tab).not.toBeNull()
  expect(metrics.tab!).toBeGreaterThanOrEqual(14)
  expect(metrics.navLink).not.toBeNull()
  expect(metrics.navLink!).toBeGreaterThanOrEqual(14)
  expect(metrics.tinyNodes).toEqual([])

  // Check Discussion typography too
  await page.getByRole('tab', { name: 'Discussion' }).click()
  const composerSize = await page
    .getByRole('textbox', { name: 'Write a message or request' })
    .evaluate((el) => parseFloat(getComputedStyle(el).fontSize))
  expect(composerSize).toBeGreaterThanOrEqual(15)

  // Verify 390x844 mobile viewport has zero horizontal overflow across Exploration Overview, Popover, and Discussion
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('tab', { name: 'Overview' }).click()
  await expect(page.locator('.workspace-org')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )

  // Open an agent info card on mobile and confirm zero horizontal overflow
  await page
    .locator('.workspace-org')
    .getByRole('button', { name: /^@hongwei-agent/ })
    .click()
  await expect(page.getByRole('region', { name: "Hongwei's agent details" })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
  await page.keyboard.press('Escape')

  await page.getByRole('tab', { name: 'Discussion' }).click()
  await expect(page.getByRole('textbox', { name: 'Write a message or request' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
})

test('exploration Team & agents org strip groups participants, opens accessible info cards, and respects restricted audiences', async ({
  page,
}) => {
  await enterDemo(page)
  await openDemoExploration(page)

  const orgStrip = page.getByRole('region', { name: 'Team and agents in this exploration' })
  await expect(orgStrip).toBeVisible()

  // You (@hongwei) appears first with @hongwei-agent, followed by Maya (@maya) with @maya-agent
  const groups = orgStrip.locator('.org-person-group')
  await expect(groups).toHaveCount(2)
  await expect(groups.nth(0)).toContainText('Hongwei Jin')
  await expect(groups.nth(0)).toContainText('You')
  await expect(groups.nth(0)).toContainText('@hongwei')
  await expect(groups.nth(0)).toContainText('@hongwei-agent')

  await expect(groups.nth(1)).toContainText('Maya Chen')
  await expect(groups.nth(1)).toContainText('@maya')
  await expect(groups.nth(1)).toContainText('@maya-agent')

  // Org strip remains visible across tabs
  await page.getByRole('tab', { name: 'Discussion' }).click()
  await expect(orgStrip).toBeVisible()
  await page.getByRole('tab', { name: 'Overview' }).click()
  await expect(orgStrip).toBeVisible()

  // Hovering an agent chip reveals its info popover card with full metadata
  const mayaChip = orgStrip.getByRole('button', { name: /^@maya-agent/ })
  await mayaChip.hover()
  const mayaCard = page.getByRole('region', { name: "Maya's agent details" })
  await expect(mayaCard).toBeVisible()
  await expect(mayaChip).toHaveAttribute('aria-expanded', 'true')
  await expect(mayaCard).toContainText("Maya's agent")
  await expect(mayaCard).toContainText('@maya-agent')
  await expect(mayaCard).toContainText('Maya Chen')
  await expect(mayaCard).toContainText('Hosted')
  await expect(mayaCard).toContainText('Automatic')
  await expect(mayaCard).toContainText('Interfaces, integration, and the edge cases')
  await expect(mayaCard).toContainText('succeeded')
  await expect(mayaCard).toContainText('accepted')

  // Pressing Escape closes the popover cleanly
  await page.keyboard.press('Escape')
  await expect(mayaCard).not.toBeVisible()
  await expect(mayaChip).toHaveAttribute('aria-expanded', 'false')

  // Clicking pins the card open, and quick "Ask @maya-agent" opens NewRequestModal pre-selected with @maya-agent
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

  // Restricted exploration audience check: a restricted exploration excluding Maya never displays Maya or @maya-agent
  const restrictedUrl = await page.evaluate(async () => {
    const projects = (await fetch('/v1/projects').then((r) => r.json())) as { id: string }[]
    const projectId = projects[0].id
    const res = await fetch(`/v1/projects/${projectId}/workspaces`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Markov-Client': 'web' },
      body: JSON.stringify({
        title: 'Private audience org check',
        goal: 'Verify restricted explorations never display excluded teammates or agents.',
        visibility: 'restricted',
        member_ids: [],
        tags: [],
      }),
    })
    const created = (await res.json()) as { id: string }
    return `/explorations/${created.id}`
  })
  await page.goto(restrictedUrl)
  await expect(
    page.getByRole('heading', { name: 'Private audience org check', exact: true }),
  ).toBeVisible()
  const restrictedOrg = page.getByRole('region', { name: 'Team and agents in this exploration' })
  await expect(restrictedOrg.locator('.org-person-group')).toHaveCount(1)
  await expect(restrictedOrg).toContainText('Hongwei Jin')
  await expect(restrictedOrg).toContainText('@hongwei-agent')
  await expect(restrictedOrg).not.toContainText('Maya Chen')
  await expect(restrictedOrg).not.toContainText('@maya-agent')
})

test('@agent mention assist preserves text, never auto-creates tasks, and message promotion submits explicitly', async ({
  page,
}) => {
  await enterDemo(page)
  await openDemoExploration(page)

  const workspaceId = new URL(page.url()).pathname.split('/').pop()!
  const fetchTaskCount = () =>
    page.evaluate(async (id) => {
      const data = (await fetch(`/v1/workspaces/${id}`).then((r) => r.json())) as {
        tasks: unknown[]
      }
      return data.tasks.length
    }, workspaceId)

  const initialTasks = await fetchTaskCount()

  await page.getByRole('tab', { name: 'Discussion' }).click()
  const composer = page.getByRole('textbox', { name: 'Write a message or request' })
  const draftedText =
    '@hongwei-agent Please check lease expiry edge cases in c2 and list untested assumptions.'
  await composer.fill(draftedText)

  // Inline mention hint + 1-click Switch button appear in Message mode
  const assistBar = page.locator('.composer-mention-assist')
  await expect(assistBar).toBeVisible()
  await expect(assistBar).toContainText(
    '@mentions stay discussion and do not start @hongwei-agent.',
  )
  const switchBtn = assistBar.getByRole('button', { name: 'Switch to Ask @hongwei-agent' })
  await expect(switchBtn).toBeVisible()

  // Clicking "Switch to Ask @hongwei-agent" switches mode & target without losing a single character
  await switchBtn.click()
  await expect(composer).toHaveValue(draftedText)
  await expect(page.getByRole('button', { name: 'Send request', exact: true })).toBeVisible()
  const recipientText = await page
    .getByLabel('Request recipient')
    .evaluate((el: HTMLSelectElement) => el.options[el.selectedIndex]?.text ?? '')
  expect(recipientText).toContain('@hongwei-agent')

  // Switch back to Message mode and send a plain @mention message -> must create ZERO tasks!
  await page.getByRole('button', { name: 'Message', exact: true }).click()
  await expect(composer).toHaveValue(draftedText)
  await page.getByRole('button', { name: 'Send message', exact: true }).click()

  const postedMessage = page.locator('.message-list article.message', { hasText: draftedText })
  await expect(postedMessage).toBeVisible()
  expect(await fetchTaskCount()).toBe(initialTasks)

  // Posted human discussion message shows compact "Ask @hongwei-agent to take this" action
  const promoteBtn = postedMessage.getByRole('button', {
    name: 'Ask @hongwei-agent to take this',
  })
  await expect(promoteBtn).toBeVisible()
  await promoteBtn.click()

  // Opens NewRequestModal prefilled with target, concise derived title, full body, and current checkpoint
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  const modalAgent = await dialog
    .getByLabel('Ask an agent')
    .evaluate((el: HTMLSelectElement) => el.options[el.selectedIndex]?.text ?? '')
  expect(modalAgent).toContain('@hongwei-agent')
  await expect(dialog.getByLabel('Request title')).toHaveValue(
    'Please check lease expiry edge cases in c2 and list untested assumptions.',
  )
  await expect(dialog.getByLabel('Goal & expected outcome')).toHaveValue(draftedText)
  const modalCheckpoint = await dialog
    .getByLabel('Based on checkpoint')
    .evaluate((el: HTMLSelectElement) => el.options[el.selectedIndex]?.text ?? '')
  expect(modalCheckpoint).toContain('(current)')

  // Still zero tasks until the human explicitly submits
  expect(await fetchTaskCount()).toBe(initialTasks)

  // Explicitly submit -> creates a real bounded task
  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  expect(await fetchTaskCount()).toBe(initialTasks + 1)
})

test('exploration org strip, agent popover, and mention assist have zero serious Axe WCAG 2.1 AA findings', async ({
  page,
}) => {
  await enterDemo(page)
  await openDemoExploration(page)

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
  await orgStrip.getByRole('button', { name: /^@hongwei-agent/ }).click()
  await expect(page.getByRole('region', { name: "Hongwei's agent details" })).toBeVisible()
  await inspect('open agent info popover')
  await page.keyboard.press('Escape')

  await page.getByRole('tab', { name: 'Discussion' }).click()
  const composer = page.getByRole('textbox', { name: 'Write a message or request' })
  await composer.fill('@hongwei-agent Accessibility check for mention assist bar.')
  await expect(page.locator('.composer-mention-assist')).toBeVisible()
  await inspect('discussion mention assist bar')

  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(
    page
      .locator('.message-list article.message', {
        hasText: 'Accessibility check for mention assist bar.',
      })
      .getByRole('button', { name: 'Ask @hongwei-agent to take this' }),
  ).toBeVisible()
  await inspect('discussion posted message promote button')

  expect(reports).toEqual([])
})
