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

test('suspend agent and project emergency stop dialogs, receipts, audit rendering, and WCAG 2.1 AA', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  const suffix = Date.now().toString(36)
  const handle = `ks${suffix}`

  // Register an isolated owner account & project so Emergency Stop never affects shared demo fixtures.
  const regRes = await page.request.post('/v1/auth/register', {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      email: `${handle}@example.org`,
      password: 'correct-horse-2026',
      name: 'Grace Hopper',
      handle,
      team_name: `Kill Switch Team ${suffix}`,
    },
  })
  expect(regRes.ok(), await regRes.text()).toBeTruthy()
  const me = await (await page.request.get('/v1/me')).json()
  const teamId = me.teams[0].id as string

  const projectRes = await page.request.post('/v1/projects', {
    headers: { 'X-Markov-Client': 'web' },
    data: { tenant_id: teamId, name: `Containment Lab ${suffix}` },
  })
  expect(projectRes.ok(), await projectRes.text()).toBeTruthy()
  const project = await projectRes.json()
  const projectId = project.id as string

  const wsRes = await page.request.post(`/v1/projects/${projectId}/workspaces`, {
    headers: { 'X-Markov-Client': 'web' },
    data: { title: 'Incident drill', goal: 'Exercise instant agent and project stops.' },
  })
  expect(wsRes.ok(), await wsRes.text()).toBeTruthy()
  const ws = await wsRes.json()

  const draftRes = await page.request.post(`/v1/workspaces/${ws.id}/checkpoint-drafts`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      title: 'Baseline c1',
      summary: 'Baseline snapshot for containment drill.',
      files: [{ path: 'plan.md', content: '# Containment\nVerify instant stops.\n' }],
    },
  })
  expect(draftRes.ok(), await draftRes.text()).toBeTruthy()
  const draft = (await draftRes.json()).draft
  const cpRes = await page.request.post(`/v1/checkpoint-drafts/${draft.id}/publish`, {
    headers: { 'X-Markov-Client': 'web' },
    data: { manifest_sha256: draft.manifest_sha256 },
  })
  expect(cpRes.ok(), await cpRes.text()).toBeTruthy()
  const cp = await cpRes.json()

  // Agent A (target for individual Suspend): connector + runner + queued task + standing rule
  const agentARes = await page.request.post('/v1/agents', {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      project_id: projectId,
      name: `Alpha Agent ${suffix}`,
      handle: `alpha-${suffix}`,
      execution_mode: 'connector',
      policy: 'auto',
    },
  })
  expect(agentARes.ok(), await agentARes.text()).toBeTruthy()
  const agentA = await agentARes.json()

  const enrA = await (
    await page.request.post(`/v1/agents/${agentA.id}/enrollments`, {
      headers: { 'X-Markov-Client': 'web' },
    })
  ).json()
  const runnerA = await (
    await page.request.post('/v1/runners/enroll', {
      headers: { 'X-Markov-Client': 'web' },
      data: {
        enrollment_token: enrA.enrollment_token,
        name: `Alpha runner ${suffix}`,
        platform: 'Linux e2e',
        adapter: 'openai',
      },
    })
  ).json()
  expect(runnerA.runner.id).toBeTruthy()

  const taskARes = await page.request.post(`/v1/workspaces/${ws.id}/requests`, {
    headers: { 'X-Markov-Client': 'web', 'Idempotency-Key': `ks-task-a-${suffix}` },
    data: {
      title: 'Alpha queued check',
      body: 'Analyze baseline plan.',
      checkpoint_id: cp.id,
      target_kind: 'agent',
      target_id: agentA.id,
      kind: 'analysis',
    },
  })
  expect(taskARes.ok(), await taskARes.text()).toBeTruthy()

  const ruleARes = await page.request.post(`/v1/workspaces/${ws.id}/standing-requests`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      trigger: { kind: 'checkpoint_published' },
      template: {
        title: 'Alpha standing check',
        body: 'Check next checkpoint.',
        target_id: agentA.id,
        kind: 'analysis',
      },
      max_firings: 3,
      lifetime_days: 7,
    },
  })
  expect(ruleARes.ok(), await ruleARes.text()).toBeTruthy()

  // Agent B (target for Project Emergency Stop): connector + runner + pairing + queued task + standing rule
  const agentBRes = await page.request.post('/v1/agents', {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      project_id: projectId,
      name: `Beta Agent ${suffix}`,
      handle: `beta-${suffix}`,
      execution_mode: 'connector',
      policy: 'auto',
    },
  })
  expect(agentBRes.ok(), await agentBRes.text()).toBeTruthy()
  const agentB = await agentBRes.json()

  const enrB = await (
    await page.request.post(`/v1/agents/${agentB.id}/enrollments`, {
      headers: { 'X-Markov-Client': 'web' },
    })
  ).json()
  const runnerB = await (
    await page.request.post('/v1/runners/enroll', {
      headers: { 'X-Markov-Client': 'web' },
      data: {
        enrollment_token: enrB.enrollment_token,
        name: `Beta runner ${suffix}`,
        platform: 'Linux e2e',
        adapter: 'openai',
      },
    })
  ).json()

  const copyRes = await page.request.post('/v1/working-copies', {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      runner_id: runnerB.runner.id,
      opaque_ref: `copy-${suffix}`,
      label: 'Beta research copy',
    },
  })
  expect(copyRes.ok(), await copyRes.text()).toBeTruthy()
  const copy = await copyRes.json()
  const pairingPayload = {
    workspace_id: ws.id,
    working_copy_id: copy.id,
    actions: ['analyze'],
    expires_at: Math.floor(Date.now() / 1000) + 3600,
  }
  const previewRes = await page.request.post('/v1/pairings/preview', {
    headers: { 'X-Markov-Client': 'web' },
    data: pairingPayload,
  })
  expect(previewRes.ok(), await previewRes.text()).toBeTruthy()
  const preview = await previewRes.json()
  const pairingRes = await page.request.post('/v1/pairings', {
    headers: { 'X-Markov-Client': 'web' },
    data: { ...pairingPayload, manifest_sha256: preview.manifest_sha256 },
  })
  expect(pairingRes.ok(), await pairingRes.text()).toBeTruthy()

  const taskBRes = await page.request.post(`/v1/workspaces/${ws.id}/requests`, {
    headers: { 'X-Markov-Client': 'web', 'Idempotency-Key': `ks-task-b-${suffix}` },
    data: {
      title: 'Beta queued check',
      body: 'Analyze baseline plan for Beta.',
      checkpoint_id: cp.id,
      target_kind: 'agent',
      target_id: agentB.id,
      kind: 'analysis',
    },
  })
  expect(taskBRes.ok(), await taskBRes.text()).toBeTruthy()

  const ruleBRes = await page.request.post(`/v1/workspaces/${ws.id}/standing-requests`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      trigger: { kind: 'checkpoint_published' },
      template: {
        title: 'Beta standing check',
        body: 'Check next checkpoint for Beta.',
        target_id: agentB.id,
        kind: 'analysis',
      },
      max_firings: 3,
      lifetime_days: 7,
    },
  })
  expect(ruleBRes.ok(), await ruleBRes.text()).toBeTruthy()

  // Navigate to People & agents page
  await page.goto('/team')
  await expect(page.getByRole('heading', { name: 'People & agents', exact: true })).toBeVisible()
  await expectNoSeriousA11yViolations(page, '.team-page')

  // 1) Suspend Alpha Agent via confirmation dialog
  const alphaCard = page
    .locator('article.agent-card')
    .filter({ has: page.getByRole('heading', { name: `Alpha Agent ${suffix}` }) })
  await alphaCard.getByRole('button', { name: 'Suspend', exact: true }).click()

  const suspendDialog = page.getByRole('dialog')
  await expect(suspendDialog).toBeVisible()
  await expect(
    suspendDialog.getByRole('heading', { name: `Suspend Alpha Agent ${suffix}`, exact: true }),
  ).toBeVisible()
  await expect(
    suspendDialog.getByText(/Revokes all non-revoked external runner credentials/i),
  ).toBeVisible()
  await expect(
    suspendDialog.getByText(/external HPC\/facility jobs \(such as Slurm jobs\)/i),
  ).toBeVisible()
  await expect(suspendDialog.getByRole('button', { name: 'Suspend agent' })).toBeDisabled()
  await expectNoSeriousA11yViolations(page, '.dialog')

  const suspendReason = 'Unexpected output loop during drill'
  await suspendDialog.getByLabel('Audit reason').fill(suspendReason)
  await expect(suspendDialog.getByRole('button', { name: 'Suspend agent' })).toBeEnabled()

  const suspendPost = page.waitForResponse(
    (res) =>
      res.url().includes(`/v1/agents/${agentA.id}/suspend`) &&
      res.request().method() === 'POST' &&
      res.ok(),
  )
  await suspendDialog.getByRole('button', { name: 'Suspend agent' }).click()
  await suspendPost

  // Verify structured suspension receipt
  await expect(
    suspendDialog.getByRole('heading', { name: `Suspended Alpha Agent ${suffix}`, exact: true }),
  ).toBeVisible()
  const agentReceipt = suspendDialog.getByLabel('Agent suspension receipt')
  await expect(agentReceipt).toContainText('Runners revoked')
  await expect(agentReceipt).toContainText('Tasks cancelled')
  await expect(agentReceipt).toContainText('Standing requests paused')
  await expect(suspendDialog.getByText(suspendReason)).toBeVisible()
  await expectNoSeriousA11yViolations(page, '.dialog')

  // Open Audit drawer directly from the receipt and verify agent.suspended renders clearly
  await suspendDialog.getByRole('button', { name: 'View audit timeline', exact: true }).click()
  const auditDialog = page.getByRole('dialog')
  await expect(
    auditDialog.getByRole('heading', { name: `Audit · Alpha Agent ${suffix}`, exact: true }),
  ).toBeVisible()
  const suspendedEntry = auditDialog
    .locator('.audit-entry-governance')
    .filter({ hasText: 'agent.suspended' })
    .first()
  await expect(suspendedEntry).toBeVisible()
  await expect(suspendedEntry).toContainText(suspendReason)
  await expect(suspendedEntry).toContainText('Runners revoked: 1')
  // Project-scoped event carries only project-level refs; workspace-scoped task.cancelled appears separately
  await expect(suspendedEntry).not.toContainText('Tasks cancelled')
  await expect(auditDialog.locator('.audit-timeline')).toContainText('task.cancelled')
  await expectNoSeriousA11yViolations(page, '.dialog')
  await auditDialog.getByRole('button', { name: 'Close dialog' }).click()
  await expect(auditDialog).toBeHidden()

  // Agent card now reflects Paused status
  await expect(alphaCard.locator('.agent-connection')).toHaveText('Paused')

  // 2) Trigger Project Emergency Stop from the header
  await page.getByRole('button', { name: 'Emergency stop', exact: true }).click()
  const killDialog = page.getByRole('dialog')
  await expect(killDialog).toBeVisible()
  await expect(
    killDialog.getByRole('heading', { name: 'Project emergency stop', exact: true }),
  ).toBeVisible()
  await expect(
    killDialog.getByText(/Pauses all active MarkovStudio working-copy pairings/i),
  ).toBeVisible()
  await expect(
    killDialog.getByText(/external HPC\/facility jobs \(such as Slurm jobs\)/i),
  ).toBeVisible()
  await expect(killDialog.getByRole('button', { name: 'Activate emergency stop' })).toBeDisabled()
  await expectNoSeriousA11yViolations(page, '.dialog')

  const killReason = 'Full containment drill across project'
  await killDialog.getByLabel('Audit reason').fill(killReason)
  const killPost = page.waitForResponse(
    (res) =>
      res.url().includes(`/v1/projects/${projectId}/kill-switch`) &&
      res.request().method() === 'POST' &&
      res.ok(),
  )
  await killDialog.getByRole('button', { name: 'Activate emergency stop' }).click()
  await killPost

  // Verify full project kill-switch receipt
  await expect(
    killDialog.getByRole('heading', { name: 'Emergency stop activated', exact: true }),
  ).toBeVisible()
  const projectReceipt = killDialog.getByLabel('Emergency stop receipt')
  await expect(projectReceipt).toContainText('Agents paused')
  await expect(projectReceipt).toContainText('Pairings paused')
  await expect(killDialog.getByText(killReason)).toBeVisible()
  await expectNoSeriousA11yViolations(page, '.dialog')
  await killDialog.getByRole('button', { name: 'Done', exact: true }).click()
  await expect(killDialog).toBeHidden()

  // Beta Agent card is now Paused and its Audit drawer renders project.kill_switch_activated clearly
  const betaCard = page
    .locator('article.agent-card')
    .filter({ has: page.getByRole('heading', { name: `Beta Agent ${suffix}` }) })
  await expect(betaCard.locator('.agent-connection')).toHaveText('Paused')
  await betaCard.getByRole('button', { name: 'Audit', exact: true }).click()
  const betaAudit = page.getByRole('dialog')
  const ksEntry = betaAudit
    .locator('.audit-entry-governance')
    .filter({ hasText: 'project.kill_switch_activated' })
    .first()
  await expect(ksEntry).toBeVisible()
  await expect(ksEntry).toContainText(killReason)
  await expect(ksEntry).toContainText('Agents paused: 1')
  await expect(ksEntry).toContainText('Runners revoked: 1')
  await expect(ksEntry).not.toContainText('Pairings paused')
  await expectNoSeriousA11yViolations(page, '.dialog')
  await betaAudit.getByRole('button', { name: 'Close dialog' }).click()

  expect(errors).toEqual([])
})

test('ordinary collaborator sees Suspend only on own agent and never sees Emergency stop', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  await enterDemo(page, 'jane')
  await page.getByRole('link', { name: 'People & agents', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'People & agents', exact: true })).toBeVisible()

  // Jane is a non-owner collaborator -> Emergency stop header button MUST NOT be shown
  await expect(page.getByRole('button', { name: 'Emergency stop', exact: true })).toBeHidden()

  // Jane sees Suspend on her own agent, NOT on John's agent
  const janeCard = page
    .locator('article.agent-card')
    .filter({ has: page.getByRole('heading', { name: "Jane's agent" }) })
  const jinCard = page
    .locator('article.agent-card')
    .filter({ has: page.getByRole('heading', { name: "John's agent" }) })
  await expect(janeCard.getByRole('button', { name: 'Suspend', exact: true })).toBeVisible()
  await expect(jinCard.getByRole('button', { name: 'Suspend', exact: true })).toBeHidden()

  await expectNoSeriousA11yViolations(page, '.team-page')
  expect(errors).toEqual([])
})
