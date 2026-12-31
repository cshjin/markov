import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

async function setup(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const project = (await (await page.request.get('/v1/projects')).json())[0]
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Numerical research browser trial',
        goal: 'Compare fixed computations and directly discuss evidence.',
      },
    })
  ).json()
  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Numerical inputs',
        summary: 'Browser acceptance fixture; not a live facility result.',
        files: [{ path: 'example.md', content: 'Explicitly selected scientific inputs.' }],
      },
    })
  ).json()
  const checkpoint = await (
    await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.draft.manifest_sha256 },
    })
  ).json()
  async function publish(key: string, content: object) {
    const response = await page.request.post(
      `/v1/workspaces/${workspace.id}/research/publications`,
      { headers, data: { key, title: key, content } },
    )
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }
  const contract = await publish('manual-contract', {
    type: 'contract',
    plugin: 'manual-json-v1',
    description: 'Imported fixture metrics for browser testing.',
  })
  const problem = await publish('dimensionless-study', {
    type: 'problem',
    definition: { rate: 1 },
    unit_system: 'dimensionless',
    comparison_key: 'browser-fixture',
  })
  const candidate = await publish('Euler-candidate', {
    type: 'candidate',
    problem_id: problem.id,
    method: 'explicit-euler',
    configuration: { steps: 10 },
  })
  const error = await publish('Absolute-error', {
    type: 'metric',
    unit: '1',
    direction: 'minimize',
    definition: 'Absolute deviation',
    reference: 'Explicit fixture reference',
  })
  const steps = await publish('Step-count', {
    type: 'metric',
    unit: 'steps',
    direction: 'minimize',
    definition: 'Integration steps',
    reference: 'Fixture configuration',
  })
  const spec = await publish('fixed-spec', {
    type: 'spec',
    contract_id: contract.id,
    problem_id: problem.id,
    candidate_id: candidate.id,
    metric_ids: [error.id, steps.id],
    checkpoint_id: checkpoint.id,
    environment: { description: 'Browser fixture environment', sha256: '0'.repeat(64) },
  })
  for (const [name, cost, value] of [
    ['Coarse simulation', 10, 0.02],
    ['Fine simulation', 20, 0.01],
  ] as const) {
    const run = await (
      await page.request.post(`/v1/workspaces/${workspace.id}/research/runs`, {
        headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
        data: { title: name, spec_id: spec.id },
      })
    ).json()
    const imported = await page.request.post(`/v1/research/runs/${run.id}/imports`, {
      headers: { ...headers, 'If-Match': String(run.version) },
      data: {
        origin: 'synthetic',
        reason: 'Browser fixture, not real execution',
        execution_status: 'completed',
        environment: spec.content.environment,
        raw_output: JSON.stringify({ metrics: { [steps.id]: cost, [error.id]: value } }),
      },
    })
    expect(imported.ok(), await imported.text()).toBeTruthy()
  }
  await page.goto(`/explorations/${workspace.id}?tab=research`)
  return { workspace, checkpoint, error, steps }
}

test('two users discuss a traceable figure and hand a direct question to an agent', async ({
  page,
  browser,
}, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const { workspace, error, steps } = await setup(page)
  await page.getByRole('tab', { name: 'Runs & budgets' }).click()
  await expect(page.getByRole('columnheader', { name: 'Human review' })).toBeVisible()
  await expect(page.getByRole('rowheader', { name: /Coarse simulation/ })).toBeVisible()
  await expect(page.getByRole('rowheader', { name: /Fine simulation/ })).toBeVisible()
  await page.getByRole('tab', { name: 'Figures & discussion' }).click()
  await page.getByRole('button', { name: 'Create comparison' }).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByLabel('Figure title').fill('Numerical error–cost trade-off')
  await dialog.getByLabel('Figure key').fill('browser-comparison')
  await dialog.getByRole('checkbox', { name: /Coarse simulation/ }).check()
  await dialog.getByRole('checkbox', { name: /Fine simulation/ }).check()
  await dialog.getByLabel('X metric').selectOption(steps.id)
  await dialog.getByLabel('Y metric').selectOption(error.id)
  await dialog.getByRole('checkbox', { name: /Include validity-unconfirmed/ }).check()
  await dialog.getByRole('button', { name: 'Preview comparison' }).click()
  await dialog.getByRole('button', { name: 'Publish figure version' }).click()
  await expect(page.getByRole('heading', { name: 'Numerical error–cost trade-off' })).toBeVisible()
  const writes: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST') writes.push(request.url())
  })
  await page.getByText('Filter my view', { exact: true }).click()
  await page.getByLabel('Personal maximum Step-count').fill('15')
  await expect(
    page.getByText('Personal view · 1 of 2 published points', { exact: false }),
  ).toBeVisible()
  await page.getByLabel('Personal maximum Step-count').fill('')
  await page.getByLabel('Personal method filter').selectOption('explicit-euler')
  expect(writes).toEqual([])
  const accessibility = await new AxeBuilder({ page })
    .include('.research-studio')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((v) => ['serious', 'critical'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, nodes: v.nodes.map((n) => n.target) })),
  ).toEqual([])
  await page
    .locator('.research-figure')
    .screenshot({ path: testInfo.outputPath('studio-figure.png') })

  const colleague = await browser.newContext()
  const bob = await colleague.newPage()
  await bob.goto('/')
  await bob.getByRole('button', { name: /Or join as Jane Doe/ }).click()
  await expect(bob.getByRole('heading', { name: /Good (morning|afternoon|evening)/ })).toBeVisible()
  // An agent whose only runner computes cannot answer questions, so it is not offered.
  const project = (await (await bob.request.get('/v1/projects')).json())[0]
  const computeHandle = `jane-compute-${Date.now().toString(36)}`
  const compute = await (
    await bob.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name: 'Jane compute',
        handle: computeHandle,
        execution_mode: 'connector',
      },
    })
  ).json()
  const enrollment = await (
    await bob.request.post(`/v1/agents/${compute.id}/enrollments`, { headers })
  ).json()
  const enrolled = await bob.request.post('/v1/runners/enroll', {
    headers,
    data: {
      enrollment_token: enrollment.enrollment_token,
      name: 'Jane numerical runner',
      platform: 'Linux test',
      adapter: 'science',
    },
  })
  expect(enrolled.ok(), await enrolled.text()).toBeTruthy()
  await bob.goto(`/explorations/${workspace.id}?tab=research`)
  // With a published figure, the research view opens on the evidence.
  await expect(bob.getByRole('tab', { name: /Figures & discussion/ })).toHaveAttribute(
    'aria-selected',
    'true',
  )
  await bob
    .getByRole('button', { name: /^Select result/ })
    .first()
    .click()
  await bob
    .getByLabel('Scientific comment')
    .fill('Please check numerical convergence at this point.')
  await bob.getByRole('button', { name: 'Save annotation' }).click()
  await expect(bob.getByRole('region', { name: 'Figure discussion' })).toContainText(
    'Please check numerical convergence',
  )
  await bob.getByRole('button', { name: 'Request agent analysis' }).click()
  dialog = bob.getByRole('dialog')
  const addressed = dialog.getByLabel('Addressed agent')
  await expect(addressed.locator('option').first()).toBeAttached()
  await expect(addressed.locator('option', { hasText: `@${computeHandle}` })).toHaveCount(0)
  await dialog.getByLabel('Research request title').fill('Check the selected convergence evidence')
  await dialog.getByRole('button', { name: 'Send analysis request' }).click()
  await expect(bob).toHaveURL(/task=/)
  const taskId = new URL(bob.url()).searchParams.get('task')!
  const task = await (await bob.request.get(`/v1/tasks/${taskId}`)).json()
  expect(task.manifest.research_annotations).toHaveLength(1)
  expect(
    task.manifest.research_refs.some((r: { kind: string }) => r.kind === 'figure'),
  ).toBeTruthy()
  expect(task.operation).toBe('analyze')
  expect(
    await (await bob.request.get(`/v1/workspaces/${workspace.id}/research/runs`)).json(),
  ).toHaveLength(2)
  await colleague.close()
  await expect(page.getByRole('region', { name: 'Figure discussion' })).toContainText(
    'Please check numerical convergence',
  )
  expect(errors).toEqual([])
})

test('research publication form preserves a definition and mobile layout', async ({
  page,
}, testInfo) => {
  await setup(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Publish definition' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Version family key').fill('new-research-problem')
  await dialog.getByLabel('Definition title').fill('A bounded scientific problem')
  await dialog.getByLabel('Definition (validated JSON)').fill(
    JSON.stringify({
      type: 'problem',
      definition: { scale: 2 },
      unit_system: 'dimensionless',
      comparison_key: 'new-study',
    }),
  )
  await dialog.getByRole('button', { name: 'Publish definition' }).click()
  await page.getByRole('button', { name: /A bounded scientific problem/ }).click()
  await expect(page.getByRole('dialog')).toContainText('"scale": 2')
  await expect(page.getByRole('dialog')).toContainText('Scientific confirmation rationale')
  await page.screenshot({ path: testInfo.outputPath('studio-mobile-definition.png') })
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy()
})

test('offline writes fail visibly and are not replayed after reconnection', async ({ page }) => {
  const { workspace } = await setup(page)
  await page.getByRole('button', { name: 'Publish definition' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Version family key').fill('offline-proposal')
  await dialog.getByLabel('Definition title').fill('Explicit online retry only')
  await page.context().setOffline(true)
  await dialog.getByRole('button', { name: 'Publish definition' }).click()
  await expect(dialog.getByRole('alert')).toContainText('Cannot reach Markov')
  await page.context().setOffline(false)
  const publications = await (
    await page.request.get(`/v1/workspaces/${workspace.id}/research/publications`)
  ).json()
  expect(publications.some((p: { key: string }) => p.key === 'offline-proposal')).toBeFalsy()
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: 'Publish definition' }).click()
  await expect(page.getByRole('button', { name: /Explicit online retry only/ })).toBeVisible()
})
