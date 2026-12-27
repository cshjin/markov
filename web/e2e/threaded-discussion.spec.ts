import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { buildMessageTree } from '../src/messageTree'
import type { Message } from '../src/types'

const headers = { 'X-Markov-Client': 'web' }

function makeMessage(
  id: string,
  created_at: number,
  parent_message_id: string | null = null,
): Message {
  return {
    id,
    created_at,
    workspace_id: 'ws1',
    actor_kind: 'human',
    actor_id: 'u1',
    on_behalf_of: 'u1',
    body: `Body ${id}`,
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

test('buildMessageTree groups chronologically, preserves orphans, and breaks cycles safely', () => {
  const tree = buildMessageTree([
    makeMessage('grandchild', 30, 'child'),
    makeMessage('root-b', 40, null),
    makeMessage('child', 20, 'root-a'),
    makeMessage('root-a', 10, null),
    makeMessage('orphan', 25, 'missing-parent-id'),
  ])
  expect(tree.map((n) => n.message.id)).toEqual(['root-a', 'orphan', 'root-b'])
  expect(tree[0].descendantCount).toBe(2)
  expect(tree[0].children.map((n) => n.message.id)).toEqual(['child'])
  expect(tree[0].children[0].children.map((n) => n.message.id)).toEqual(['grandchild'])
  expect(tree[1].parentMissing).toBe(true)

  // Malformed cycle (a <-> b) and self-parent (self -> self) must never loop or drop messages.
  const cyclic = buildMessageTree([
    makeMessage('a', 1, 'b'),
    makeMessage('b', 2, 'a'),
    makeMessage('self', 3, 'self'),
  ])
  expect(cyclic.map((n) => n.message.id)).toEqual(['a', 'self'])
  expect(cyclic[0].children.map((n) => n.message.id)).toEqual(['b'])

  // Explicit parent_message_id: null must NOT fall back to a stale reply_to;
  // only undefined parent_message_id falls back to legacy reply_to.
  const explicitNull: Message = {
    ...makeMessage('stale-reply', 50, null),
    reply_to: 'other-ws-msg',
  }
  const legacyOmitted: Message = { ...makeMessage('legacy-reply', 60, null), reply_to: 'root-a' }
  delete legacyOmitted.parent_message_id
  const mixed = buildMessageTree([makeMessage('root-a', 10, null), explicitNull, legacyOmitted])
  expect(mixed.map((n) => n.message.id)).toEqual(['root-a', 'stale-reply'])
  expect(mixed[1].parentMissing).toBe(false)
  expect(mixed[0].children.map((n) => n.message.id)).toEqual(['legacy-reply'])
})

test('reddit-style threaded discussion supports nested replies, collapse/expand, view toggle, threaded agent work, and WCAG 2.1 AA', async ({
  page,
}) => {
  await enterDemo(page)
  const projects = await (await page.request.get('/v1/projects')).json()
  const tenant = projects[0].tenant_id
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: tenant, name: 'Threaded discussion E2E' },
    })
  ).json()
  await page.request.post('/v1/agents', {
    headers,
    data: {
      project_id: project.id,
      name: 'Thread Analyst',
      handle: 'thread-analyst',
      execution_mode: 'hosted',
      policy: 'auto',
    },
  })
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Threaded discussion tree test',
        goal: 'Verify nested replies, collapse controls, and agent thread nesting.',
      },
    })
  ).json()
  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Initial thread checkpoint',
        summary: 'Design notes for lease fencing.',
        files: [
          {
            path: 'fencing.md',
            content: '# Lease Fencing\nMonotonic epochs reject stale writes after disconnects.\n',
          },
        ],
      },
    })
  ).json()
  await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
    headers,
    data: { manifest_sha256: draft.draft.manifest_sha256 },
  })

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)
  const textbox = page.getByRole('textbox', { name: 'Write a message or request' })

  // 1. Post a top-level topic.
  await textbox.fill('Topic 1: Lease fencing invariants')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  const rootBranch = page.locator('.thread-branch.thread-root').filter({
    hasText: 'Topic 1: Lease fencing invariants',
  })
  await expect(rootBranch).toBeVisible()

  // 2. Reply directly to the topic.
  await rootBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await expect(page.locator('.composer-reply-banner')).toContainText(
    'Topic 1: Lease fencing invariants',
  )
  await textbox.fill('Reply 1: Monotonic epochs stop stale writes')
  await page.getByRole('button', { name: 'Send reply', exact: true }).click()
  const childBranch = rootBranch.locator('.thread-branch[data-depth="1"]').filter({
    hasText: 'Reply 1: Monotonic epochs stop stale writes',
  })
  await expect(childBranch).toBeVisible()

  // 3. Reply to the reply (grandchild at depth 2).
  await childBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await expect(page.locator('.composer-reply-banner')).toContainText(
    'Reply 1: Monotonic epochs stop stale writes',
  )
  await textbox.fill('Reply 1.1: Lost leases move to reconciling')
  await page.getByRole('button', { name: 'Send reply', exact: true }).click()
  const grandchildBranch = childBranch.locator('.thread-branch[data-depth="2"]').filter({
    hasText: 'Reply 1.1: Lost leases move to reconciling',
  })
  await expect(grandchildBranch).toBeVisible()

  // 4. Collapse and expand the root branch using the toggle button (+ 2 replies).
  const rootToggle = rootBranch.locator('> .thread-controls > button.thread-toggle')
  await expect(rootToggle).toHaveText(/Collapse thread \(2 replies\)/)
  await rootToggle.click()
  await expect(rootToggle).toHaveText('+ 2 replies')
  await expect(rootToggle).toHaveAttribute('aria-expanded', 'false')
  await expect(childBranch).toHaveCount(0)
  await expect(grandchildBranch).toHaveCount(0)

  // Expand back via + 2 replies.
  await rootToggle.click()
  await expect(rootToggle).toHaveAttribute('aria-expanded', 'true')
  await expect(childBranch).toBeVisible()
  await expect(grandchildBranch).toBeVisible()

  // Collapse via clicking the vertical Reddit-style thread rail, verify focus restores to toggle button, then expand back.
  await rootBranch.locator('> .thread-children > button.thread-rail').click()
  await expect(rootToggle).toHaveText('+ 2 replies')
  await expect(rootToggle).toBeFocused()
  await rootToggle.click()
  await expect(childBranch).toBeVisible()

  // Keyboard focus restoration for Cancel reply and Jump to composer.
  await rootBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await expect(page.locator('.composer-reply-banner')).toBeVisible()
  await page.getByRole('button', { name: 'Cancel reply', exact: true }).click()
  await expect(page.locator('.composer-reply-banner')).toHaveCount(0)
  await expect(textbox).toBeFocused()
  await page.getByRole('button', { name: 'Jump to composer', exact: true }).click()
  await expect(textbox).toBeFocused()

  // 5. Switch between Threaded and Chronological views.
  await page.getByRole('button', { name: 'Chronological', exact: true }).click()
  await expect(page.locator('.message-list-chronological')).toBeVisible()
  await expect(page.locator('.chronological-item')).toHaveCount(3)
  await expect(
    page.locator('.chronological-item').nth(1).locator('.message-parent-note'),
  ).toContainText('Replying to @')

  // Axe check in Chronological view.
  const chronoAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  const chronoSerious = chronoAxe.violations.filter(
    (v) => v.impact === 'serious' || v.impact === 'critical',
  )
  expect(chronoSerious).toEqual([])

  await page.getByRole('button', { name: 'Threaded', exact: true }).click()
  await expect(page.locator('.message-list-threaded')).toBeVisible()

  // 6. Ask an agent inside the topic thread and verify the agent's result nests directly under the request.
  await rootBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await page.locator('.composer').getByRole('button', { name: 'Ask an agent', exact: true }).click()
  await expect(page.locator('.composer-reply-banner')).toContainText(
    'Topic 1: Lease fencing invariants',
  )
  await textbox.fill('Assess whether epoch fencing handles network partitions.')
  await page.getByRole('button', { name: 'Send threaded request', exact: true }).click()

  const requestBranch = rootBranch.locator('.thread-branch[data-depth="1"]').filter({
    hasText: 'Assess whether epoch fencing handles network partitions.',
  })
  await expect(requestBranch).toBeVisible()
  // Inline agent request resets composer mode back to Message and clears reply banner cleanly.
  await expect(page.locator('.composer-reply-banner')).toHaveCount(0)
  await expect(
    page.locator('.composer-modes').getByRole('button', { name: 'Message', exact: true }),
  ).toHaveClass(/active/)

  // Agent result must automatically nest directly inside the request branch (depth 2).
  const nestedAgentResult = requestBranch.locator(
    '> .thread-children > .thread-children-list > .thread-branch[data-depth="2"] > article.message.message-result',
  )
  await expect(nestedAgentResult).toBeVisible({ timeout: 25000 })

  // More options -> submit clears the shared reply banner immediately.
  await rootBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await expect(page.locator('.composer-reply-banner')).toBeVisible()
  await page.getByRole('button', { name: 'More options', exact: true }).click()
  const modal = page.getByRole('dialog', { name: 'Make the next handoff clear.' })
  await modal.getByLabel('Request title').fill('Modal threaded request')
  await modal
    .getByLabel('Goal & expected outcome')
    .fill('Verify modal submission clears reply state.')
  await modal.getByRole('button', { name: 'Hand off work', exact: true }).click()
  await expect(modal).toHaveCount(0)
  // Close the TaskDrawer opened for the new task so we can inspect Discussion directly.
  await page.keyboard.press('Escape')
  await expect(page.locator('.composer-reply-banner')).toHaveCount(0)

  // 7. Axe WCAG 2.1 AA check in Threaded view (with nested agent result + active reply banner).
  await requestBranch
    .locator('> article.message')
    .getByRole('button', { name: 'Reply', exact: true })
    .click()
  await expect(page.locator('.composer-reply-banner')).toBeVisible()
  const threadedAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  const threadedSerious = threadedAxe.violations.filter(
    (v) => v.impact === 'serious' || v.impact === 'critical',
  )
  expect(threadedSerious).toEqual([])
})

test('deep threads cap visual indentation strictly at depth 4 on desktop and mobile', async ({
  page,
}) => {
  await enterDemo(page)
  const projects = await (await page.request.get('/v1/projects')).json()
  const tenant = projects[0].tenant_id
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: tenant, name: 'Deep thread indent E2E' },
    })
  ).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: { title: 'Deep thread test', goal: 'Verify zero-growth indentation cap.' },
    })
  ).json()

  // Seed an 11-level deep reply chain (depths 0..10).
  let parentId: string | null = null
  for (let depth = 0; depth <= 10; depth += 1) {
    const resp = await page.request.post(`/v1/workspaces/${workspace.id}/messages`, {
      headers: { ...headers, 'Idempotency-Key': `deep-indent-${depth}-${Date.now()}` },
      data: {
        body: `Nested level ${depth} message body for layout check`,
        ...(parentId ? { parent_message_id: parentId } : {}),
      },
    })
    expect(resp.status()).toBe(201)
    parentId = (await resp.json()).id
  }

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)
  await expect(page.locator('.thread-branch[data-depth="10"]')).toBeVisible()

  const measure = async () => {
    const getBox = async (depth: number) => {
      const box = await page
        .locator(`.thread-branch[data-depth="${depth}"] > article.message > .message-body`)
        .boundingBox()
      expect(box, `depth ${depth} boundingBox`).not.toBeNull()
      return box!
    }
    const d0 = await getBox(0)
    const d4 = await getBox(4)
    const d5 = await getBox(5)
    const d10 = await getBox(10)
    expect(d4.x).toBeGreaterThan(d0.x)
    expect(Math.abs(d5.x - d4.x)).toBeLessThan(0.5)
    expect(Math.abs(d10.x - d4.x)).toBeLessThan(0.5)
    return { d0, d4, d5, d10 }
  }

  // Desktop (1440x1000)
  const desktop = await measure()
  expect(desktop.d10.width).toBeGreaterThan(500)

  // Mobile (390x844)
  await page.setViewportSize({ width: 390, height: 844 })
  const mobile = await measure()
  expect(mobile.d10.width).toBeGreaterThan(180)
})
