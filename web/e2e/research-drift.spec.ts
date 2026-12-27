import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

test('TaskDrawer DriftPanel renders research_publication_superseded and research_annotation_added accessibly', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  const projects = await (await page.request.get('/v1/projects')).json()
  const project = projects[0]
  const projectState = await (await page.request.get(`/v1/projects/${project.id}`)).json()
  const analyst = projectState.agents.find((a: { handle: string }) => a.handle === 'hongwei-agent')
  expect(analyst).toBeTruthy()

  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Research input drift E2E',
        goal: 'Verify superseded research publications and later figure annotations appear in DriftPanel.',
      },
    })
  ).json()

  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Initial study inputs',
        summary: 'Checkpoint for research drift E2E.',
        files: [{ path: 'study.md', content: 'Initial study notes.' }],
      },
    })
  ).json()
  const checkpoint = await (
    await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.draft.manifest_sha256 },
    })
  ).json()

  async function publish(key: string, title: string, content: object, previousId?: string) {
    const response = await page.request.post(
      `/v1/workspaces/${workspace.id}/research/publications`,
      {
        headers,
        data: {
          key,
          title,
          content,
          ...(previousId ? { previous_id: previousId } : {}),
        },
      },
    )
    expect(response.ok(), await response.text()).toBeTruthy()
    return response.json()
  }

  const contract = await publish('drift-contract', 'Drift test contract', {
    type: 'contract',
    plugin: 'manual-json-v1',
    description: 'Fixture contract for research drift browser testing.',
  })
  const problemV1 = await publish('dimensionless-study', 'Dimensionless decay v1', {
    type: 'problem',
    definition: { rate: 1 },
    unit_system: 'dimensionless',
    comparison_key: 'drift-e2e-v1',
  })
  const candidate = await publish('euler-candidate', 'Euler 10 steps', {
    type: 'candidate',
    problem_id: problemV1.id,
    method: 'explicit-euler',
    configuration: { steps: 10 },
  })
  const errorMetric = await publish('absolute-error', 'Absolute error', {
    type: 'metric',
    unit: '1',
    direction: 'minimize',
    definition: 'Absolute deviation',
    reference: 'Analytic reference',
  })
  const stepMetric = await publish('step-count', 'Step count', {
    type: 'metric',
    unit: 'steps',
    direction: 'minimize',
    definition: 'Integration steps',
    reference: 'Configuration',
  })
  const spec = await publish('fixed-spec', 'Fixed spec v1', {
    type: 'spec',
    contract_id: contract.id,
    problem_id: problemV1.id,
    candidate_id: candidate.id,
    metric_ids: [errorMetric.id, stepMetric.id],
    checkpoint_id: checkpoint.id,
    environment: { description: 'E2E fixture environment', sha256: '0'.repeat(64) },
  })

  const run = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/research/runs`, {
      headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
      data: { title: 'Coarse run', spec_id: spec.id },
    })
  ).json()
  const imported = await (
    await page.request.post(`/v1/research/runs/${run.id}/imports`, {
      headers: { ...headers, 'If-Match': String(run.version) },
      data: {
        origin: 'synthetic',
        reason: 'E2E fixture output',
        execution_status: 'completed',
        environment: spec.content.environment,
        raw_output: JSON.stringify({ metrics: { [stepMetric.id]: 10, [errorMetric.id]: 0.02 } }),
      },
    })
  ).json()
  const resultId = imported.result.id

  const figData = {
    key: 'drift-comparison',
    title: 'Numerical error–cost trade-off',
    result_ids: [resultId],
    x_metric_id: stepMetric.id,
    y_metric_id: errorMetric.id,
    include_unreviewed: true,
  }
  const figPreview = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/research/figures/preview`, {
      headers,
      data: figData,
    })
  ).json()
  const plot = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/research/figures`, {
      headers,
      data: { ...figData, manifest_sha256: figPreview.manifest_sha256 },
    })
  ).json()

  // Pre-freeze annotation should never be reported as drift.
  const preAnnotation = await (
    await page.request.post(`/v1/research/figures/${plot.id}/annotations`, {
      headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
      data: {
        body: 'Pre-freeze convergence note.',
        selection: { kind: 'points', result_ids: [resultId] },
      },
    })
  ).json()

  // Create a task that freezes the pre-freeze annotation, the figure, and problemV1.
  const created = await (
    await page.request.post(`/v1/research/annotations/${preAnnotation.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
      data: {
        title: 'Review convergence and problem definition',
        body: 'Assess whether the frozen problem definition matches the plotted point.',
        checkpoint_id: checkpoint.id,
        target_kind: 'agent',
        target_id: analyst.id,
        kind: 'analysis',
        research_publication_ids: [problemV1.id, resultId],
      },
    })
  ).json()
  const taskId = created.task.id

  await page.goto(`/explorations/${workspace.id}?task=${taskId}`)
  const drawer = page.getByRole('dialog', { name: 'The handoff, in detail.' })
  await expect(drawer).toBeVisible()
  await expect(drawer.getByRole('region', { name: 'Input drift' })).toHaveCount(0)

  // Publish v2 of the frozen problem AND a new post-freeze annotation on the frozen figure.
  const problemV2 = await publish(
    'dimensionless-study',
    'Dimensionless decay v2',
    {
      type: 'problem',
      definition: { rate: 2 },
      unit_system: 'dimensionless',
      comparison_key: 'drift-e2e-v2',
    },
    problemV1.id,
  )
  const postAnnotationResponse = await page.request.post(
    `/v1/research/figures/${plot.id}/annotations`,
    {
      headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
      data: {
        body: 'Private follow-up annotation body that should stay out of drift text.',
        selection: { kind: 'points', result_ids: [resultId] },
      },
    },
  )
  expect(postAnnotationResponse.ok(), await postAnnotationResponse.text()).toBeTruthy()

  // DriftPanel surfaces both material changes cleanly without mutating frozen inputs.
  await page.goto(`/explorations/${workspace.id}?task=${taskId}`)
  const refreshedDrawer = page.getByRole('dialog', { name: 'The handoff, in detail.' })
  const driftPanel = refreshedDrawer.getByRole('region', { name: 'Input drift' })
  await expect(driftPanel).toBeVisible()
  await expect(
    driftPanel.getByRole('heading', { name: 'Inputs changed after this task was frozen.' }),
  ).toBeVisible()
  await expect(driftPanel).toContainText('Material changes')
  await expect(driftPanel).toContainText(
    'Research problem “Dimensionless decay v2” (dimensionless-study) advanced from v1 to v2.',
  )
  await expect(driftPanel).toContainText(
    'Figure “Numerical error–cost trade-off” (v1) received 1 new annotation after this task was frozen.',
  )
  await expect(driftPanel).not.toContainText('Private follow-up annotation body')

  const accessibility = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((v) => ['serious', 'critical'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, nodes: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Wait for the embedded worker to finish the original task so Re-run becomes available.
  const rerunButton = driftPanel.getByRole('button', { name: 'Re-run on c1' })
  await expect(rerunButton).toBeVisible({ timeout: 15000 })
  await rerunButton.click()

  // NewRequestModal preserves research publications (advancing superseded refs) and annotation.
  const rerunModal = page.getByRole('dialog', { name: 'Make the next handoff clear.' })
  await expect(rerunModal).toBeVisible()
  const attached = rerunModal.getByRole('region', { name: 'Attached research inputs' })
  await expect(attached).toBeVisible()
  await expect(attached).toContainText('problem v2 (updated from v1) · Dimensionless decay v2')
  await expect(attached).toContainText('result v1')
  await expect(attached).toContainText('Figure annotation')

  const rerunAccessibility = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    rerunAccessibility.violations
      .filter((v) => ['serious', 'critical'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, nodes: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  await rerunModal.getByRole('button', { name: 'Hand off work' }).click()
  await expect(page).toHaveURL(/task=/)
  await expect.poll(() => new URL(page.url()).searchParams.get('task')).not.toBe(taskId)
  const rerunTaskId = new URL(page.url()).searchParams.get('task')!
  const rerunTask = await (await page.request.get(`/v1/tasks/${rerunTaskId}`)).json()
  expect(rerunTask.manifest.research_annotations).toHaveLength(1)
  expect(rerunTask.manifest.research_annotations[0].id).toBe(preAnnotation.id)
  const rerunRefIds = rerunTask.manifest.research_refs.map((r: { id: string }) => r.id)
  expect(rerunRefIds).toContain(problemV2.id)
  expect(rerunRefIds).not.toContain(problemV1.id)
  expect(rerunRefIds).toContain(resultId)
  expect(rerunRefIds).toContain(plot.id)
  expect(rerunTask.input_drift.material).toBe(false)
  expect(rerunTask.input_drift.items).toEqual([])

  // Clicking the superseded research link on the original task opens the v2 publication inspector.
  await page.goto(`/explorations/${workspace.id}?task=${taskId}`)
  const originalDrift = page
    .getByRole('dialog', { name: 'The handoff, in detail.' })
    .getByRole('region', { name: 'Input drift' })
  await originalDrift.getByRole('link', { name: /Dimensionless decay v2/ }).click()
  await expect(page).toHaveURL(new RegExp(`tab=research.*research=${problemV2.id}`))
  await expect(page.getByRole('dialog')).toContainText('Dimensionless decay v2')

  expect(errors).toEqual([])
})
