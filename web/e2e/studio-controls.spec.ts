import { expect, test, type Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

async function seriousViolations(page: Page, include: string) {
  const results = await new AxeBuilder({ page })
    .include(include)
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  return results.violations
    .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
    .map((violation) => ({ rule: violation.id, targets: violation.nodes.map((n) => n.target) }))
}

test('the plan owner approves, pauses, resumes and stops a campaign, then pauses and revokes its pairing', async ({
  page,
  browser,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const project = (await (await page.request.get('/v1/projects')).json())[0]
  const suffix = Date.now().toString(36)

  async function ok(response: Awaited<ReturnType<typeof page.request.post>>) {
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }
  // A compute agent of its own, so the shared demo agents keep their runners.
  const agent = await ok(
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name: 'Controls compute',
        handle: `controls-compute-${suffix}`,
        execution_mode: 'connector',
      },
    }),
  )
  const workspace = await ok(
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: { title: `Campaign controls ${suffix}`, goal: 'Exercise plan and pairing controls.' },
    }),
  )
  const draft = await ok(
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Inputs',
        summary: 'Browser fixture; nothing is executed.',
        files: [{ path: 'inputs.md', content: 'Selected inputs.' }],
      },
    }),
  )
  const checkpoint = await ok(
    await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.draft.manifest_sha256 },
    }),
  )
  const publish = async (key: string, content: object) =>
    ok(
      await page.request.post(`/v1/workspaces/${workspace.id}/research/publications`, {
        headers,
        data: { key, title: key, content },
      }),
    )
  const contract = await publish('contract', {
    type: 'contract',
    plugin: 'manual-json-v1',
    description: 'Fixture metrics for browser testing.',
  })
  const problem = await publish('problem', {
    type: 'problem',
    definition: { rate: 1 },
    unit_system: 'dimensionless',
    comparison_key: 'controls-fixture',
  })
  const candidate = await publish('candidate', {
    type: 'candidate',
    problem_id: problem.id,
    method: 'explicit-euler',
    configuration: { steps: 10 },
  })
  const metric = await publish('error', {
    type: 'metric',
    unit: '1',
    direction: 'minimize',
    definition: 'Absolute deviation',
    reference: 'Fixture reference',
  })
  const spec = await publish('spec', {
    type: 'spec',
    contract_id: contract.id,
    problem_id: problem.id,
    candidate_id: candidate.id,
    metric_ids: [metric.id],
    checkpoint_id: checkpoint.id,
    environment: { description: 'Browser fixture environment', sha256: '0'.repeat(64) },
  })
  for (const definition of [contract, problem, metric]) {
    await ok(
      await page.request.post(`/v1/research/publications/${definition.id}/confirm`, {
        headers,
        data: { sha256: definition.sha256, note: 'Confirmed for this browser fixture only.' },
      }),
    )
  }
  const enrollment = await ok(
    await page.request.post(`/v1/agents/${agent.id}/enrollments`, { headers }),
  )
  const runner = await ok(
    await page.request.post('/v1/runners/enroll', {
      headers,
      data: {
        enrollment_token: enrollment.enrollment_token,
        name: `Science runner ${suffix}`,
        platform: 'Linux test',
        adapter: 'science',
      },
    }),
  )
  const copy = await ok(
    await page.request.post('/v1/working-copies', {
      headers,
      data: { runner_id: runner.runner.id, opaque_ref: `copy-${suffix}`, label: 'Research copy' },
    }),
  )
  const scope = {
    workspace_id: workspace.id,
    working_copy_id: copy.id,
    actions: ['local_compute', 'publish_result'],
    expires_at: Date.now() / 1000 + 3600,
  }
  const preview = await ok(
    await page.request.post('/v1/pairings/preview', { headers, data: scope }),
  )
  const paired = await ok(
    await page.request.post('/v1/pairings', {
      headers,
      data: { ...scope, manifest_sha256: preview.manifest_sha256 },
    }),
  )
  await ok(
    await page.request.post(`/v1/workspaces/${workspace.id}/research/campaigns`, {
      headers,
      data: {
        title: 'Finite comparison',
        pairing_id: paired.id,
        runs: [{ spec_id: spec.id, estimates: { cpu_seconds: 1 } }],
        budget_limits: { cpu_seconds: 1 },
        expires_at: Date.now() / 1000 + 1800,
      },
    }),
  )

  await page.goto(`/explorations/${workspace.id}?tab=research&studio=runs`)
  const plan = page.locator('.research-campaign', { hasText: 'Finite comparison' })
  const status = plan.locator('.research-card-heading .badge')
  await expect(status).toHaveText('proposed')
  await plan.getByRole('button', { name: 'Review & approve plan' }).click()
  const approval = page.getByRole('dialog', { name: 'Approve this exact finite plan' })
  await expect(approval).toContainText(spec.id)
  expect(await seriousViolations(page, 'dialog[open]')).toEqual([])
  await approval.getByRole('button', { name: 'Approve exact plan' }).click()
  await expect(status).toHaveText('active')
  // The expanded manifest scrolls; it must be reachable by keyboard.
  await plan.getByText('Frozen action manifest').click()
  expect(await seriousViolations(page, '.research-campaign')).toEqual([])

  // A teammate sees the plan and the pairing, but none of their controls.
  const colleague = await browser.newContext()
  const jane = await colleague.newPage()
  await jane.goto('/')
  await jane.getByRole('button', { name: /Or join as Jane Doe/ }).click()
  await expect(
    jane.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  await jane.goto(`/explorations/${workspace.id}?tab=research&studio=runs`)
  const theirPlan = jane.locator('.research-campaign', { hasText: 'Finite comparison' })
  await expect(theirPlan.locator('.research-card-heading .badge')).toHaveText('active')
  await expect(
    theirPlan.getByRole('button', {
      name: /^(Review & approve plan|Pause new runs|Resume plan|Stop new runs|Stop plan)$/,
    }),
  ).toHaveCount(0)
  await jane.getByRole('tab', { name: /Compute & facilities/ }).click()
  const theirPairing = jane.locator('.research-pairing', { hasText: 'Research copy' })
  await expect(theirPairing).toContainText('active')
  await expect(theirPairing.getByRole('button', { name: /pairing/ })).toHaveCount(0)
  await colleague.close()

  await plan.getByRole('button', { name: 'Pause new runs' }).click()
  await expect(status).toHaveText('paused')
  await plan.getByRole('button', { name: 'Resume plan' }).click()
  await expect(status).toHaveText('active')
  await plan.getByRole('button', { name: 'Stop new runs' }).click()
  await expect(status).toHaveText('stopped')
  // Stopping changes only runs that have not started, and nothing can restart it.
  await expect(plan.getByRole('button', { name: /Pause new runs|Resume plan|Stop/ })).toHaveCount(0)

  await page.getByRole('tab', { name: /Compute & facilities/ }).click()
  const pairing = page.locator('.research-pairing', { hasText: 'Research copy' })
  await expect(pairing).toContainText('active')
  await pairing.getByRole('button', { name: 'Pause pairing' }).click()
  await expect(pairing).toContainText('Stop requested; endpoint acknowledgement pending.')
  await expect(pairing).toContainText('paused')
  await pairing.getByRole('button', { name: 'Resume pairing' }).click()
  await expect(pairing).toContainText('active')
  await expect(pairing).not.toContainText('Stop requested')
  await pairing.getByRole('button', { name: 'Revoke pairing' }).click()
  await expect(pairing).toContainText('revoked')
  await expect(pairing.getByRole('button', { name: /pairing/ })).toHaveCount(0)
  expect(errors).toEqual([])
})
