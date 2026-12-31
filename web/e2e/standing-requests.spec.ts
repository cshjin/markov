import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

async function enterDemo(page: Page, persona = 'john') {
  await page.goto('/')
  await page
    .getByRole('button', {
      name: persona === 'john' ? 'Explore the demo workspace' : /Or join as Jane Doe/,
    })
    .click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

async function expectAccessible(page: Page, selector: string) {
  const result = await new AxeBuilder({ page })
    .include(selector)
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    result.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])
}

test('create, trigger, edit, pause, resume, and cancel a standing request with banner, brief, and accessibility', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  await enterDemo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  const workspaceId = new URL(page.url()).pathname.split('/').pop()!

  // Open Standing requests dialog and create a checkpoint_published rule.
  await page.getByRole('button', { name: /^Standing requests/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expectAccessible(page, 'dialog[open]')

  await dialog.getByRole('button', { name: 'New standing request' }).click()
  await dialog.getByLabel('Request title').fill('Check next checkpoint assumptions')
  await dialog
    .getByLabel('Request body')
    .fill('Inspect every changed source file and list remaining untested assumptions.')
  await dialog.getByLabel('Maximum firings').fill('2')
  await expectAccessible(page, 'dialog[open]')

  await dialog.getByRole('button', { name: 'Create standing request' }).click()
  await expect(dialog.getByText(/Waiting for the next checkpoint/)).toBeVisible()
  await expect(dialog.getByText('0 of 2 used')).toBeVisible()
  await expectAccessible(page, 'dialog[open]')

  // Close dialog -> verify the "Waiting for" banner on the exploration!
  await dialog.getByRole('button', { name: 'Close dialog' }).click()
  const banner = page.getByRole('region', { name: 'Waiting for' })
  await expect(banner).toBeVisible()
  await expect(banner).toContainText('Check next checkpoint assumptions')
  await expectAccessible(page, '.standing-banner')

  // Verify the Brief lists the active rule under "Waiting for".
  await page.getByRole('tab', { name: 'Brief' }).click()
  await expect(page.getByRole('heading', { name: /^Waiting for \(/ })).toBeVisible()
  await expect(page.locator('.brief')).toContainText('Check next checkpoint assumptions')
  await expectAccessible(page, '.brief')

  // Publish a new checkpoint -> off-loop evaluator automatically fires the standing request!
  const draftResp = await page.request.post(`/v1/workspaces/${workspaceId}/checkpoint-drafts`, {
    headers,
    data: {
      title: 'Checkpoint for standing trigger',
      summary: 'Updated scheduler lease retry policy. Nothing was run.',
      files: [{ path: 'lease.md', content: '# Lease policy\nRetry only after reconciliation.' }],
    },
  })
  expect(draftResp.ok()).toBeTruthy()
  const draft = (await draftResp.json()).draft
  const pubResp = await page.request.post(`/v1/checkpoint-drafts/${draft.id}/publish`, {
    headers,
    data: { manifest_sha256: draft.manifest_sha256 },
  })
  expect(pubResp.ok()).toBeTruthy()

  // Wait for the filed task to appear in the Work queue with its "Standing request" badge.
  await page.getByRole('tab', { name: /Work queue/ }).click()
  const filedCard = page
    .locator('.task-card', { hasText: 'Check next checkpoint assumptions' })
    .first()
  await expect(filedCard).toBeVisible({ timeout: 10000 })
  await expect(filedCard).toContainText('Standing request')

  // Open Standing requests dialog -> inspect firing history & immutable versions, then edit -> v2.
  await page.getByRole('button', { name: /^Standing requests/ }).click()
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: 'Inspect' }).first().click()
  await expect(dialog.getByText('1 of 2 used')).toBeVisible()
  const firingSection = dialog.getByRole('region', { name: 'Firing history' })
  await expect(firingSection).toContainText('fired')
  await expect(firingSection.getByRole('button', { name: /Open filed task/ })).toBeVisible()

  // Edit adds immutable v2 without changing earlier firings.
  await dialog.getByRole('button', { name: 'Edit template' }).click()
  await dialog.getByLabel('Request title').fill('Check next checkpoint assumptions v2')
  await dialog.getByRole('button', { name: 'Save new version' }).click()
  const versionsSection = dialog.getByRole('region', { name: 'Immutable versions' })
  await expect(versionsSection).toContainText('v2 · Check next checkpoint assumptions v2')
  await expect(versionsSection).toContainText('v1 · Check next checkpoint assumptions')
  await expectAccessible(page, 'dialog[open]')

  // Pause -> banner disappears; resume -> banner reappears; cancel -> permanently cancelled & no Paused callout.
  await dialog.getByRole('button', { name: 'Pause' }).click()
  await expect(dialog.locator('.status-paused')).toBeVisible()
  await expect(dialog.getByText(/Paused:/)).toBeVisible()
  await dialog.getByRole('button', { name: 'Resume' }).click()
  await expect(dialog.locator('.status-active')).toBeVisible()
  await dialog.getByRole('button', { name: 'Cancel rule' }).click()
  await expect(dialog.locator('.status-cancelled')).toBeVisible()
  await expect(dialog.getByText(/Paused:/)).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Close dialog' }).click()
  await expect(page.getByRole('region', { name: 'Waiting for' })).toHaveCount(0)

  // System rule events in History show "Standing request", never "Team member".
  await page.getByRole('tab', { name: 'History' }).click()
  const firedRow = page
    .locator('.event-row', { hasText: 'Standing request filed: Check next checkpoint assumptions' })
    .first()
  await expect(firedRow).toBeVisible()
  await expect(firedRow.locator('.event-meta')).toContainText('Standing request')
  await expect(firedRow.locator('.event-meta')).not.toContainText('Team member')

  expect(errors).toEqual([])
})
