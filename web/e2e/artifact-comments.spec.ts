import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

async function enterDemo(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

async function expectAccessible(page: Page, selector: string) {
  const result = await new AxeBuilder({ page })
    .include(selector)
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    result.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])
}

test('line-anchored artifact comment never starts work until explicitly promoted, shows TaskDrawer provenance, resolves, and passes Axe WCAG 2.1 AA', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  await enterDemo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await expect(
    page.getByRole('heading', { name: 'Rethinking the task scheduler', exact: true }),
  ).toBeVisible()
  const workspaceId = new URL(page.url()).pathname.split('/').pop()!

  // Record task and request counts BEFORE commenting.
  const beforeResp = await page.request.get(`/v1/workspaces/${workspaceId}`)
  expect(beforeResp.ok()).toBeTruthy()
  const beforeState = await beforeResp.json()
  const initialTaskCount = beforeState.tasks.length
  const initialRequestCount = beforeState.requests.length

  // Open src/lease.py artifact dialog from Overview sources.
  await page.getByRole('button', { name: /src\/lease\.py/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('region', { name: 'Artifact source lines' })).toBeVisible()
  await expect(dialog.getByRole('region', { name: 'Artifact comments' })).toBeVisible()
  await expectAccessible(page, 'dialog[open]')

  // Post a line-anchored comment mentioning @hongwei-agent.
  await dialog.getByLabel('Start line (optional)').fill('1')
  await dialog.getByLabel('End line (optional)').fill('4')
  await dialog
    .getByLabel('Add a comment')
    .fill('@hongwei-agent check lease expiry comparison on lines 1 to 4.')
  await dialog.getByRole('button', { name: 'Post comment' }).click()

  // Verify the comment appears with its L1–L4 line badge and auto-captured quote.
  const commentCard = dialog.locator('.artifact-comment-card', {
    hasText: 'check lease expiry comparison on lines 1 to 4',
  })
  await expect(commentCard).toBeVisible()
  await expect(commentCard).toContainText('L1–L4')
  await expect(commentCard.locator('.artifact-comment-quote')).toBeVisible()
  await expectAccessible(page, 'dialog[open]')

  // STRICT INVARIANT: commenting (even with @mention of an agent) creates ZERO tasks or requests!
  const afterCommentResp = await page.request.get(`/v1/workspaces/${workspaceId}`)
  expect(afterCommentResp.ok()).toBeTruthy()
  const afterCommentState = await afterCommentResp.json()
  expect(afterCommentState.tasks.length).toBe(initialTaskCount)
  expect(afterCommentState.requests.length).toBe(initialRequestCount)

  // Explicitly promote the comment via "Turn into work request…".
  await commentCard.getByRole('button', { name: 'Turn into work request…' }).click()
  const requestDialog = page.getByRole('dialog')
  await expect(requestDialog).toBeVisible()
  await expect(requestDialog).toContainText('Promoting comment on src/lease.py (L1–L4)')
  await expect(requestDialog.getByLabel('Request title')).toHaveValue(/src\/lease\.py \(L1–L4\)/)
  await expect(requestDialog.getByLabel('Based on checkpoint')).toBeDisabled()
  await expectAccessible(page, 'dialog[open]')

  // Edit title slightly and submit through the normal handoff modal.
  await requestDialog
    .getByLabel('Request title')
    .fill('Verify lease expiry boundary on src/lease.py')
  await requestDialog.getByRole('button', { name: 'Hand off work' }).click()

  // TaskDrawer opens automatically and displays the frozen source_comment provenance!
  const drawer = page.getByRole('dialog')
  await expect(drawer).toBeVisible()
  await expect(
    drawer.getByRole('heading', { name: 'Verify lease expiry boundary on src/lease.py' }),
  ).toBeVisible()
  await expect(drawer).toContainText('From comment · src/lease.py (L1–L4)')
  const provenance = drawer.getByRole('region', { name: 'Promoted from artifact comment' })
  await expect(provenance).toBeVisible()
  await expect(provenance).toContainText('src/lease.py · L1–L4')
  await expect(provenance.locator('.artifact-comment-quote')).toBeVisible()
  await expectAccessible(page, 'dialog[open]')

  // Click the frozen artifact link inside TaskDrawer provenance to return to src/lease.py.
  await provenance.getByRole('button', { name: /src\/lease\.py/ }).click()
  const artifactDialog = page.getByRole('dialog', { name: 'src/lease.py' })
  await expect(artifactDialog).toBeVisible()
  const promotedCard = artifactDialog.locator('.artifact-comment-card', {
    hasText: 'check lease expiry comparison on lines 1 to 4',
  })
  await expect(promotedCard).toContainText('Task: Verify lease expiry boundary on src/lease.py')

  // Resolve the comment and verify status updates to Resolved.
  await promotedCard.getByRole('button', { name: 'Resolve' }).click()
  await expect(promotedCard).toContainText('Resolved')
  await expect(promotedCard.getByRole('button', { name: 'Resolve' })).toHaveCount(0)
  await expectAccessible(page, 'dialog[open]')

  expect(errors).toEqual([])
})
