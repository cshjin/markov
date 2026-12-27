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

  // Collapse via clicking the vertical Reddit-style thread rail, then expand back.
  await rootBranch.locator('> .thread-children > button.thread-rail').click()
  await expect(rootToggle).toHaveText('+ 2 replies')
  await rootToggle.click()
  await expect(childBranch).toBeVisible()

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

  // Agent result must automatically nest directly inside the request branch (depth 2).
  const nestedAgentResult = requestBranch.locator(
    '> .thread-children > .thread-children-list > .thread-branch[data-depth="2"] > article.message.message-result',
  )
  await expect(nestedAgentResult).toBeVisible({ timeout: 25000 })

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
