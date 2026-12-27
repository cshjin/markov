import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import {
  buildMessageTree,
  countMessageLines,
  isLongMessageBody,
  sortMessagesChronological,
  sortMessageTree,
} from '../src/messageTree'
import type { Message } from '../src/types'

const headers = { 'X-Markov-Client': 'web' }

function makeMessage(
  id: string,
  created_at: number,
  parent_message_id: string | null = null,
  body = `Body ${id}`,
): Message {
  return {
    id,
    created_at,
    workspace_id: 'ws1',
    actor_kind: 'human',
    actor_id: 'u1',
    on_behalf_of: 'u1',
    body,
    intent: 'message',
    recipients: [],
    checkpoint_id: null,
    task_id: null,
    request_id: null,
    reply_to: null,
    parent_message_id,
    provenance: {},
  }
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
        goal: 'Verify compact discussion sort, fold, long-message clamping, and pagination.',
      },
    })
  ).json()
  return { project, workspace }
}

async function postMessage(
  page: Page,
  workspaceId: string,
  body: string,
  parentMessageId?: string,
  keySuffix = Math.random().toString(36).slice(2),
) {
  const res = await page.request.post(`/v1/workspaces/${workspaceId}/messages`, {
    headers: { ...headers, 'Idempotency-Key': `compact-${keySuffix}-${Date.now()}` },
    data: {
      body,
      ...(parentMessageId ? { parent_message_id: parentMessageId } : {}),
    },
  })
  expect(res.status()).toBe(201)
  return (await res.json()) as Message
}

test('messageTree sort helpers bubble active threads on newest while keeping replies chronological, and detect long messages deterministically', () => {
  const messages = [
    makeMessage('root-alpha', 10, null),
    makeMessage('root-beta', 20, null),
    makeMessage('root-gamma', 30, null),
    makeMessage('reply-alpha-1', 25, 'root-alpha'),
    makeMessage('reply-alpha-2', 45, 'root-alpha'),
  ]
  const tree = buildMessageTree(messages)

  const oldest = sortMessageTree(tree, 'oldest')
  expect(oldest.map((n) => n.message.id)).toEqual(['root-alpha', 'root-beta', 'root-gamma'])
  expect(oldest[0].children.map((n) => n.message.id)).toEqual(['reply-alpha-1', 'reply-alpha-2'])

  // In Newest first, root-alpha bubbles to top because reply-alpha-2 has latestActivityAt=45,
  // while replies inside root-alpha stay chronological (25 before 45).
  const newest = sortMessageTree(tree, 'newest')
  expect(newest.map((n) => n.message.id)).toEqual(['root-alpha', 'root-gamma', 'root-beta'])
  expect(newest[0].latestActivityAt).toBe(45)
  expect(newest[0].children.map((n) => n.message.id)).toEqual(['reply-alpha-1', 'reply-alpha-2'])

  expect(sortMessagesChronological(messages, 'oldest').map((m) => m.id)).toEqual([
    'root-alpha',
    'root-beta',
    'reply-alpha-1',
    'root-gamma',
    'reply-alpha-2',
  ])
  expect(sortMessagesChronological(messages, 'newest').map((m) => m.id)).toEqual([
    'reply-alpha-2',
    'root-gamma',
    'reply-alpha-1',
    'root-beta',
    'root-alpha',
  ])

  expect(isLongMessageBody('Short one-liner.')).toBe(false)
  expect(isLongMessageBody('a'.repeat(520))).toBe(false)
  expect(isLongMessageBody('a'.repeat(521))).toBe(true)
  expect(countMessageLines('L1\nL2\nL3\nL4\nL5\nL6\nL7\nL8\nL9')).toBe(9)
  expect(isLongMessageBody('L1\nL2\nL3\nL4\nL5\nL6\nL7\nL8\nL9')).toBe(false)
  expect(isLongMessageBody('L1\nL2\nL3\nL4\nL5\nL6\nL7\nL8\nL9\nL10')).toBe(true)

  // Iterative buildMessageTree handles a 2,500-node deep chain without overflowing the call stack.
  const deepChain: Message[] = []
  for (let i = 0; i < 2500; i += 1) {
    deepChain.push(makeMessage(`d-${i}`, 1000 + i, i === 0 ? null : `d-${i - 1}`))
  }
  const deepTree = buildMessageTree(deepChain)
  expect(deepTree).toHaveLength(1)
  expect(deepTree[0].message.id).toBe('d-0')
  expect(deepTree[0].descendantCount).toBe(2499)
  expect(deepTree[0].latestActivityAt).toBe(1000 + 2499)
  expect(deepTree[0].latestActivityId).toBe('d-2499')
})

test('sort order toggles Oldest/Newest in Threaded & Chronological views, and Reddit-style [−]/[+] fold & Fold/Expand all preserve focus', async ({
  page,
}) => {
  await enterDemo(page)
  const { workspace } = await createIsolatedWorkspace(page, 'Compact sort and fold E2E')

  const alpha = await postMessage(page, workspace.id, 'Thread Alpha: initial scheduler invariant')
  const beta = await postMessage(page, workspace.id, 'Thread Beta: storage benchmark setup')
  const gamma = await postMessage(page, workspace.id, 'Thread Gamma: checkpoint retention policy')
  const alphaReply1 = await postMessage(
    page,
    workspace.id,
    'Alpha reply 1: first follow-up note',
    alpha.id,
  )
  await postMessage(page, workspace.id, 'Alpha reply 1.1: nested detail on fencing', alphaReply1.id)

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)

  // Default sort is Oldest first: [Alpha, Beta, Gamma].
  const oldestBtn = page.getByRole('button', { name: 'Oldest first', exact: true })
  const newestBtn = page.getByRole('button', { name: 'Newest first', exact: true })
  await expect(oldestBtn).toHaveAttribute('aria-pressed', 'true')
  await expect(newestBtn).toHaveAttribute('aria-pressed', 'false')

  const rootIds = () =>
    page
      .locator('.thread-branch.thread-root')
      .evaluateAll((els) => els.map((el) => el.getAttribute('data-message-id')))

  expect(await rootIds()).toEqual([alpha.id, beta.id, gamma.id])

  // Switch to Newest first: Alpha bubbles to #1 (latest nested reply), then Gamma, then Beta.
  await newestBtn.click()
  await expect(newestBtn).toHaveAttribute('aria-pressed', 'true')
  expect(await rootIds()).toEqual([alpha.id, gamma.id, beta.id])

  // Replies inside Alpha remain chronological (Alpha reply 1 before Alpha reply 1.1).
  const alphaBranch = page.locator(`.thread-branch.thread-root[data-message-id="${alpha.id}"]`)
  const alphaTexts = await alphaBranch
    .locator('.thread-nested > article.message .markdown')
    .allTextContents()
  expect(alphaTexts[0]).toContain('Alpha reply 1: first follow-up note')
  expect(alphaTexts[1]).toContain('Alpha reply 1.1: nested detail on fencing')

  // Chronological view reverses cleanly between Newest first and Oldest first.
  await page.getByRole('button', { name: 'Chronological', exact: true }).click()
  const chronoIds = () =>
    page
      .locator('.chronological-item')
      .evaluateAll((els) => els.map((el) => el.getAttribute('data-message-id')))
  const newestChrono = await chronoIds()
  expect(newestChrono[newestChrono.length - 1]).toBe(alpha.id)

  await oldestBtn.click()
  const oldestChrono = await chronoIds()
  expect(oldestChrono[0]).toBe(alpha.id)
  expect(oldestChrono).toEqual([...newestChrono].reverse())

  // Back to Threaded view to verify Reddit-style [−] / [+] fold and focus retention.
  await page.getByRole('button', { name: 'Threaded', exact: true }).click()
  const rootAlphaFoldBtn = alphaBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Fold conversation', exact: true })
  await expect(rootAlphaFoldBtn).toHaveAttribute('aria-expanded', 'true')
  await rootAlphaFoldBtn.click()

  // Entire root + nested replies fold into a crisp 1-line summary strip, retaining focus on [+].
  const alphaStrip = alphaBranch.locator('.thread-folded-strip')
  const expandAlphaBtn = alphaBranch.getByRole('button', {
    name: 'Expand conversation',
    exact: true,
  })
  await expect(alphaStrip).toBeVisible()
  await expect(expandAlphaBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(expandAlphaBtn).toBeFocused()
  await expect(expandAlphaBtn).toHaveText('[+]')
  await expect(alphaStrip).toContainText('Thread Alpha: initial scheduler invariant')
  await expect(alphaStrip).toContainText('(2 replies)')
  await expect(alphaBranch.locator('article.message')).toHaveCount(0)
  await expect(alphaBranch.locator('.thread-nested')).toHaveCount(0)
  const stripBox = await alphaStrip.boundingBox()
  expect(stripBox).not.toBeNull()
  expect(stripBox!.height).toBeLessThanOrEqual(52)

  // Clicking anywhere on the 1-line strip (e.g. its horizontal midpoint over the snippet)
  // triggers the stretched [+] button, expands full body + replies, and returns focus to [−].
  await page.mouse.click(stripBox!.x + stripBox!.width / 2, stripBox!.y + stripBox!.height / 2)
  await expect(rootAlphaFoldBtn).toBeVisible()
  await expect(rootAlphaFoldBtn).toBeFocused()
  await expect(alphaBranch.locator('.thread-nested')).toHaveCount(2)

  // Nested branch [−] / [+] folding hides nested body + grandchild consistently.
  const nestedBranch = alphaBranch.locator(`.thread-nested[data-message-id="${alphaReply1.id}"]`)
  await nestedBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Fold conversation', exact: true })
    .click()
  const nestedStrip = nestedBranch.locator('.thread-folded-strip')
  const expandNestedBtn = nestedBranch.getByRole('button', {
    name: 'Expand conversation',
    exact: true,
  })
  await expect(nestedStrip).toContainText('(1 reply)')
  await expect(expandNestedBtn).toBeFocused()
  await expect(nestedBranch.locator('.thread-nested')).toHaveCount(0)
  await expandNestedBtn.click()
  await expect(nestedBranch.locator('.thread-nested')).toHaveCount(1)

  // Fold all collapses every top-level conversation to 1-line strips and shifts focus to Expand all.
  const foldAllBtn = page.getByRole('button', { name: 'Fold all', exact: true })
  const expandAllBtn = page.getByRole('button', { name: 'Expand all', exact: true })
  await foldAllBtn.click()
  await expect(foldAllBtn).toBeDisabled()
  await expect(expandAllBtn).toBeEnabled()
  await expect(expandAllBtn).toBeFocused()
  await expect(page.locator('.thread-branch.thread-root .thread-folded-strip')).toHaveCount(3)
  await expect(page.locator('article.message')).toHaveCount(0)

  // Open only Alpha: its nested replies are already expanded (not double-folded).
  await alphaBranch.getByRole('button', { name: 'Expand conversation', exact: true }).click()
  await expect(alphaBranch.locator('article.message')).toHaveCount(3)
  await expect(
    page.locator(`.thread-branch.thread-root[data-message-id="${beta.id}"] .thread-folded-strip`),
  ).toBeVisible()

  // Expand all restores every remaining conversation cleanly and shifts focus back to Fold all.
  await expandAllBtn.click()
  await expect(expandAllBtn).toBeDisabled()
  await expect(foldAllBtn).toBeEnabled()
  await expect(foldAllBtn).toBeFocused()
  await expect(page.locator('.thread-folded-strip')).toHaveCount(0)
  await expect(page.locator('article.message')).toHaveCount(5)

  // Rail-collapsing in Threaded mode must NOT inconsistently enable Chronological Expand all.
  await alphaBranch.locator('> .thread-children > button.thread-rail').click()
  await expect(expandAllBtn).toBeEnabled()
  await page.getByRole('button', { name: 'Chronological', exact: true }).click()
  await expect(expandAllBtn).toBeDisabled()
  await page.getByRole('button', { name: 'Threaded', exact: true }).click()
  await expect(expandAllBtn).toBeEnabled()
  await expandAllBtn.click()
})

test('long messages clamp cleanly with Show more/Show less while short messages stay untouched, and per-page pagination, mobile 390px, and WCAG 2.1 AA pass', async ({
  page,
}) => {
  await enterDemo(page)
  const { workspace } = await createIsolatedWorkspace(page, 'Compact clamp and pagination E2E')

  const longLines = Array.from(
    { length: 16 },
    (_, i) =>
      `Line ${i + 1}: Detailed scheduler analysis covering epoch fencing, lease renewal latency, and checkpoint verification bounds.`,
  ).join('\n\n')
  expect(longLines.length).toBeGreaterThan(600)

  const shortMsg = await postMessage(page, workspace.id, 'Conversation 1: Short message body.')
  const longMsg = await postMessage(page, workspace.id, longLines)
  for (let i = 3; i <= 12; i += 1) {
    await postMessage(page, workspace.id, `Conversation ${i}: Summary point ${i}.`)
  }

  // Also seed a hosted agent + checkpoint + task so we verify a long agent result clamps ONLY
  // its Markdown body while keeping provenance (Trace result + source chips) visible outside clamp.
  const projects = await (await page.request.get('/v1/projects')).json()
  const wsDetail = await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json()
  const agent = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: wsDetail.workspace.project_id ?? projects[0].id,
        name: 'Verbose Analyst',
        handle: `verbose-${Date.now().toString(36).slice(-4)}`,
        execution_mode: 'hosted',
        policy: 'auto',
      },
    })
  ).json()
  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Verbose check baseline',
        summary: 'Checkpoint for verifying long agent response clamping.',
        files: [{ path: 'notes.md', content: '# Notes\nLease epoch notes.\n' }],
      },
    })
  ).json()
  const cp = await (
    await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
      headers: { ...headers, 'Idempotency-Key': `compact-cp-${Date.now()}` },
      data: { manifest_sha256: draft.draft.manifest_sha256 },
    })
  ).json()
  const reqRes = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': `compact-req-${Date.now()}` },
      data: {
        title: 'Verbose agent check',
        body: 'Produce a detailed analysis.',
        checkpoint_id: cp.id,
        target_kind: 'agent',
        target_id: agent.id,
        parent_message_id: shortMsg.id,
      },
    })
  ).json()
  await expect
    .poll(
      async () => (await (await page.request.get(`/v1/tasks/${reqRes.task.id}`)).json()).status,
      { timeout: 25000 },
    )
    .toBe('succeeded')

  await page.route(`**/v1/workspaces/${workspace.id}`, async (route) => {
    const response = await route.fetch()
    const payload = await response.json()
    for (const msg of payload.messages ?? []) {
      if (msg.actor_kind === 'agent' && msg.intent === 'result') {
        msg.body = `${msg.body}\n\n${longLines}`
      }
    }
    await route.fulfill({ response, json: payload })
  })

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)

  // 1. Short message has zero clamp and zero Show more button.
  const shortCard = page.locator(`article.message[data-message-id="${shortMsg.id}"]`)
  await expect(shortCard).toBeVisible()
  await expect(shortCard.locator('.message-markdown-clamped')).toHaveCount(0)
  await expect(shortCard.locator('.message-expand-btn')).toHaveCount(0)

  // 1b. Long agent result nested under shortMsg clamps ONLY its Markdown while keeping provenance visible.
  const agentCard = page.locator('article.message.message-agent.message-result').first()
  await expect(agentCard).toBeVisible()
  const agentClampedWrap = agentCard.locator('.message-markdown-wrap')
  await expect(agentClampedWrap).toHaveClass(/message-markdown-clamped/)
  const agentClampedBox = await agentClampedWrap.boundingBox()
  expect(agentClampedBox).not.toBeNull()
  expect(agentClampedBox!.height).toBeLessThanOrEqual(260)
  await expect(agentCard.locator('.message-provenance')).toBeVisible()
  await expect(agentCard.getByRole('button', { name: 'Trace result' })).toBeVisible()
  await agentCard.locator('button.message-expand-btn').click()
  await expect(agentClampedWrap).not.toHaveClass(/message-markdown-clamped/)
  await expect(agentCard.locator('button.message-expand-btn')).toHaveText('Show less')
  await agentCard.locator('button.message-expand-btn').click()
  await expect(agentClampedWrap).toHaveClass(/message-markdown-clamped/)

  // 2. Long message clamps cleanly by default (height <= 260px), keeps Reply outside clamp,
  // expands on Show more, and clamps back on Show less.
  const longCard = page.locator(`article.message[data-message-id="${longMsg.id}"]`)
  await expect(longCard).toBeVisible()
  const clampedWrap = longCard.locator('.message-markdown-wrap')
  await expect(clampedWrap).toHaveClass(/message-markdown-clamped/)
  const clampedBox = await clampedWrap.boundingBox()
  expect(clampedBox).not.toBeNull()
  expect(clampedBox!.height).toBeLessThanOrEqual(260)
  await expect(longCard.getByRole('button', { name: 'Reply', exact: true })).toBeVisible()

  const expandBodyBtn = longCard.locator('button.message-expand-btn')
  await expect(expandBodyBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(expandBodyBtn).toContainText('Show more')
  await expandBodyBtn.click()

  await expect(clampedWrap).not.toHaveClass(/message-markdown-clamped/)
  await expect(expandBodyBtn).toHaveAttribute('aria-expanded', 'true')
  await expect(expandBodyBtn).toHaveText('Show less')
  const expandedBox = await clampedWrap.boundingBox()
  expect(expandedBox).not.toBeNull()
  expect(expandedBox!.height).toBeGreaterThan(320)

  await expandBodyBtn.click()
  await expect(clampedWrap).toHaveClass(/message-markdown-clamped/)
  await expect(expandBodyBtn).toHaveAttribute('aria-expanded', 'false')
  const reclampedBox = await clampedWrap.boundingBox()
  expect(reclampedBox!.height).toBeLessThanOrEqual(260)

  // 3. Per-page pagination: 12 top-level conversations show 10 initially with "Showing 1–10 of 12".
  await expect(page.locator('.thread-branch.thread-root')).toHaveCount(10)
  const pagination = page.getByRole('navigation', { name: 'Discussion pagination' })
  await expect(pagination).toContainText('Showing 1–10 of 12 conversations')

  // Axe WCAG 2.1 AA check with clamped long message, folded strip, and pagination footer all visible!
  await shortCard.getByRole('button', { name: 'Fold conversation', exact: true }).click()
  const desktopAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    desktopAxe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical'),
  ).toEqual([])

  // Clicking Show next 10 reveals all 12 conversations and focuses the first newly revealed one (#11).
  await pagination.getByRole('button', { name: 'Show next 10', exact: true }).click()
  await expect(page.locator('.thread-branch.thread-root')).toHaveCount(12)
  await expect(pagination).toContainText('Showing all 12 conversations')
  await expect(page.locator('.thread-branch.thread-root').nth(10)).toBeFocused()

  // Clicking Back to top moves focus to the Discussion toolbar control (not leaving focus at footer).
  await pagination.getByRole('button', { name: 'Back to top', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Threaded', exact: true })).toBeFocused()

  // Changing page size selector back to 10 re-limits to 10; changing to 25 reveals all 12 cleanly.
  const perPageSelect = page.getByRole('combobox', { name: 'Conversations per page' })
  await perPageSelect.selectOption('25')
  await expect(page.locator('.thread-branch.thread-root')).toHaveCount(12)
  await expect(pagination).toHaveCount(0)

  await perPageSelect.selectOption('10')
  await expect(page.locator('.thread-branch.thread-root')).toHaveCount(10)
  await expect(pagination).toContainText('Showing 1–10 of 12 conversations')
  await pagination.getByRole('button', { name: 'Show all (12)', exact: true }).click()
  await expect(page.locator('.thread-branch.thread-root')).toHaveCount(12)

  // 4. Mobile 390x844 (and narrow 320px): zero horizontal overflow + Axe WCAG 2.1 AA pass!
  await page.setViewportSize({ width: 390, height: 844 })
  await perPageSelect.selectOption('10')
  await expect(pagination).toBeVisible()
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
})

test('real rendered clamping avoids false clamps on 10 short lines and long URLs, and keyboard Tab expands clamped Markdown links safely', async ({
  page,
}) => {
  await enterDemo(page)
  const { workspace } = await createIsolatedWorkspace(page, 'Real rendered clamp & keyboard E2E')

  // 10 short lines separated by single \n collapse to 1 short paragraph in GFM (~24px) -> zero clamp!
  const tenShortLines = 'a\nb\nc\nd\ne\nf\ng\nh\ni\nj'
  // Short link label with a 600-char URL renders to 1 line (~24px) -> zero clamp!
  const shortLinkLongUrl = `[Spec link](https://example.org/spec/${'x'.repeat(600)})`
  // Genuinely tall Markdown with a link at the bottom (> 228px) -> clamps, and keyboard focus expands it!
  const tallWithBottomLink = [
    ...Array.from(
      { length: 14 },
      (_, i) =>
        `Paragraph ${i + 1}: Lease fencing verifies monotonic epochs across disconnected runners before accepting results.`,
    ),
    '[Bottom reference](https://example.org/bottom-ref)',
  ].join('\n\n')

  const shortLinesMsg = await postMessage(page, workspace.id, tenShortLines)
  const longUrlMsg = await postMessage(page, workspace.id, shortLinkLongUrl)
  const tallLinkMsg = await postMessage(page, workspace.id, tallWithBottomLink)

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)

  // Wait for lazy Markdown to render inside all 3 cards.
  const shortLinesCard = page.locator(`article.message[data-message-id="${shortLinesMsg.id}"]`)
  const longUrlCard = page.locator(`article.message[data-message-id="${longUrlMsg.id}"]`)
  const tallLinkCard = page.locator(`article.message[data-message-id="${tallLinkMsg.id}"]`)
  await expect(shortLinesCard.locator('.markdown')).toBeVisible()
  await expect(longUrlCard.locator('.markdown a')).toBeVisible()
  await expect(tallLinkCard.locator('.markdown a')).toBeAttached()

  // Neither 10-short-line paragraph nor long-URL short link is falsely clamped or faded.
  await expect(shortLinesCard.locator('.message-markdown-clamped')).toHaveCount(0)
  await expect(shortLinesCard.locator('.message-expand-btn')).toHaveCount(0)
  await expect(longUrlCard.locator('.message-markdown-clamped')).toHaveCount(0)
  await expect(longUrlCard.locator('.message-expand-btn')).toHaveCount(0)

  // Tall message starts clamped; keyboard Tabbing into the link inside expands it cleanly!
  const tallWrap = tallLinkCard.locator('.message-markdown-wrap')
  const tallToggle = tallLinkCard.locator('button.message-expand-btn')
  await expect(tallWrap).toHaveClass(/message-markdown-clamped/)
  await expect(tallToggle).toHaveAttribute('aria-expanded', 'false')

  // Focus the fold button right before the markdown body, then press Tab onto the link inside.
  await tallLinkCard.getByRole('button', { name: 'Fold conversation', exact: true }).focus()
  await page.keyboard.press('Tab')
  const bottomLink = tallLinkCard.getByRole('link', { name: 'Bottom reference', exact: true })
  await expect(bottomLink).toBeFocused()
  await expect(tallWrap).not.toHaveClass(/message-markdown-clamped/)
  await expect(tallToggle).toHaveAttribute('aria-expanded', 'true')
  await expect(tallToggle).toHaveText('Show less')
  expect(await tallWrap.evaluate((el) => el.scrollTop)).toBe(0)

  // Collapsing back via Show less re-clamps and keeps scrollTop === 0.
  await tallToggle.click()
  await expect(tallWrap).toHaveClass(/message-markdown-clamped/)
  expect(await tallWrap.evaluate((el) => el.scrollTop)).toBe(0)
})

test('cumulative message cache preserves displaced messages across 301 -> load-older -> 302 live refresh, shows fallback task link, and surfaces live activity jump', async ({
  page,
}) => {
  await enterDemo(page)
  const { workspace } = await createIsolatedWorkspace(page, 'Cumulative 301-302 cache E2E')

  const baseTime = 1700000000
  const allSynthetic: Message[] = Array.from({ length: 302 }, (_, idx) => {
    const n = idx + 1
    return {
      id: `msg-${String(n).padStart(4, '0')}`,
      created_at: baseTime + n,
      workspace_id: workspace.id,
      actor_kind: 'human',
      actor_id: '',
      on_behalf_of: '',
      body: `Historical conversation #${n}`,
      intent: n === 1 ? 'question' : 'message',
      recipients: [],
      checkpoint_id: null,
      task_id: n === 1 ? 'archived-historical-task-1' : null,
      request_id: null,
      reply_to: null,
      parent_message_id: null,
      provenance: {},
    }
  })

  let liveVersion: 'v1' | 'v2' = 'v1'

  await page.route(`**/v1/workspaces/${workspace.id}`, async (route) => {
    const response = await route.fetch()
    const payload = await response.json()
    const ownerId: string = payload.workspace.owner_id
    const windowMessages = (
      liveVersion === 'v1' ? allSynthetic.slice(1, 301) : allSynthetic.slice(2, 302)
    ).map((m) => ({ ...m, actor_id: ownerId, on_behalf_of: ownerId }))
    payload.messages = windowMessages
    await route.fulfill({ response, json: payload })
  })

  await page.route(`**/v1/workspaces/${workspace.id}/messages*`, async (route) => {
    const wsRes = await page.request.get(`/v1/workspaces/${workspace.id}`)
    const wsJson = await wsRes.json()
    const ownerId: string = wsJson.workspace.owner_id
    const oldest = [{ ...allSynthetic[0], actor_id: ownerId, on_behalf_of: ownerId }]
    await route.fulfill({ status: 200, contentType: 'application/json', json: oldest })
  })

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)

  // Initial server window: 300 messages (m2..m301) + Load older messages button visible.
  const pagination = page.getByRole('navigation', { name: 'Discussion pagination' })
  await expect(pagination).toContainText('of 300 conversations')
  const loadOlderBtn = pagination.getByRole('button', { name: 'Load older messages', exact: true })
  await expect(loadOlderBtn).toBeVisible()

  // Click Load older messages -> fetches m1 -> total becomes 301 (m1..m301), m1 is visible with fallback Open work item button!
  await loadOlderBtn.click()
  await expect(pagination).toContainText('of 301 conversations')
  await expect(loadOlderBtn).toHaveCount(0)
  const msg1Card = page.locator('article.message[data-message-id="msg-0001"]')
  await expect(msg1Card).toBeVisible()
  await expect(msg1Card.locator('.inline-task')).toContainText('Open work item')

  // Live refresh delivers m302 (server window slides to m3..m302, displacing m2!)
  // Trigger a real server event so /wait wakes TanStack Query immediately without relying on staleTime.
  // Cache MUST keep m1 AND m2 AND add m302 -> truthful total 302 with ZERO gap!
  liveVersion = 'v2'
  await postMessage(page, workspace.id, 'Live refresh wake-up event', undefined, 'wake-302')
  await expect(pagination).toContainText('of 302 conversations')
  await expect(page.locator('article.message[data-message-id="msg-0001"]')).toBeVisible()
  await expect(page.locator('article.message[data-message-id="msg-0002"]')).toBeVisible()

  // Because m302 arrived off-page in Oldest-first mode, New activity · Jump to latest appears and jumps straight to m302!
  const jumpLatestBtn = page.getByRole('button', {
    name: 'New activity · Jump to latest',
    exact: true,
  })
  await expect(jumpLatestBtn).toBeVisible()
  await jumpLatestBtn.click()
  await expect(page.locator('article.message[data-message-id="msg-0302"]')).toBeVisible()
  await expect(jumpLatestBtn).toHaveCount(0)
})

test('unified post-submission reveal handles Chronological reply, Threaded Newest->Oldest reply, Fold-all + More-options modal reply, and ordinary post', async ({
  page,
}) => {
  await enterDemo(page)
  const { project, workspace } = await createIsolatedWorkspace(page, 'Unified reveal 4-case E2E')
  await page.request.post('/v1/agents', {
    headers,
    data: {
      project_id: project.id,
      name: 'Reveal Analyst',
      handle: `rev-${Date.now().toString(36).slice(-4)}`,
      execution_mode: 'hosted',
      policy: 'auto',
    },
  })
  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Reveal baseline',
        summary: 'Baseline for modal submission reveal check.',
        files: [{ path: 'spec.md', content: '# Spec\nReveal test.\n' }],
      },
    })
  ).json()
  await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
    headers: { ...headers, 'Idempotency-Key': `reveal-cp-${Date.now()}` },
    data: { manifest_sha256: draft.draft.manifest_sha256 },
  })

  const roots: Message[] = []
  for (let i = 1; i <= 12; i += 1) {
    roots.push(await postMessage(page, workspace.id, `Root topic #${i}`, undefined, `root-${i}`))
  }

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)
  const textbox = page.getByRole('textbox', { name: 'Write a message or request' })

  // Case 1: Chronological Oldest-first reply to msg 1 on 12-msg list (showing 1-10) -> reply #13 revealed!
  await page.getByRole('button', { name: 'Chronological', exact: true }).click()
  await expect(page.locator('.chronological-item')).toHaveCount(10)
  await page
    .locator(`article.message[data-message-id="${roots[0].id}"]`)
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await textbox.fill('Case 1 chrono reply to root 1')
  await page.getByRole('button', { name: 'Send reply', exact: true }).click()
  await expect(
    page.locator('article.message', { hasText: 'Case 1 chrono reply to root 1' }),
  ).toBeVisible()

  // Case 2: Threaded Newest -> click Reply on root 12 -> switch to Oldest (root 12 off-page beyond 1-10) -> send reply -> revealed!
  await page.getByRole('button', { name: 'Threaded', exact: true }).click()
  await page.getByRole('button', { name: 'Newest first', exact: true }).click()
  await page
    .locator(`article.message[data-message-id="${roots[11].id}"]`)
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await page.getByRole('button', { name: 'Oldest first', exact: true }).click()
  await expect(page.locator('.thread-branch.thread-root')).toHaveCount(10)
  await textbox.fill('Case 2 threaded reply to off-page root 12')
  await page.getByRole('button', { name: 'Send reply', exact: true }).click()
  await expect(
    page.locator('article.message', { hasText: 'Case 2 threaded reply to off-page root 12' }),
  ).toBeVisible()

  // Case 3: Fold all + More options modal reply to root 1 -> root 1 unfolds and modal request is visible!
  await page
    .locator(`article.message[data-message-id="${roots[0].id}"]`)
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await page.getByRole('button', { name: 'Fold all', exact: true }).click()
  await expect(page.locator('article.message')).toHaveCount(0)
  await page.getByRole('button', { name: 'More options', exact: true }).click()
  const modal = page.getByRole('dialog', { name: 'Make the next handoff clear.' })
  await modal.getByLabel('Request title').fill('Case 3 modal folded reply')
  await modal
    .getByLabel('Goal & expected outcome')
    .fill('Case 3 modal reply body under folded root 1.')
  await modal.getByRole('button', { name: 'Hand off work', exact: true }).click()
  await expect(modal).toHaveCount(0)
  const taskDrawer = page.getByRole('dialog', { name: 'The handoff, in detail.' })
  await expect(taskDrawer).toBeVisible()
  await taskDrawer.getByRole('button', { name: 'Close dialog' }).click()
  await expect(taskDrawer).toHaveCount(0)
  await expect(
    page.locator('article.message:not(.message-agent)', {
      hasText: 'Case 3 modal reply body under folded root 1.',
    }),
  ).toBeVisible()

  // Case 4: Ordinary top-level post in Oldest-first while paginated at 10 -> revealed cleanly!
  await page.getByRole('button', { name: 'Expand all', exact: true }).click()
  await page.getByRole('combobox', { name: 'Conversations per page' }).selectOption('10')
  await expect(page.locator('.thread-branch.thread-root')).toHaveCount(10)
  await textbox.fill('Case 4 ordinary top-level conversation #13')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(
    page.locator('article.message', { hasText: 'Case 4 ordinary top-level conversation #13' }),
  ).toBeVisible()
})

test('narrow 320px and 390px folded strips at depth 4 keep both snippet and reply count readable with a 26-char handle and zero overflow', async ({
  page,
}) => {
  await enterDemo(page)
  const { workspace } = await createIsolatedWorkspace(page, 'Narrow depth-4 folded strip E2E')

  let parentId: string | undefined
  let depth4Id = ''
  for (let depth = 0; depth <= 5; depth += 1) {
    const msg = await postMessage(
      page,
      workspace.id,
      `Depth ${depth} folded summary snippet verification message`,
      parentId,
      `narrow-d${depth}`,
    )
    if (depth === 4) depth4Id = msg.id
    parentId = msg.id
  }

  // Override owner handle to a 26-character handle to stress narrow folded strips.
  await page.route(`**/v1/workspaces/${workspace.id}`, async (route) => {
    const response = await route.fetch()
    const payload = await response.json()
    const ownerId: string = payload.workspace.owner_id
    for (const principal of payload.principals ?? []) {
      if (principal.id === ownerId) {
        principal.handle = 'twenty-six-char-handle-xyz'
      }
    }
    await route.fulfill({ response, json: payload })
  })

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)
  const depth4Branch = page.locator(`.thread-branch[data-message-id="${depth4Id}"]`)
  await depth4Branch
    .locator('> article.message')
    .getByRole('button', { name: 'Fold conversation', exact: true })
    .click()

  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 740 })
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }))
    expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.innerWidth)

    const snippetBox = await depth4Branch.locator('.thread-folded-snippet').boundingBox()
    const repliesBox = await depth4Branch.locator('.thread-folded-replies').boundingBox()
    expect(snippetBox, `snippet box at ${width}px`).not.toBeNull()
    expect(repliesBox, `replies box at ${width}px`).not.toBeNull()
    expect(snippetBox!.width).toBeGreaterThanOrEqual(20)
    expect(repliesBox!.width).toBeGreaterThanOrEqual(24)
    expect(repliesBox!.x + repliesBox!.width).toBeLessThanOrEqual(width)
  }
})
