import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

async function exploration(page: Page, executionMode: 'hosted' | 'connector') {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: projects[0].tenant_id, name: 'Traceable handoffs' },
    })
  ).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Evidence-centered exploration',
        goal: 'Keep the evidence and acceptance conditions attached.',
      },
    })
  ).json()
  const preview = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Selected proposal',
        summary: 'No experiment has run.',
        files: [{ path: 'proposal.md', content: 'Recovery needs explicit reconciliation.' }],
      },
    })
  ).json()
  const checkpoint = await (
    await page.request.post(`/v1/checkpoint-drafts/${preview.draft.id}/publish`, {
      headers,
      data: { manifest_sha256: preview.draft.manifest_sha256 },
    })
  ).json()
  const agent = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name: 'Recovery agent',
        handle: 'recovery-agent',
        execution_mode: executionMode,
      },
    })
  ).json()
  await page.goto(`/explorations/${workspace.id}`)
  await expect(page.getByRole('heading', { name: workspace.title, exact: true })).toBeVisible()
  return { workspace, checkpoint, agent }
}

test('criteria gate human acceptance and follow-ups retain exact result references', async ({
  page,
}, testInfo) => {
  const { workspace } = await exploration(page, 'hosted')
  const conditions = 'Cite the published proposal.\nState that no experiment was run.'
  await page.getByRole('button', { name: 'Ask an agent', exact: true }).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByLabel('Request title').fill('Assess recovery with clear conditions')
  await dialog.getByLabel('Goal & expected outcome').fill('Review the shared recovery proposal.')
  await dialog.getByLabel('Acceptance criteria (one per line)').fill(conditions)
  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  dialog = page.getByRole('dialog')
  await expect(dialog.getByText('Analysis only · no experiment run')).toBeVisible()
  const firstId = new URL(page.url()).searchParams.get('task')!
  await expect(dialog.getByRole('button', { name: 'Accept result', exact: true })).toBeDisabled()
  await dialog.getByLabel('Assessment for ac-1').selectOption('met')
  await dialog.getByLabel('Assessment for ac-2').selectOption('not_met')
  await dialog
    .getByLabel('Evidence or rationale for ac-2 (optional)')
    .fill('Clarify the scope of this fixture.')
  await dialog
    .getByLabel('Review note (optional)')
    .fill('Human judgment is separate from technical evidence.')
  await dialog.getByRole('button', { name: 'Request changes', exact: true }).click()
  await expect(dialog.getByText('Changes requested', { exact: true })).toBeVisible()
  await dialog.getByLabel('Assessment for ac-2').selectOption('met')
  await dialog
    .getByLabel('Evidence or rationale for ac-2 (optional)')
    .fill('The result explicitly says no experiment was executed.')
  await dialog.getByRole('button', { name: 'Accept result', exact: true }).click()
  await expect(dialog.getByText('Accepted', { exact: true })).toBeVisible()
  await dialog.getByText('Last human assessment', { exact: true }).click()
  await expect(
    dialog
      .getByRole('paragraph')
      .filter({ hasText: 'Human judgment is separate from technical evidence.' }),
  ).toBeVisible()
  const accessibility = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
      .map((violation) => ({
        rule: violation.id,
        targets: violation.nodes.map((node) => node.target),
      })),
  ).toEqual([])
  await page.screenshot({ path: testInfo.outputPath('handoff-assessment.png') })
  await dialog.getByRole('button', { name: 'Create a follow-up request' }).click()
  dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('Goal & expected outcome')).toHaveValue(
    'Review the shared recovery proposal.',
  )
  await expect(dialog.getByLabel('Acceptance criteria (one per line)')).toHaveValue(conditions)
  await expect(dialog.getByText(/will be included as a versioned input/)).toBeVisible()
  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  await expect(page).toHaveURL(new RegExp(`/explorations/${workspace.id}.*task=`))
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  const secondId = new URL(page.url()).searchParams.get('task')!
  expect(secondId).not.toBe(firstId)
  const second = await (await page.request.get(`/v1/tasks/${secondId}`)).json()
  expect(second.manifest.source_task_id).toBe(firstId)
  expect(second.manifest.prior_results[0].review_status).toBe('accepted')
  expect(second.manifest.prior_results[0].review.note).toBe(
    'Human judgment is separate from technical evidence.',
  )
  expect(
    second.manifest.inputs.some(
      (input: { source_task_id?: string }) => input.source_task_id === firstId,
    ),
  ).toBe(true)
  expect(second.result.trust).toBe('synthetic')
})

test('queued work explains its next step and nullable evidence renders on mobile', async ({
  page,
}, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const { workspace, checkpoint, agent } = await exploration(page, 'connector')
  const requested = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
    headers: { ...headers, 'Idempotency-Key': `null-metrics-${workspace.id}` },
    data: {
      title: 'A queued handoff',
      body: 'Use only the selected proposal.',
      checkpoint_id: checkpoint.id,
      target_kind: 'agent',
      target_id: agent.id,
      kind: 'analysis',
    },
  })
  expect(requested.ok()).toBeTruthy()
  const { task } = await requested.json()
  await page.goto(`/explorations/${workspace.id}?task=${task.id}`)
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('region', { name: 'Task readiness' })).toContainText(
    'No execution endpoint is registered for this task.',
  )
  await expect(dialog.getByRole('region', { name: 'Task readiness' })).toContainText(
    'enroll and start a compatible runner',
  )
  const enrollment = await (
    await page.request.post(`/v1/agents/${agent.id}/enrollments`, { headers })
  ).json()
  const endpoint = await (
    await page.request.post('/v1/runners/enroll', {
      headers,
      data: {
        enrollment_token: enrollment.enrollment_token,
        name: 'Browser fixture runner',
        platform: 'Test',
        adapter: 'openai',
      },
    })
  ).json()
  const runnerHeaders = { Authorization: `Bearer ${endpoint.token}` }
  const work = await (
    await page.request.post(`/v1/runners/${endpoint.runner.id}/claim`, { headers: runnerHeaders })
  ).json()
  const completed = await page.request.post(
    `/v1/tasks/${task.id}/attempts/${work.attempt.id}/result`,
    {
      headers: runnerHeaders,
      data: {
        epoch: work.attempt.epoch,
        input_manifest_sha256: work.context.manifest_sha256,
        result: {
          summary: 'A result with unreported metrics.',
          citations: ['proposal.md'],
          unknowns: [],
          evidence: {
            duration_seconds: null,
            cost_usd: null,
            input_tokens: null,
            output_tokens: null,
            exit_code: null,
          },
        },
      },
    },
  )
  expect(completed.ok()).toBeTruthy()
  await expect(dialog.getByText('A result with unreported metrics.', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Not reported', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Unknown', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Independent reproduction', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Not recorded', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Analysis only · no experiment run')).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: testInfo.outputPath('unknown-metrics-mobile.png') })
  expect(errors).toEqual([])
})

test('follow-ups require an available participant before and during editing', async ({ page }) => {
  const { workspace, checkpoint, agent } = await exploration(page, 'hosted')
  const created = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
    headers: { ...headers, 'Idempotency-Key': `paused-followup-${workspace.id}` },
    data: {
      title: 'A completed source task',
      body: 'Review the selected proposal.',
      checkpoint_id: checkpoint.id,
      target_kind: 'agent',
      target_id: agent.id,
      kind: 'analysis',
    },
  })
  expect(created.ok()).toBeTruthy()
  const { task } = await created.json()
  await page.goto(`/explorations/${workspace.id}?task=${task.id}`)
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  expect(
    (await page.request.patch(`/v1/agents/${agent.id}`, { headers, data: { paused: true } })).ok(),
  ).toBeTruthy()
  await page.reload()
  await page.getByRole('dialog').getByRole('button', { name: 'Create a follow-up request' }).click()
  const dialog = page.getByRole('dialog')
  const target = dialog.getByLabel('Ask an agent')
  const handoff = dialog.getByRole('button', { name: 'Hand off work' })
  await expect(target).toHaveValue('')
  await expect(handoff).toBeDisabled()
  await dialog.getByLabel('Request title').press('Enter')
  const state = await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json()
  expect(state.tasks).toHaveLength(1)

  const replacement = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: workspace.project_id,
        name: 'Replacement agent',
        handle: 'replacement-agent',
        execution_mode: 'hosted',
      },
    })
  ).json()
  // The follow-up dialog renders agents from the workspace payload; reload so the
  // newly created agent is in the audience, then reopen the dialog.
  await page.reload()
  await page.goto(`/explorations/${workspace.id}?task=${task.id}`)
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  await page.getByRole('dialog').getByRole('button', { name: 'Create a follow-up request' }).click()
  const dialog2 = page.getByRole('dialog')
  const target2 = dialog2.getByLabel('Ask an agent')
  const handoff2 = dialog2.getByRole('button', { name: 'Hand off work' })
  // The paused source agent is no longer selectable, so no option is preselected.
  await expect(target2).toHaveValue('')
  await expect(target2.locator(`option[value="${replacement.id}"]`)).toHaveCount(1, {
    timeout: 15000,
  })
  await expect(handoff2).toBeDisabled()
  await target2.selectOption(replacement.id)
  await expect(handoff2).toBeEnabled()
  expect(
    (
      await page.request.patch(`/v1/agents/${replacement.id}`, { headers, data: { paused: true } })
    ).ok(),
  ).toBeTruthy()
  // Pausing the selected agent removes it from the selectable set; the dialog
  // must clear the stale selection and disable handoff again.
  await expect(handoff2).toBeDisabled({ timeout: 5000 })
  expect(
    (
      await page.request.patch(`/v1/agents/${replacement.id}`, { headers, data: { paused: false } })
    ).ok(),
  ).toBeTruthy()
  await page.reload()
  await page.goto(`/explorations/${workspace.id}?task=${task.id}`)
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  await page.getByRole('dialog').getByRole('button', { name: 'Create a follow-up request' }).click()
  const dialog3 = page.getByRole('dialog')
  const target3 = dialog3.getByLabel('Ask an agent')
  const handoff3 = dialog3.getByRole('button', { name: 'Hand off work' })
  await target3.selectOption(replacement.id)
  await expect(handoff3).toBeEnabled()
  await handoff3.click()
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  const nextId = new URL(page.url()).searchParams.get('task')!
  expect(nextId).not.toBe(task.id)
  const next = await (await page.request.get(`/v1/tasks/${nextId}`)).json()
  expect(next.agent_id).toBe(replacement.id)
  expect(next.manifest.source_task_id).toBe(task.id)
})

test('input drift appears after publication and a re-run is only prefilled', async ({ page }) => {
  const { workspace } = await exploration(page, 'hosted')
  await page.getByRole('button', { name: 'Ask an agent', exact: true }).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByLabel('Request title').fill('Assess the recovery proposal')
  await dialog.getByLabel('Goal & expected outcome').fill('Review the shared recovery proposal.')
  await dialog.getByLabel('Acceptance criteria (one per line)').fill('Cite the published proposal.')
  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  dialog = page.getByRole('dialog')
  await expect(dialog.getByText('Analysis only · no experiment run')).toBeVisible()
  await expect(dialog.getByRole('region', { name: 'Input drift' })).toHaveCount(0)

  async function publish(title: string, files: { path: string; content: string }[]) {
    const preview = await (
      await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
        headers,
        data: { title, summary: 'Published after the result.', files },
      })
    ).json()
    return (
      await page.request.post(`/v1/checkpoint-drafts/${preview.draft.id}/publish`, {
        headers,
        data: { manifest_sha256: preview.draft.manifest_sha256 },
      })
    ).json()
  }

  // An unrelated publication is context, not a reason to re-run.
  await publish('Notes only', [
    { path: 'proposal.md', content: 'Recovery needs explicit reconciliation.' },
    { path: 'notes.md', content: 'Meeting notes.' },
  ])
  const drift = dialog.getByRole('region', { name: 'Input drift' })
  await expect(
    drift.getByRole('heading', { name: 'Newer shared state. Nothing material for this task.' }),
  ).toBeVisible()
  await expect(drift.getByRole('heading', { name: 'For context' })).toBeVisible()
  await expect(drift.getByRole('heading', { name: 'Material changes' })).toHaveCount(0)
  await expect(drift.getByText(/its files are unchanged in c2/)).toBeVisible()
  await expect(drift.getByRole('button', { name: /Re-run/ })).toHaveCount(0)

  // A colleague then changes the input the result was based on.
  const revised = await publish('Revised proposal', [
    { path: 'proposal.md', content: 'Recovery needs reconciliation and fencing.' },
  ])
  await expect(
    drift.getByRole('heading', { name: 'Inputs changed after this task was frozen.' }),
  ).toBeVisible()
  await expect(drift.getByRole('heading', { name: 'Material changes' })).toBeVisible()
  await expect(drift.getByRole('listitem').filter({ hasText: 'proposal.md' })).toContainText(
    'differs in c3',
  )
  await expect(
    drift.getByText('Nothing material had changed when this result was published.'),
  ).toBeVisible()
  const accessibility = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
      .map((violation) => ({
        rule: violation.id,
        targets: violation.nodes.map((node) => node.target),
      })),
  ).toEqual([])

  await drift.getByRole('button', { name: 'Re-run on c3' }).click()
  dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('Request title')).toHaveValue('Assess the recovery proposal')
  await expect(dialog.getByLabel('Goal & expected outcome')).toHaveValue(
    'Review the shared recovery proposal.',
  )
  await expect(dialog.getByLabel('Acceptance criteria (one per line)')).toHaveValue(
    'Cite the published proposal.',
  )
  await expect(dialog.getByLabel('Based on checkpoint')).toHaveValue(revised.id)
  await expect(dialog.getByText(/is not an input/)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const state = await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json()
  expect(state.tasks).toHaveLength(1)
})

test('a re-run keeps the collaboration pattern but only peers that can still take part', async ({
  page,
}) => {
  const { workspace, checkpoint, agent } = await exploration(page, 'hosted')
  const peers = []
  for (const [name, handle] of [
    ['Second look', 'second-look'],
    ['Third look', 'third-look'],
  ]) {
    peers.push(
      await (
        await page.request.post('/v1/agents', {
          headers,
          data: { project_id: workspace.project_id, name, handle, execution_mode: 'hosted' },
        })
      ).json(),
    )
  }
  const created = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
    headers: { ...headers, 'Idempotency-Key': `rerun-roundtable-${workspace.id}` },
    data: {
      title: 'Independent readings',
      body: 'Read the proposal independently.',
      checkpoint_id: checkpoint.id,
      target_kind: 'agent',
      target_id: agent.id,
      kind: 'analysis',
      roundtable_agent_ids: peers.map((peer) => peer.id),
    },
  })
  expect(created.ok()).toBeTruthy()
  const { task } = await created.json()
  await page.goto(`/explorations/${workspace.id}?task=${task.id}`)
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  const preview = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Revised proposal',
        summary: 'Changed after the roundtable.',
        files: [{ path: 'proposal.md', content: 'Recovery needs fencing too.' }],
      },
    })
  ).json()
  await page.request.post(`/v1/checkpoint-drafts/${preview.draft.id}/publish`, {
    headers,
    data: { manifest_sha256: preview.draft.manifest_sha256 },
  })
  expect(
    (
      await page.request.patch(`/v1/agents/${peers[1].id}`, { headers, data: { paused: true } })
    ).ok(),
  ).toBeTruthy()
  await page.reload()
  await page
    .getByRole('dialog')
    .getByRole('region', { name: 'Input drift' })
    .getByRole('button', { name: 'Re-run on c2' })
    .click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('radio', { name: 'Roundtable', exact: true })).toHaveAttribute(
    'aria-checked',
    'true',
  )
  await expect(dialog.getByRole('checkbox', { name: /@second-look/ })).toBeChecked()
  await expect(dialog.getByRole('checkbox', { name: /@third-look/ })).toHaveCount(0)
  await expect(dialog.getByText(/1\/3 selected/)).toBeVisible()
  // A pattern without any participant would silently run solo, so it cannot be sent.
  await dialog.getByRole('checkbox', { name: /@second-look/ }).uncheck()
  await expect(dialog.getByRole('button', { name: 'Hand off work' })).toBeDisabled()
  await expect(dialog.getByText('Choose an available agent for this pattern')).toBeVisible()
  await dialog.getByRole('checkbox', { name: /@second-look/ }).check()
  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  await expect(page).toHaveURL(new RegExp(`/explorations/${workspace.id}.*task=`))
  const rerunId = new URL(page.url()).searchParams.get('task')!
  expect(rerunId).not.toBe(task.id)
  const rerun = await (await page.request.get(`/v1/tasks/${rerunId}`)).json()
  expect(rerun.manifest.checkpoint.sequence).toBe(2)
  expect(rerun.manifest.roundtable.map((member: { id: string }) => member.id)).toEqual([
    peers[0].id,
  ])
  expect(rerun.manifest.source_task_id).toBeNull()
})

test('a re-run of a follow-up keeps its upstream result as an input', async ({ page }) => {
  const { workspace, checkpoint, agent } = await exploration(page, 'hosted')
  async function handoff(title: string, source?: string) {
    const created = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': `${title}-${workspace.id}` },
      data: {
        title,
        body: 'Review the selected proposal.',
        checkpoint_id: checkpoint.id,
        target_kind: 'agent',
        target_id: agent.id,
        kind: 'analysis',
        ...(source ? { source_task_id: source } : {}),
      },
    })
    expect(created.ok()).toBeTruthy()
    const { task } = await created.json()
    await expect
      .poll(async () => (await (await page.request.get(`/v1/tasks/${task.id}`)).json()).status)
      .toBe('succeeded')
    return task
  }
  const upstream = await handoff('Upstream analysis')
  const followup = await handoff('Follow-up analysis', upstream.id)
  const preview = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Revised proposal',
        summary: 'Changed after the follow-up.',
        files: [{ path: 'proposal.md', content: 'Recovery needs fencing too.' }],
      },
    })
  ).json()
  await page.request.post(`/v1/checkpoint-drafts/${preview.draft.id}/publish`, {
    headers,
    data: { manifest_sha256: preview.draft.manifest_sha256 },
  })
  await page.goto(`/explorations/${workspace.id}?task=${followup.id}`)
  await page
    .getByRole('dialog')
    .getByRole('region', { name: 'Input drift' })
    .getByRole('button', { name: 'Re-run on c2' })
    .click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('Request title')).toHaveValue('Follow-up analysis')
  await expect(
    dialog.getByText('The exact result of “Upstream analysis” will be included', { exact: false }),
  ).toBeVisible()
  await expect(dialog.getByText(/is not an input/)).toBeVisible()
})
