import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const headers = { 'X-Markov-Client': 'web' }

async function enter(page: Page, persona: 'jin' | 'maya' = 'jin') {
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

async function setup(page: Page, mode: 'hosted' | 'connector' = 'hosted') {
  await enter(page)
  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: projects[0].tenant_id, name: 'Fleet workflow project' },
    })
  ).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Fleet workflow exploration',
        goal: 'Share versioned results and bounded work.',
      },
    })
  ).json()
  const checkpoint = await publish(page, workspace.id)
  const agents = []
  for (const [handle, name] of [
    ['research-agent', 'Research agent'],
    ['review-agent', 'Review agent'],
  ]) {
    const agent = await (
      await page.request.post('/v1/agents', {
        headers,
        data: { project_id: project.id, name, handle, execution_mode: mode },
      })
    ).json()
    agents.push(agent)
  }
  return { project, workspace, checkpoint, agents }
}

async function publish(page: Page, workspaceId: string) {
  const draft = (
    await (
      await page.request.post(`/v1/workspaces/${workspaceId}/checkpoint-drafts`, {
        headers,
        data: {
          title: 'Fleet source',
          summary: 'Selected material, no experiment run.',
          files: [{ path: 'proposal.md', content: 'Lease loss requires explicit reconciliation.' }],
        },
      })
    ).json()
  ).draft
  const published = await page.request.post(`/v1/checkpoint-drafts/${draft.id}/publish`, {
    headers,
    data: { manifest_sha256: draft.manifest_sha256 },
  })
  expect(published.ok()).toBeTruthy()
  return published.json()
}

async function createFleet(page: Page, projectId: string, agentIds: string[]) {
  const fleet = await (
    await page.request.post('/v1/fleets', {
      headers,
      data: { project_id: projectId, handle: 'personal-fleet', name: 'Personal fleet' },
    })
  ).json()
  for (const agentId of agentIds)
    expect(
      (
        await page.request.post(`/v1/fleets/${fleet.id}/members`, {
          headers,
          data: { agent_id: agentId },
        })
      ).ok(),
    ).toBeTruthy()
  return fleet
}

async function delegate(
  page: Page,
  fleetId: string,
  workspaceId: string,
  checkpointId: string,
  agentId: string,
  title: string,
) {
  const response = await page.request.post(`/v1/fleets/${fleetId}/delegations`, {
    headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
    data: {
      workspace_id: workspaceId,
      checkpoint_id: checkpointId,
      items: [
        {
          target_agent_id: agentId,
          title,
          body: 'Review the published proposal.',
          kind: 'analysis',
        },
      ],
    },
  })
  expect(response.ok()).toBeTruthy()
  return (await response.json()).delegations[0].task
}

test('owner manages a fleet, fans out work and inspects frozen pool references', async ({
  page,
}, testInfo) => {
  const { project, workspace, checkpoint, agents } = await setup(page)
  await page.goto(`/explorations/${workspace.id}`)
  await page.getByRole('link', { name: 'Delegate via fleet', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Your agents. One shared effort.' })).toBeVisible()
  await page.getByRole('button', { name: 'Create fleet', exact: true }).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByLabel('Fleet name', { exact: true }).fill('Delivery reviewers')
  await dialog.getByLabel('Fleet @handle').fill('delivery-reviewers')
  await dialog
    .getByLabel('Fleet purpose')
    .fill('Review the selected checkpoint with independent identities.')
  await dialog.getByRole('button', { name: 'Create fleet', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Delivery reviewers', exact: true })).toBeVisible()
  const fleetId = new URL(page.url()).pathname.split('/').at(-1)!
  await expect(page.getByLabel('Fleet exploration')).toHaveValue(workspace.id)
  await expect(page.getByLabel('Pool checkpoint')).toHaveValue(checkpoint.id)
  for (const agent of agents) {
    await page.getByLabel('Add an agent to this fleet').selectOption(agent.id)
    await page.getByRole('button', { name: 'Add member', exact: true }).click()
    await expect(
      page
        .getByRole('region', { name: 'Fleet members', exact: true })
        .getByText(agent.name, { exact: true }),
    ).toBeVisible()
  }
  await page.getByRole('button', { name: 'Edit fleet' }).click()
  dialog = page.getByRole('dialog')
  await dialog.getByLabel('Maximum pooled results').fill('1')
  await dialog.getByRole('button', { name: 'Save fleet' }).click()
  await expect(dialog).toHaveCount(0)
  const saved = await (await page.request.get(`/v1/fleets/${fleetId}`)).json()
  expect(saved.delegation_policy).toEqual({ context_pool: { max_pool_items: 1 } })
  await page.getByLabel('Fleet exploration').selectOption(workspace.id)
  await expect(page.getByLabel('Pool checkpoint')).toHaveValue(checkpoint.id)
  await page.getByRole('button', { name: 'Delegate work' }).click()
  dialog = page.getByRole('dialog')
  for (const agent of agents)
    await dialog.getByRole('checkbox', { name: new RegExp(agent.handle) }).check()
  await dialog.getByLabel('Fleet request title').fill('Review in parallel')
  await dialog
    .getByLabel('Fleet goal & expected outcome')
    .fill('Identify the untested assumptions in the selected source.')
  await dialog.getByLabel('Fleet acceptance criteria (one per line)').fill('Cite proposal.md.')
  await dialog.getByRole('button', { name: 'Hand off to fleet' }).click()
  await expect(dialog.getByText(/2 handoff\(s\) recorded/)).toBeVisible()
  await dialog.getByRole('button', { name: 'Done', exact: true }).click()
  await expect(
    page
      .getByRole('region', { name: 'Fleet work and context' })
      .getByText('Completed', { exact: true }),
  ).toHaveCount(2)
  await expect(page.getByText('Pool omissions (1)', { exact: true })).toBeVisible()
  await page.getByText('Pool omissions (1)', { exact: true }).click()
  await expect(page.getByText(/fleet pool items/)).toBeVisible()
  const pool = await (
    await page.request.get(
      `/v1/fleets/${fleetId}/context-pool?workspace_id=${workspace.id}&checkpoint_id=${checkpoint.id}`,
    )
  ).json()
  expect(pool.artifacts).toHaveLength(1)
  await page.getByRole('button', { name: 'Delegate work' }).click()
  dialog = page.getByRole('dialog')
  await dialog.getByRole('checkbox', { name: /research-agent/ }).check()
  await dialog.getByLabel('Fleet request title').fill('Continue from the shared pool')
  await dialog
    .getByLabel('Fleet goal & expected outcome')
    .fill('Build on the earlier published review.')
  const response = page.waitForResponse(
    (item) =>
      item.url().endsWith(`/fleets/${fleetId}/delegations`) && item.request().method() === 'POST',
  )
  await dialog.getByRole('button', { name: 'Hand off to fleet' }).click()
  const next = (await (await response).json()).delegations[0].task
  await dialog.locator(`a[href*="task=${next.id}"]`).click()
  dialog = page.getByRole('dialog')
  await expect(
    dialog.getByRole('heading', { name: 'Fleet delegation and frozen context' }),
  ).toBeVisible()
  await expect(
    dialog.getByRole('heading', { name: 'Pool results frozen into this task' }),
  ).toBeVisible()
  const detail = await (await page.request.get(`/v1/tasks/${next.id}`)).json()
  expect(detail.manifest.source_task_id).toBeNull()
  expect(detail.manifest.fleet_pool_refs[0].artifact_id).toBe(pool.artifacts[0].id)
  expect(detail.manifest.fleet_pool_omitted).toHaveLength(1)
  await dialog.getByRole('link', { name: 'View fleet work and current pool' }).click()
  await page.getByRole('button', { name: 'Pause fleet', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Delegate work' })).toBeDisabled()
  await page.getByRole('button', { name: 'Resume fleet', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Delegate work' })).toBeEnabled()
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  const accessibility = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((item) => ['critical', 'serious'].includes(item.impact ?? ''))
      .map((item) => ({ rule: item.id, targets: item.nodes.map((node) => node.target) })),
  ).toEqual([])
  await page.screenshot({ path: testInfo.outputPath('fleet-mobile.png') })
  expect(
    (await (await page.request.get(`/v1/fleets?project_id=${project.id}`)).json()).length,
  ).toBe(1)
})

test('fleet readers cannot manage or retain newly restricted exploration content', async ({
  page,
  browser,
}) => {
  const { project, workspace, checkpoint, agents } = await setup(page, 'connector')
  const fleet = await createFleet(
    page,
    project.id,
    agents.map((agent) => agent.id),
  )
  const task = await delegate(
    page,
    fleet.id,
    workspace.id,
    checkpoint.id,
    agents[0].id,
    'Visible fleet work sentinel',
  )
  const privateWorkspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Private fleet scope sentinel',
        goal: 'Restricted work.',
        visibility: 'restricted',
      },
    })
  ).json()
  const invitation = await (
    await page.request.post(`/v1/projects/${project.id}/invitations`, { headers, data: {} })
  ).json()
  const context = await browser.newContext()
  const colleague = await context.newPage()
  await enter(colleague, 'maya')
  expect(
    (
      await colleague.request.post('/v1/invitations/accept', {
        headers,
        data: { token: invitation.token },
      })
    ).ok(),
  ).toBeTruthy()
  await colleague.goto(`/fleets/${fleet.id}?workspace=${workspace.id}&checkpoint=${checkpoint.id}`)
  await expect(
    colleague.getByRole('heading', { name: 'Personal fleet', exact: true }),
  ).toBeVisible()
  await expect(colleague.getByText(task.title, { exact: true })).toBeVisible()
  await expect(colleague.getByRole('button', { name: 'Edit fleet' })).toHaveCount(0)
  await expect(colleague.getByRole('button', { name: 'Delegate work' })).toHaveCount(0)
  await expect(colleague.getByLabel('Add an agent to this fleet')).toHaveCount(0)
  await expect(
    colleague.getByLabel('Fleet exploration').locator(`option[value="${privateWorkspace.id}"]`),
  ).toHaveCount(0)
  expect(
    (
      await colleague.request.patch(`/v1/fleets/${fleet.id}`, {
        headers: { ...headers, 'If-Match': String(fleet.version) },
        data: { name: 'Not the owner' },
      })
    ).status(),
  ).toBe(403)
  const current = (await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json())
    .workspace
  expect(
    (
      await page.request.patch(`/v1/workspaces/${workspace.id}`, {
        headers: { ...headers, 'If-Match': String(current.version) },
        data: { visibility: 'restricted', member_ids: [] },
      })
    ).ok(),
  ).toBeTruthy()
  await expect(colleague.getByText(task.title, { exact: true })).toHaveCount(0)
  await expect(colleague.getByLabel('Fleet exploration')).toHaveValue('')
  await expect(colleague.locator('body')).not.toContainText('Private fleet scope sentinel')
  expect(
    (
      await colleague.request.get(`/v1/fleets/${fleet.id}/tasks?workspace_id=${workspace.id}`)
    ).status(),
  ).toBe(404)
  await context.close()
})

test('fleet submission recovers validation errors and retries an unconfirmed batch exactly once', async ({
  page,
}) => {
  const { project, workspace, checkpoint, agents } = await setup(page, 'connector')
  const fleet = await createFleet(page, project.id, [agents[0].id])
  await page.goto(`/fleets/${fleet.id}?workspace=${workspace.id}&checkpoint=${checkpoint.id}`)
  await page.getByRole('button', { name: 'Delegate work' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('checkbox', { name: /research-agent/ }).check()
  await dialog.getByLabel('Fleet request title').fill('Retry-safe batch')
  await dialog.getByLabel('Fleet goal & expected outcome').fill('Review the selected source.')
  const criteria = dialog.getByLabel('Fleet acceptance criteria (one per line)')
  await criteria.fill('Same condition\nSame condition')
  await dialog.getByRole('button', { name: 'Hand off to fleet' }).click()
  await expect(dialog.getByRole('alert')).toContainText('distinct')
  await expect(criteria).toBeEnabled()
  await criteria.fill('Cite the selected source.')
  const requests: { key: string; body: string | null }[] = []
  await page.route(`**/v1/fleets/${fleet.id}/delegations`, async (route) => {
    requests.push({
      key: route.request().headers()['idempotency-key'],
      body: route.request().postData(),
    })
    if (requests.length === 1) {
      const result = await route.fetch()
      expect(result.ok()).toBeTruthy()
      await route.abort('connectionreset')
    } else await route.continue()
  })
  await dialog.getByRole('button', { name: 'Hand off to fleet' }).click()
  await expect(dialog.getByRole('status')).toContainText('Delivery is unconfirmed')
  await expect(criteria).toBeDisabled()
  await dialog.getByRole('button', { name: 'Retry same handoff' }).click()
  await expect(dialog.getByText(/1 handoff\(s\) recorded/)).toBeVisible()
  expect(requests).toHaveLength(2)
  expect(requests[1]).toEqual(requests[0])
  const tasks = await (
    await page.request.get(`/v1/fleets/${fleet.id}/tasks?workspace_id=${workspace.id}`)
  ).json()
  expect(tasks).toHaveLength(1)
})

test('agent-to-agent tasks show their actual actor and parent handoff', async ({ page }) => {
  const { project, workspace, checkpoint, agents } = await setup(page, 'connector')
  const fleet = await createFleet(
    page,
    project.id,
    agents.map((agent) => agent.id),
  )
  const parent = await delegate(
    page,
    fleet.id,
    workspace.id,
    checkpoint.id,
    agents[0].id,
    'Parent exploration',
  )
  const enrollment = await (
    await page.request.post(`/v1/agents/${agents[0].id}/enrollments`, { headers })
  ).json()
  const runner = await (
    await page.request.post('/v1/runners/enroll', {
      headers,
      data: {
        enrollment_token: enrollment.enrollment_token,
        name: 'Fixture runner',
        platform: 'Test',
        adapter: 'openai',
      },
    })
  ).json()
  const runnerHeaders = { Authorization: `Bearer ${runner.token}` }
  const claimed = await (
    await page.request.post(`/v1/runners/${runner.runner.id}/claim`, { headers: runnerHeaders })
  ).json()
  expect(claimed.task.id).toBe(parent.id)
  const child = await (
    await page.request.post(`/v1/tasks/${parent.id}/attempts/${claimed.attempt.id}/delegations`, {
      headers: { ...runnerHeaders, 'Idempotency-Key': crypto.randomUUID() },
      data: {
        epoch: claimed.attempt.epoch,
        target_agent_id: agents[1].id,
        kind: 'analysis',
        title: 'Peer judgment',
        body: 'Inspect the selected proposal.',
      },
    })
  ).json()
  await page.goto(`/explorations/${workspace.id}?task=${child.task.id}`)
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('Delegated by Research agent', { exact: true })).toBeVisible()
  await expect(dialog.getByText('On behalf of Hongwei Jin', { exact: true })).toBeVisible()
  await expect(
    dialog.getByRole('link', { name: `parent task ${parent.id.slice(0, 8)}` }),
  ).toHaveAttribute('href', `/explorations/${workspace.id}?task=${parent.id}`)
})

test('a fleet named experiment presents exact owner approval before any claim', async ({
  page,
}) => {
  const { project, workspace, checkpoint, agents } = await setup(page, 'connector')
  const fleet = await createFleet(page, project.id, [agents[0].id])
  const enrollment = await (
    await page.request.post(`/v1/agents/${agents[0].id}/enrollments`, { headers })
  ).json()
  const recipe = {
    id: 'recovery',
    name: 'Recovery check',
    argv: ['python', 'check.py'],
    workspace: '/example/selected-work',
    timeout_seconds: 30,
  }
  const runner = await (
    await page.request.post('/v1/runners/enroll', {
      headers,
      data: {
        enrollment_token: enrollment.enrollment_token,
        name: 'Recipe fixture endpoint',
        platform: 'Test',
        adapter: 'recipes',
        recipes: [recipe],
      },
    })
  ).json()
  await page.goto(`/fleets/${fleet.id}?workspace=${workspace.id}&checkpoint=${checkpoint.id}`)
  await page.getByRole('button', { name: 'Delegate work' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Fleet work type').selectOption('experiment')
  await dialog.getByRole('checkbox', { name: /research-agent/ }).check()
  await dialog.getByLabel('Fleet enrolled recipe').selectOption(`${runner.runner.id}:recovery`)
  await dialog.getByLabel('Fleet request title').fill('Run the enrolled recovery check')
  await dialog.getByLabel('Fleet goal & expected outcome').fill('Report the command and exit code.')
  const response = page.waitForResponse(
    (item) =>
      item.url().endsWith(`/fleets/${fleet.id}/delegations`) && item.request().method() === 'POST',
  )
  await dialog.getByRole('button', { name: 'Hand off to fleet' }).click()
  const task = (await (await response).json()).delegations[0].task
  expect(task.status).toBe('approval_required')
  const work = await (
    await page.request.post(`/v1/runners/${runner.runner.id}/claim`, {
      headers: { Authorization: `Bearer ${runner.token}` },
    })
  ).json()
  expect(work.task).toBeNull()
  await dialog.locator(`a[href*="task=${task.id}"]`).click()
  await expect(
    page.getByRole('dialog').getByText('EXACT ACTION MANIFEST', { exact: true }),
  ).toBeVisible()
  await expect(
    page.getByRole('dialog').getByRole('button', { name: 'Approve this action' }),
  ).toBeVisible()
  const detail = await (await page.request.get(`/v1/tasks/${task.id}`)).json()
  expect(detail.manifest.operation.recipe.argv).toEqual(recipe.argv)
  expect(detail.manifest.operation.recipe.workspace).toBe(recipe.workspace)
  expect(detail.approval.manifest_sha256).toBe(detail.manifest_sha256)
})
