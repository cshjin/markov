import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

async function expectNoSeriousA11yViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  const serious = results.violations
    .filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .map((v) => ({ rule: v.id, impact: v.impact, nodes: v.nodes.map((n) => n.target.join(' ')) }))
  expect(serious).toEqual([])
}

async function setupPendingApprovalTask(page: Page, suffix: string) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: projects[0].tenant_id, name: `Expired approval ${suffix}` },
    })
  ).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: `Lease approval lifecycle ${suffix}`,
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
      headers: { ...headers, 'Idempotency-Key': `exp-cp-${suffix}` },
      data: { manifest_sha256: preview.draft.manifest_sha256 },
    })
  ).json()
  const agent = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name: 'Manual Reviewer',
        handle: `manual-rev-${suffix}`,
        execution_mode: 'hosted',
        policy: 'manual',
      },
    })
  ).json()
  const created = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': `exp-req-${suffix}` },
      data: {
        title: 'Compare lease-expiry policies',
        body: 'Compare manual reconciliation with automatic retries.',
        checkpoint_id: checkpoint.id,
        target_kind: 'agent',
        target_id: agent.id,
      },
    })
  ).json()
  return {
    projectId: project.id as string,
    workspaceId: workspace.id as string,
    taskId: created.task.id as string,
  }
}

test('(a) timestamp-only expiry discloses Approval expired across Discussion, Work queue, and TaskDrawer and opens accurate fresh request copy', async ({
  page,
}) => {
  const pageErrors: string[] = []
  page.on('pageerror', (err) => pageErrors.push(err.message))

  const suffix = `a${Date.now().toString(36).slice(-5)}`
  const { workspaceId, taskId } = await setupPendingApprovalTask(page, suffix)
  const expiredAt = Math.floor(Date.now() / 1000) - 3600

  try {
    // Pure timestamp expiry: no readiness.code = 'approval_expired' on list or detail.
    await page.route(`**/v1/workspaces/${workspaceId}`, async (route) => {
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
      delete payload.readiness
      await route.fulfill({ response, json: payload })
    })

    await page.goto(`/explorations/${workspaceId}?tab=discussion`)
    const taskCard = page.locator('.inline-task', { hasText: 'Compare lease-expiry policies' })
    await expect(taskCard).toBeVisible()
    await expect(taskCard).toContainText('Approval expired')
    await expect(taskCard).not.toContainText('Needs approval')
    await expect(taskCard).toContainText('Approval expired — open to create a fresh request')

    // Work queue cards also show Approval expired instead of Needs approval.
    await page.getByRole('tab', { name: /Work queue/ }).click()
    const queueCard = page.locator('.task-card', { hasText: 'Compare lease-expiry policies' })
    await expect(queueCard).toBeVisible()
    await expect(queueCard).toContainText('Approval expired')
    await expect(queueCard).not.toContainText('Needs approval')

    await queueCard.click()
    const drawer = page.getByRole('dialog')
    await expect(drawer).toBeVisible()
    await expect(drawer.locator('.task-detail-status')).toContainText('Approval expired')
    await expect(drawer.locator('.task-detail-status')).not.toContainText('Needs approval')
    await expect(drawer).toContainText('This approval expired')
    await expect(drawer.getByRole('button', { name: 'Approve this action' })).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: 'Decline' })).toHaveCount(0)

    await expectNoSeriousA11yViolations(page)

    await drawer.getByRole('button', { name: 'Create fresh request' }).click()
    const freshDialog = page.getByRole('dialog')
    await expect(freshDialog).toBeVisible()
    await expect(freshDialog).toContainText('Compare lease-expiry policies')
    await expect(freshDialog).toContainText('expired without running')
    await expect(freshDialog).not.toContainText('earlier result')
    await page.keyboard.press('Escape')
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }

  expect(pageErrors).toEqual([])
})

test('(b) readiness-only expiry with approval: null renders cleanly without crashing', async ({
  page,
}) => {
  const pageErrors: string[] = []
  page.on('pageerror', (err) => pageErrors.push(err.message))

  const suffix = `b${Date.now().toString(36).slice(-5)}`
  const { workspaceId, taskId } = await setupPendingApprovalTask(page, suffix)

  try {
    await page.route(`**/v1/tasks/${taskId}`, async (route) => {
      const response = await route.fetch()
      const payload = await response.json()
      payload.approval = null
      payload.readiness = {
        code: 'approval_expired',
        summary: 'The exact action approval has expired.',
        next_action: 'Create a fresh work request for a new approval.',
        checked_at: Date.now() / 1000,
      }
      await route.fulfill({ response, json: payload })
    })

    await page.goto(`/explorations/${workspaceId}?tab=discussion&task=${taskId}`)
    const drawer = page.getByRole('dialog')
    await expect(drawer).toBeVisible()
    await expect(drawer.locator('.task-detail-status')).toContainText('Approval expired')
    await expect(drawer).toContainText('This approval expired.')
    await expect(drawer.locator('.approval-panel dt', { hasText: 'Approved by' })).toHaveCount(0)
    await expect(drawer.locator('.approval-panel dt', { hasText: 'Valid until' })).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: 'Approve this action' })).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: 'Decline' })).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: 'Create fresh request' })).toBeVisible()
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }

  expect(pageErrors).toEqual([])
})

test('(c) archived exploration suppresses Create fresh request and explains reopening', async ({
  page,
}) => {
  const pageErrors: string[] = []
  page.on('pageerror', (err) => pageErrors.push(err.message))

  const suffix = `c${Date.now().toString(36).slice(-5)}`
  const { workspaceId, taskId } = await setupPendingApprovalTask(page, suffix)
  const expiredAt = Math.floor(Date.now() / 1000) - 3600

  try {
    await page.route(`**/v1/workspaces/${workspaceId}`, async (route) => {
      const response = await route.fetch()
      const payload = await response.json()
      payload.workspace.status = 'archived'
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
        code: 'workspace_archived',
        summary: 'This exploration is archived.',
        next_action: 'The exploration owner can reopen it before queued work resumes.',
        checked_at: Date.now() / 1000,
      }
      await route.fulfill({ response, json: payload })
    })

    await page.goto(`/explorations/${workspaceId}?tab=discussion`)
    const taskCard = page.locator('.inline-task', { hasText: 'Compare lease-expiry policies' })
    await expect(taskCard).toBeVisible()
    await expect(taskCard).toContainText('Approval expired')
    await expect(taskCard).toContainText(
      'Approval expired — reopen this exploration to create a fresh request',
    )

    await taskCard.click()
    const drawer = page.getByRole('dialog')
    await expect(drawer).toBeVisible()
    await expect(drawer).toContainText('This approval expired')
    await expect(drawer).toContainText(
      'Reopen this exploration before creating a fresh work request.',
    )
    await expect(drawer.getByRole('button', { name: 'Create fresh request' })).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: 'Approve this action' })).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: 'Decline' })).toHaveCount(0)
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }

  expect(pageErrors).toEqual([])
})

test('(d) 409 APPROVAL_EXPIRED hides Approve & Decline, renders interactive top-layer toast inside dialog with WCAG 2.1 AA, and fits mobile 390x844', async ({
  page,
}) => {
  const pageErrors: string[] = []
  page.on('pageerror', (err) => pageErrors.push(err.message))

  const suffix = `d${Date.now().toString(36).slice(-5)}`
  const { workspaceId, taskId } = await setupPendingApprovalTask(page, suffix)

  try {
    const standardMessage = 'This request has expired. Create a fresh work request.'
    await page.route('**/v1/approvals/*/resolve', async (route) => {
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        json: {
          error: {
            code: 'APPROVAL_EXPIRED',
            message: standardMessage,
          },
        },
      })
    })

    await page.goto(`/explorations/${workspaceId}?tab=discussion`)
    await page.locator('.inline-task', { hasText: 'Compare lease-expiry policies' }).click()
    const liveDrawer = page.getByRole('dialog')
    await expect(liveDrawer.getByRole('button', { name: 'Approve this action' })).toBeVisible()
    await expect(liveDrawer.getByRole('button', { name: 'Decline' })).toBeVisible()

    const taskRefetch = page.waitForResponse(
      (res) => res.url().includes(`/v1/tasks/${taskId}`) && res.request().method() === 'GET',
    )
    const workspaceRefetch = page.waitForResponse(
      (res) =>
        res.url().endsWith(`/v1/workspaces/${workspaceId}`) && res.request().method() === 'GET',
    )
    await liveDrawer.getByRole('button', { name: 'Approve this action' }).click()
    await Promise.all([taskRefetch, workspaceRefetch])

    // Both Approve and Decline disappear immediately after authoritative 409 APPROVAL_EXPIRED.
    await expect(liveDrawer.getByRole('button', { name: 'Approve this action' })).toHaveCount(0)
    await expect(liveDrawer.getByRole('button', { name: 'Decline' })).toHaveCount(0)
    await expect(liveDrawer.locator('.task-detail-status')).toContainText('Approval expired')

    const inlineAlert = liveDrawer.getByRole('alert')
    await expect(inlineAlert).toBeVisible()
    await expect(inlineAlert).toContainText(standardMessage)
    await expect(inlineAlert.getByRole('button', { name: 'Create fresh request' })).toBeVisible()

    // Toast is portaled inside the open <dialog> so it is interactive and above the dialog backdrop.
    const topLayerToast = liveDrawer.locator('.toasts .toast-error')
    await expect(topLayerToast).toBeVisible()
    await expect(topLayerToast).toContainText(standardMessage)

    // Verify the dismiss button is the topmost hit-target (not inert / not behind <dialog>).
    const dismissButton = topLayerToast.getByRole('button', { name: 'Dismiss notification' })
    const hitMatchesDismiss = await dismissButton.evaluate((btn) => {
      const rect = btn.getBoundingClientRect()
      const topEl = document.elementFromPoint(
        rect.left + rect.width / 2,
        rect.top + rect.height / 2,
      )
      return Boolean(topEl && (topEl === btn || btn.contains(topEl)))
    })
    expect(hitMatchesDismiss).toBe(true)

    // WCAG 2.1 AA audit on the active 409 state (including inline alert and portaled error toast).
    await expectNoSeriousA11yViolations(page)

    // Dismissing the toast via its x button removes ONLY the toast, keeps <dialog> open, and fires ZERO extra network requests.
    const extraRequests: string[] = []
    const recordRequest = (req: { method: () => string; url: () => string }) => {
      const url = req.url()
      if (url.includes('/v1/') && !url.includes('/wait')) {
        extraRequests.push(`${req.method()} ${url}`)
      }
    }
    page.on('request', recordRequest)
    await dismissButton.click()
    await expect(topLayerToast).toHaveCount(0)
    await expect(liveDrawer).toBeVisible()
    await expect(inlineAlert).toBeVisible()
    await page.waitForTimeout(150)
    page.off('request', recordRequest)
    expect(extraRequests).toEqual([])

    // Mobile 390x844 check with a 180+ character unbroken error string: zero horizontal overflow and interactive dismiss.
    const longMessage = `APPROVAL_EXPIRED_${'x'.repeat(180)}`
    await page.unroute('**/v1/approvals/*/resolve')
    await page.route('**/v1/approvals/*/resolve', async (route) => {
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        json: {
          error: {
            code: 'APPROVAL_EXPIRED',
            message: longMessage,
          },
        },
      })
    })

    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto(`/explorations/${workspaceId}?tab=discussion&task=${taskId}`)
    const mobileDrawer = page.getByRole('dialog')
    await expect(mobileDrawer.getByRole('button', { name: 'Approve this action' })).toBeVisible()

    const mobileTaskRefetch = page.waitForResponse(
      (res) => res.url().includes(`/v1/tasks/${taskId}`) && res.request().method() === 'GET',
    )
    await mobileDrawer.getByRole('button', { name: 'Approve this action' }).click()
    await mobileTaskRefetch

    const mobileToast = mobileDrawer.locator('.toasts .toast-error')
    await expect(mobileToast).toBeVisible()
    await expect(mobileToast).toContainText(longMessage)

    const toastBox = await mobileToast.boundingBox()
    expect(toastBox).not.toBeNull()
    expect(toastBox!.x).toBeGreaterThanOrEqual(0)
    expect(toastBox!.x + toastBox!.width).toBeLessThanOrEqual(390)

    const spanOverflow = await mobileToast.locator('> span').evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }))
    expect(spanOverflow.scrollWidth).toBeLessThanOrEqual(spanOverflow.clientWidth + 1)

    await expectNoSeriousA11yViolations(page)

    const mobileExtraRequests: string[] = []
    const recordMobileRequest = (req: { method: () => string; url: () => string }) => {
      const url = req.url()
      if (url.includes('/v1/') && !url.includes('/wait')) {
        mobileExtraRequests.push(`${req.method()} ${url}`)
      }
    }
    page.on('request', recordMobileRequest)
    await mobileToast.getByRole('button', { name: 'Dismiss notification' }).click()
    await expect(mobileToast).toHaveCount(0)
    await expect(mobileDrawer).toBeVisible()
    await page.waitForTimeout(150)
    page.off('request', recordMobileRequest)
    expect(mobileExtraRequests).toEqual([])
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }

  expect(pageErrors).toEqual([])
})
