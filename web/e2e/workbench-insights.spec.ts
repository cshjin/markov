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

test('onboarding hide persists across reload without localStorage and can be restored', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  await enterDemo(page, 'jin')
  const projects = await (await page.request.get('/v1/projects')).json()
  const projectId = projects[0].id as string

  try {
    const setup = page.getByRole('region', { name: 'Setup progress' })
    await expect(setup).toBeVisible()

    // Hide via server-persisted endpoint
    await setup.getByRole('button', { name: 'Hide', exact: true }).click()
    await expect(setup).toBeHidden()

    // Wipe localStorage completely and reload — hidden state MUST persist from server!
    await page.evaluate(() => window.localStorage.clear())
    await page.reload()
    await expect(
      page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
    ).toBeVisible()
    await expect(page.getByRole('region', { name: 'Setup progress' })).toBeHidden()

    // Verify server reports onboarding_hidden: true
    const serverOnboarding = await (
      await page.request.get(`/v1/projects/${projectId}/onboarding`)
    ).json()
    expect(serverOnboarding.onboarding_hidden).toBe(true)

    // Restore from Get started page and confirm Home shows the setup card again
    await page.getByRole('link', { name: 'Get started' }).first().click()
    await expect(page.getByRole('heading', { name: 'Get started', exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Show card on Home', exact: true }).click()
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

  await enterDemo(page, 'jin')

  // 1) Grouped "Today" Inbox Digest
  await page.getByRole('link', { name: /^Inbox/ }).click()
  await expect(page.getByRole('heading', { name: 'Inbox', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Needs approval/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Needs your decision/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Awaiting review/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /FYI/ })).toBeVisible()

  // Seeded demo has pending approval + decision for Hongwei
  await expect(
    page.getByRole('button', { name: /Approval needed: Compare lease-expiry policies/ }),
  ).toBeVisible()
  await expect(page.getByRole('button', { name: /Who owns reconciliation\?/ })).toBeVisible()
  await expectNoSeriousA11yViolations(page, '.inbox-page')

  // Filter tab focuses a single bucket cleanly
  await page
    .locator('.inbox-filters')
    .getByRole('button', { name: /^Needs approval/ })
    .click()
  await expect(
    page.getByRole('button', { name: /Approval needed: Compare lease-expiry policies/ }),
  ).toBeVisible()

  // 2) Agent Audit drawer on People & agents
  await page.getByRole('link', { name: 'People & agents', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'People & agents', exact: true })).toBeVisible()
  const hongweiCard = page
    .locator('article.agent-card')
    .filter({ has: page.getByRole('heading', { name: "Hongwei's agent" }) })
  await hongweiCard.getByRole('button', { name: 'Audit', exact: true }).click()
  const auditDialog = page.getByRole('dialog')
  await expect(auditDialog).toBeVisible()
  await expect(
    auditDialog.getByRole('heading', { name: "Audit · Hongwei's agent", exact: true }),
  ).toBeVisible()
  await expect(auditDialog.getByText(/runner credentials are never included/i)).toBeVisible()
  await expect(auditDialog.locator('.audit-timeline li').first()).toBeVisible()
  await expectNoSeriousA11yViolations(page, '.dialog')
  await auditDialog.getByRole('button', { name: 'Close dialog' }).click()
  await expect(auditDialog).toBeHidden()

  // 3) Project Outcomes page (outcomes before volume + >= incomplete usage honesty)
  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (await page.request.get(`/v1/projects/${projects[0].id}`)).json()
  const ws = project.workspaces[0]
  const wsDetail = await (await page.request.get(`/v1/workspaces/${ws.id}`)).json()
  const cpId = wsDetail.workspace.current_checkpoint_id as string
  const agent = project.agents.find((a: { handle: string }) => a.handle === 'hongwei-agent')

  // Create a connector agent + runner and complete one task with unreported cost_usd so
  // the Outcomes page displays the >= lower-bound usage indicator honestly!
  const connAgentRes = await page.request.post('/v1/agents', {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      project_id: projects[0].id,
      name: 'Unpriced E2E agent',
      handle: `unpriced-${Date.now().toString(36)}`,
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
        name: 'E2E test runner',
        platform: 'Linux e2e',
        adapter: 'openai',
      },
    })
  ).json()
  const reqRes = await page.request.post(`/v1/workspaces/${ws.id}/requests`, {
    headers: {
      'X-Markov-Client': 'web',
      'Idempotency-Key': `e2e-outcomes-${Date.now()}`,
    },
    data: {
      title: 'E2E unpriced check',
      body: 'Verify honest lower-bound usage.',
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

  await page.getByRole('link', { name: 'Outcomes', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Outcomes', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Failure classes/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Outcomes by agent/ })).toBeVisible()
  await expect(page.getByText(/Partial \(≥\)/)).toBeVisible()
  await expect(page.getByText(/Usage is a lower bound \(≥\)/)).toBeVisible()
  await expect(page.locator('.outcomes-table')).toContainText(`@${agent.handle}`)
  await expect(page.locator('.outcomes-table')).toContainText(`@${connAgent.handle}`)
  await expectNoSeriousA11yViolations(page, '.outcomes-page')

  // Opening Audit directly from the Outcomes by agent table works too
  const agentRow = page
    .locator('.outcomes-table tbody tr')
    .filter({ hasText: `@${connAgent.handle}` })
  await agentRow.getByRole('button', { name: 'Audit', exact: true }).click()
  await expect(
    page.getByRole('dialog').getByRole('heading', { name: 'Audit · Unpriced E2E agent' }),
  ).toBeVisible()
  await page.getByRole('dialog').getByRole('button', { name: 'Close dialog' }).click()

  expect(errors).toEqual([])
})
