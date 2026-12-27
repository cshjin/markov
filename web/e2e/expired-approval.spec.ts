import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

test('expired approvals disclose expiry in Discussion & TaskDrawer, offer fresh request recovery, and show errors above top-layer dialogs', async ({
  page,
}) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: projects[0].tenant_id, name: 'Expired approval verification' },
    })
  ).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Lease approval lifecycle',
        goal: 'Ensure expired approvals fail visibly and recover cleanly.',
      },
    })
  ).json()
  const preview = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Initial draft',
        summary: 'Draft summary.',
        files: [{ path: 'spec.md', content: '# Lease spec\nManual reconciliation.\n' }],
      },
    })
  ).json()
  const checkpoint = await (
    await page.request.post(`/v1/checkpoint-drafts/${preview.draft.id}/publish`, {
      headers: { ...headers, 'Idempotency-Key': `exp-cp-${Date.now()}` },
      data: { manifest_sha256: preview.draft.manifest_sha256 },
    })
  ).json()
  const agent = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name: 'Manual Reviewer',
        handle: `manual-rev-${Date.now().toString(36).slice(-4)}`,
        execution_mode: 'hosted',
        policy: 'manual',
      },
    })
  ).json()
  const created = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': `exp-req-${Date.now()}` },
      data: {
        title: 'Compare lease-expiry policies',
        body: 'Compare manual reconciliation with automatic retries.',
        checkpoint_id: checkpoint.id,
        target_kind: 'agent',
        target_id: agent.id,
      },
    })
  ).json()
  const taskId: string = created.task.id
  const expiredAt = Math.floor(Date.now() / 1000) - 3600

  // Scenario 1: Approval is already expired on load -> Discussion & TaskDrawer disclose expiry clearly
  await page.route(`**/v1/workspaces/${workspace.id}`, async (route) => {
    const response = await route.fetch()
    const payload = await response.json()
    for (const item of payload.tasks ?? []) {
      if (item.id === taskId && item.approval) {
        item.approval.expires_at = expiredAt
      }
    }
    await route.fulfill({ response, json: payload })
  })
  await page.route(`**/v1/tasks/${taskId}`, async (route) => {
    const response = await route.fetch()
    const payload = await response.json()
    if (payload.approval) {
      payload.approval.expires_at = expiredAt
    }
    payload.readiness = {
      code: 'approval_expired',
      summary: 'The exact action approval has expired.',
      next_action: 'Create a fresh work request for a new approval.',
      checked_at: Date.now() / 1000,
    }
    await route.fulfill({ response, json: payload })
  })

  await page.goto(`/explorations/${workspace.id}?tab=discussion`)
  const taskCard = page.locator('.inline-task', { hasText: 'Compare lease-expiry policies' })
  await expect(taskCard).toBeVisible()
  await expect(taskCard).toContainText('Approval expired')
  await expect(taskCard).toContainText('open to create a fresh request')

  await taskCard.click()
  const drawer = page.getByRole('dialog')
  await expect(drawer).toBeVisible()
  await expect(drawer).toContainText('This approval expired')
  await expect(drawer.getByRole('button', { name: 'Approve this action' })).toHaveCount(0)

  const a11yExpired = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    a11yExpired.violations.filter((v) => ['critical', 'serious'].includes(v.impact ?? '')),
  ).toEqual([])

  await drawer.getByRole('button', { name: 'Create fresh request' }).click()
  const freshDialog = page.getByRole('dialog')
  await expect(freshDialog).toBeVisible()
  await expect(freshDialog).toContainText('Compare lease-expiry policies')
  await page.keyboard.press('Escape')

  // Scenario 2: Approval expires AFTER drawer opens -> 409 APPROVAL_EXPIRED is visible BOTH inline
  // inside TaskDrawer AND in top-layer .toasts (never hidden behind <dialog>.showModal()).
  await page.unroute(`**/v1/workspaces/${workspace.id}`)
  await page.unroute(`**/v1/tasks/${taskId}`)
  await page.route('**/v1/approvals/*/resolve', async (route) => {
    await route.fulfill({
      status: 409,
      contentType: 'application/json',
      json: {
        error: {
          code: 'APPROVAL_EXPIRED',
          message: 'This request has expired. Create a fresh work request.',
        },
      },
    })
  })

  await page.reload()
  await page.locator('.inline-task', { hasText: 'Compare lease-expiry policies' }).click()
  const liveDrawer = page.getByRole('dialog')
  await expect(liveDrawer.getByRole('button', { name: 'Approve this action' })).toBeVisible()
  await liveDrawer.getByRole('button', { name: 'Approve this action' }).click()

  const inlineAlert = liveDrawer.getByRole('alert')
  await expect(inlineAlert).toBeVisible()
  await expect(inlineAlert).toContainText('This request has expired. Create a fresh work request.')
  await expect(inlineAlert.getByRole('button', { name: 'Create fresh request' })).toBeVisible()

  const topLayerToast = page.locator('.toasts .toast-error')
  await expect(topLayerToast).toBeVisible()
  await expect(topLayerToast).toContainText(
    'This request has expired. Create a fresh work request.',
  )
})
