import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

test('critique seats raise objections, the synthesis answers each, and people can disagree', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (await page.request.get(`/v1/projects/${projects[0].id}`)).json()
  const workspace = project.workspaces.find(
    (item: { title: string }) => item.title === 'Rethinking the task scheduler',
  )
  const agents = project.agents as { id: string; handle: string }[]
  const lead = agents.find((agent) => agent.handle === 'hongwei-agent')!
  const challenger = agents.find((agent) => agent.handle === 'maya-agent')!
  const suffix = Date.now().toString(36)
  const gapFinder = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.project.id,
        name: 'Gap finder',
        handle: `gaps-${suffix}`,
        execution_mode: 'hosted',
        policy: 'auto',
      },
    })
  ).json()
  const created = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
    headers: { ...headers, 'Idempotency-Key': `objections-${suffix}` },
    data: {
      title: `Challenge the recovery proposal ${suffix}`,
      body: 'Assess the recovery proposal and name what remains untested.',
      checkpoint_id: workspace.current_checkpoint_id,
      target_kind: 'agent',
      target_id: lead.id,
      kind: 'analysis',
      peer_agent_id: challenger.id,
      gap_finder_agent_id: gapFinder.id,
      acceptance_criteria: ['Name the failure cases that remain untested.'],
    },
  })
  expect(created.ok()).toBeTruthy()
  const { task } = await created.json()
  await expect
    .poll(async () => (await (await page.request.get(`/v1/tasks/${task.id}`)).json()).status, {
      timeout: 30000,
    })
    .toBe('succeeded')

  await page.goto(`/explorations/${workspace.id}?task=${task.id}`)
  const drawer = page.getByRole('dialog')
  const ledger = drawer.getByRole('region', {
    name: 'Objections and how the synthesis answered them',
  })
  await expect(ledger).toBeVisible()
  await expect(ledger.getByRole('listitem')).toHaveCount(3)
  await expect(ledger).toContainText('Addressed')
  await expect(ledger).toContainText('Rejected')
  await expect(ledger).toContainText('Open')
  await expect(ledger).toContainText('Gap-finder')
  // The gap-finder's blocker is still open, so it is called out before acceptance.
  await expect(ledger.locator('.warning-callout')).toContainText(
    '1 blocker is open or rejected: obj-3',
  )

  const disputeKeys: string[] = []
  let failOnce = true
  await page.route(`**/v1/tasks/${task.id}/objections/obj-2/disputes`, async (route) => {
    const key = route.request().headers()['idempotency-key'] ?? ''
    disputeKeys.push(key)
    if (failOnce) {
      failOnce = false
      await route.abort('failed')
      return
    }
    await route.continue()
  })

  await ledger.getByRole('button', { name: 'Disagree with obj-2' }).click()
  await ledger
    .getByLabel('Why you disagree with how obj-2 was handled')
    .fill('The draft does claim more than the checkpoint shows.')
  await ledger.getByRole('button', { name: 'Record disagreement' }).click()
  // Retry after a transient network error sends the exact same Idempotency-Key.
  await expect(ledger.getByRole('button', { name: 'Record disagreement' })).toBeEnabled()
  await ledger.getByRole('button', { name: 'Record disagreement' }).click()
  await expect(ledger.locator('.objection-dispute')).toContainText(
    'disagrees: The draft does claim more than the checkpoint shows.',
  )
  expect(disputeKeys).toHaveLength(2)
  expect(disputeKeys[0].length).toBeGreaterThanOrEqual(8)
  expect(disputeKeys[1]).toBe(disputeKeys[0])
  await page.unroute(`**/v1/tasks/${task.id}/objections/obj-2/disputes`)

  const accessibility = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
      .map((violation) => ({ rule: violation.id, targets: violation.nodes.map((n) => n.target) })),
  ).toEqual([])

  // A follow-up carries open & disputed objections in the drawer and drifts on later disputes.
  const followUpRes = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
    headers: { ...headers, 'Idempotency-Key': `objections-followup-${suffix}` },
    data: {
      title: `Address open objections ${suffix}`,
      body: 'Resolve the carried objections from the prior peer review.',
      checkpoint_id: workspace.current_checkpoint_id,
      target_kind: 'agent',
      target_id: lead.id,
      kind: 'analysis',
      source_task_id: task.id,
    },
  })
  expect(followUpRes.ok()).toBeTruthy()
  const { task: followUp } = await followUpRes.json()
  await expect
    .poll(async () => (await (await page.request.get(`/v1/tasks/${followUp.id}`)).json()).status, {
      timeout: 30000,
    })
    .toBe('succeeded')

  await page.goto(`/explorations/${workspace.id}?task=${followUp.id}`)
  const followUpDrawer = page.getByRole('dialog')
  const carried = followUpDrawer.getByRole('region', { name: 'Carried open objections (2)' })
  await expect(carried).toBeVisible()
  await expect(carried.getByRole('listitem')).toHaveCount(2)
  await expect(carried).toContainText('obj-2')
  await expect(carried).toContainText('Prior: Rejected')
  await expect(carried).toContainText(
    'Disputed: The draft does claim more than the checkpoint shows.',
  )
  await expect(carried).toContainText('obj-3')
  await expect(carried).toContainText('Prior: Open')
  await expect(followUpDrawer.getByRole('region', { name: 'Input drift' })).toHaveCount(0)

  // Recording a dispute on the source AFTER the follow-up froze causes material input drift.
  const lateDispute = await page.request.post(`/v1/tasks/${task.id}/objections/obj-1/disputes`, {
    headers: { ...headers, 'Idempotency-Key': `late-dispute-${suffix}` },
    data: { note: 'The quoted revision still omits lease expiry.' },
  })
  expect(lateDispute.ok()).toBeTruthy()
  const drift = followUpDrawer.getByRole('region', { name: 'Input drift' })
  await expect(drift).toBeVisible()
  await expect(
    drift.getByRole('heading', { name: 'Inputs changed after this task was frozen.' }),
  ).toBeVisible()
  await expect(drift.getByRole('listitem').filter({ hasText: 'obj-1' })).toContainText(
    '1 new disagreement on its addressed disposition',
  )

  const followUpAccessibility = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    followUpAccessibility.violations
      .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
      .map((violation) => ({ rule: violation.id, targets: violation.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Switching directly to the source task via the carried-objection link remounts TaskDrawer cleanly.
  await carried
    .getByRole('link', { name: /From task/ })
    .first()
    .click()
  const sourceDrawer = page.getByRole('dialog')
  await expect(
    sourceDrawer.getByRole('region', { name: 'Objections and how the synthesis answered them' }),
  ).toBeVisible()
  await expect(sourceDrawer.getByRole('button', { name: 'Disagree with obj-2' })).toBeVisible()

  await page.goto(`/explorations/${workspace.id}?tab=brief`)
  await expect(
    page.getByRole('heading', { name: /Objections still open or disputed/ }),
  ).toBeVisible()
  await expect(page.getByText(`obj-2 on Challenge the recovery proposal ${suffix}`)).toBeVisible()
  expect(errors).toEqual([])
})
