import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

async function expectNoSeriousA11yViolations(page: Page, scope?: string) {
  const builder = new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
  if (scope) builder.include(scope)
  const results = await builder.analyze()
  const serious = results.violations
    .filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .map((v) => ({ rule: v.id, impact: v.impact, nodes: v.nodes.map((n) => n.target.join(' ')) }))
  expect(serious).toEqual([])
}

async function enterDemo(page: Page, persona: 'john' | 'jane' = 'john') {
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

test('onboarding hide persists across reload without localStorage and can be restored', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  await enterDemo(page, 'john')
  const projects = await (await page.request.get('/v1/projects')).json()
  const projectId = projects[0].id as string

  try {
    const setup = page.getByRole('region', { name: 'Setup progress' })
    await expect(setup).toBeVisible()

    // Explicitly wait for PUT /onboarding/visibility to commit before wiping localStorage/reloading
    const hidePut = page.waitForResponse(
      (res) =>
        res.url().includes(`/v1/projects/${projectId}/onboarding/visibility`) &&
        res.request().method() === 'PUT' &&
        res.ok(),
    )
    await setup.getByRole('button', { name: 'Hide', exact: true }).click()
    await hidePut
    await expect(setup).toBeHidden()

    // Wipe localStorage completely and reload — hidden state MUST persist from server!
    await page.evaluate(() => window.localStorage.clear())
    await page.reload()
    await expect(
      page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
    ).toBeVisible()
    await expect(page.getByRole('region', { name: 'Setup progress' })).toBeHidden()

    const serverOnboarding = await (
      await page.request.get(`/v1/projects/${projectId}/onboarding`)
    ).json()
    expect(serverOnboarding.onboarding_hidden).toBe(true)

    // Restore from Get started page and confirm Home shows the setup card again
    await page.getByRole('link', { name: 'Get started' }).first().click()
    await expect(page.getByRole('heading', { name: 'Get started', exact: true })).toBeVisible()
    const showPut = page.waitForResponse(
      (res) =>
        res.url().includes(`/v1/projects/${projectId}/onboarding/visibility`) &&
        res.request().method() === 'PUT' &&
        res.ok(),
    )
    await page.getByRole('button', { name: 'Show card on Home', exact: true }).click()
    await showPut
    await expect(page.getByRole('button', { name: 'Show card on Home', exact: true })).toBeHidden()

    await page.getByRole('link', { name: 'Home', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Setup progress' })).toBeVisible()
  } finally {
    // Always leave demo user in clean default state for subsequent specs
    await page.request.put(`/v1/projects/${projectId}/onboarding/visibility`, {
      headers: { 'X-Markov-Client': 'web' },
      data: { hidden: false },
    })
  }

  expect(errors).toEqual([])
})

test('grouped Today inbox digest, Agent Audit drawer, and Project Outcomes pass WCAG 2.1 AA', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  await enterDemo(page, 'john')

  // Create isolated test fixtures inside this spec so we never collide with collaboration.spec.ts
  // (which resolves the seeded "Compare lease-expiry policies" approval in the shared E2E DB).
  const suffix = Date.now().toString(36)
  const me = await (await page.request.get('/v1/me')).json()
  const projects = await (await page.request.get('/v1/projects')).json()
  const projectId = projects[0].id as string
  const project = await (await page.request.get(`/v1/projects/${projectId}`)).json()
  const ws = project.workspaces[0]
  const wsDetail = await (await page.request.get(`/v1/workspaces/${ws.id}`)).json()
  const cpId = wsDetail.workspace.current_checkpoint_id as string
  const seededAgent = project.agents.find((a: { handle: string }) => a.handle === 'john-agent')

  // 1) Fresh manual-policy agent + approval request -> guaranteed needs_approval item
  const manualAgentRes = await page.request.post('/v1/agents', {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      project_id: projectId,
      name: `Manual E2E ${suffix}`,
      handle: `manual-${suffix}`,
      execution_mode: 'hosted',
      policy: 'manual',
    },
  })
  expect(manualAgentRes.ok(), await manualAgentRes.text()).toBeTruthy()
  const manualAgent = await manualAgentRes.json()
  const approvalTitle = `E2E approval check ${suffix}`
  const approvalReq = await page.request.post(`/v1/workspaces/${ws.id}/requests`, {
    headers: { 'X-Markov-Client': 'web', 'Idempotency-Key': `e2e-approval-${suffix}` },
    data: {
      title: approvalTitle,
      body: 'Require explicit manifest approval before executing.',
      checkpoint_id: cpId,
      target_kind: 'agent',
      target_id: manualAgent.id,
      kind: 'analysis',
    },
  })
  expect(approvalReq.ok(), await approvalReq.text()).toBeTruthy()

  // 2) Fresh human decision request addressed to John -> guaranteed needs_decision item
  const decisionTitle = `E2E decision check ${suffix}`
  const decisionReq = await page.request.post(`/v1/workspaces/${ws.id}/requests`, {
    headers: { 'X-Markov-Client': 'web', 'Idempotency-Key': `e2e-decision-${suffix}` },
    data: {
      title: decisionTitle,
      body: 'Please record a fresh decision for this E2E check.',
      checkpoint_id: cpId,
      target_kind: 'human',
      target_id: me.user.id,
      kind: 'decision',
    },
  })
  expect(decisionReq.ok(), await decisionReq.text()).toBeTruthy()

  // 3) Fresh connector agent + completed unpriced task -> guaranteed awaiting_review + >= usage
  const connAgentRes = await page.request.post('/v1/agents', {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      project_id: projectId,
      name: `Unpriced E2E ${suffix}`,
      handle: `unpriced-${suffix}`,
      execution_mode: 'connector',
    },
  })
  expect(connAgentRes.ok(), await connAgentRes.text()).toBeTruthy()
  const connAgent = await connAgentRes.json()
  const enrollment = await (
    await page.request.post(`/v1/agents/${connAgent.id}/enrollments`, {
      headers: { 'X-Markov-Client': 'web' },
    })
  ).json()
  const enrolled = await (
    await page.request.post('/v1/runners/enroll', {
      headers: { 'X-Markov-Client': 'web' },
      data: {
        enrollment_token: enrollment.enrollment_token,
        name: `E2E runner ${suffix}`,
        platform: 'Linux e2e',
        adapter: 'openai',
      },
    })
  ).json()
  const unpricedTitle = `E2E unpriced check ${suffix}`
  const reqRes = await page.request.post(`/v1/workspaces/${ws.id}/requests`, {
    headers: { 'X-Markov-Client': 'web', 'Idempotency-Key': `e2e-outcomes-${suffix}` },
    data: {
      title: unpricedTitle,
      body: 'Verify honest lower-bound usage and awaiting_review digest bucket.',
      checkpoint_id: cpId,
      target_kind: 'agent',
      target_id: connAgent.id,
      kind: 'analysis',
    },
  })
  expect(reqRes.ok(), await reqRes.text()).toBeTruthy()
  const claimed = await (
    await page.request.post(`/v1/runners/${enrolled.runner.id}/claim`, {
      headers: { Authorization: `Bearer ${enrolled.token}` },
    })
  ).json()
  const submitted = await page.request.post(
    `/v1/tasks/${claimed.task.id}/attempts/${claimed.attempt.id}/result`,
    {
      headers: { Authorization: `Bearer ${enrolled.token}` },
      data: {
        epoch: claimed.attempt.epoch,
        input_manifest_sha256: claimed.task.manifest_sha256,
        result: {
          summary: 'Completed E2E unpriced task.',
          citations: ['checkpoint'],
          unknowns: [],
          evidence: {
            provider: 'openai',
            model: 'local-model',
            input_tokens: 250,
            output_tokens: 80,
            cost_usd: null,
          },
        },
      },
    },
  )
  expect(submitted.ok(), await submitted.text()).toBeTruthy()

  // Verify grouped "Today" Inbox Digest displays all 4 explicit sections + fresh isolated items
  await page.getByRole('link', { name: /^Inbox/ }).click()
  await expect(page.getByRole('heading', { name: 'Inbox', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Needs approval/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Needs your decision/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Awaiting review/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /FYI/ })).toBeVisible()

  const approvalSection = page
    .locator('section.inbox-digest-group')
    .filter({ has: page.getByRole('heading', { name: /Needs approval/ }) })
  const decisionSection = page
    .locator('section.inbox-digest-group')
    .filter({ has: page.getByRole('heading', { name: /Needs your decision/ }) })
  const reviewSection = page
    .locator('section.inbox-digest-group')
    .filter({ has: page.getByRole('heading', { name: /Awaiting review/ }) })

  await expect(
    approvalSection.getByRole('button', { name: new RegExp(`Approval needed: ${approvalTitle}`) }),
  ).toBeVisible()
  await expect(
    decisionSection.getByRole('button', { name: new RegExp(decisionTitle) }),
  ).toBeVisible()
  await expect(
    reviewSection.getByRole('button', { name: new RegExp(`Result ready: ${unpricedTitle}`) }),
  ).toBeVisible()
  await expectNoSeriousA11yViolations(page, '.inbox-page')

  // Filter tab focuses a single bucket cleanly
  await page
    .locator('.inbox-filters')
    .getByRole('button', { name: /^Needs approval/ })
    .click()
  await expect(
    page.getByRole('button', { name: new RegExp(`Approval needed: ${approvalTitle}`) }),
  ).toBeVisible()

  // Verify Agent Audit drawer on People & agents (using opaque cursor + useInfiniteQuery)
  await page.getByRole('link', { name: 'People & agents', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'People & agents', exact: true })).toBeVisible()
  const connCard = page
    .locator('article.agent-card')
    .filter({ has: page.getByRole('heading', { name: `Unpriced E2E ${suffix}` }) })
  await connCard.getByRole('button', { name: 'Audit', exact: true }).click()
  const auditDialog = page.getByRole('dialog')
  await expect(auditDialog).toBeVisible()
  await expect(
    auditDialog.getByRole('heading', { name: `Audit · Unpriced E2E ${suffix}`, exact: true }),
  ).toBeVisible()
  await expect(auditDialog.getByText(/runner credentials are never included/i)).toBeVisible()
  await expect(auditDialog.locator('.audit-timeline li').first()).toBeVisible()
  await expectNoSeriousA11yViolations(page, '.dialog')
  await auditDialog.getByRole('button', { name: 'Close dialog' }).click()
  await expect(auditDialog).toBeHidden()

  // Verify Project Outcomes view (outcomes before volume + >= incomplete usage honesty)
  await page.getByRole('link', { name: 'Outcomes', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Outcomes', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Failure classes/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Outcomes by agent/ })).toBeVisible()
  await expect(page.getByText(/Tasks created in the last 30 days/)).toBeVisible()
  await expect(page.getByText(/Partial \(≥\)/)).toBeVisible()
  await expect(page.getByText(/Usage is a lower bound \(≥\)/)).toBeVisible()
  await expect(page.locator('.outcomes-table')).toContainText(`@${seededAgent.handle}`)
  await expect(page.locator('.outcomes-table')).toContainText(`@${connAgent.handle}`)
  await expectNoSeriousA11yViolations(page, '.outcomes-page')

  // Opening Audit directly from the Outcomes by agent table works too
  const agentRow = page
    .locator('.outcomes-table tbody tr')
    .filter({ hasText: `@${connAgent.handle}` })
  await agentRow.getByRole('button', { name: 'Audit', exact: true }).click()
  await expect(
    page.getByRole('dialog').getByRole('heading', { name: `Audit · Unpriced E2E ${suffix}` }),
  ).toBeVisible()
  await page.getByRole('dialog').getByRole('button', { name: 'Close dialog' }).click()

  expect(errors).toEqual([])
})
