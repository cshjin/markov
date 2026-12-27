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

  await ledger.getByRole('button', { name: 'Disagree with obj-2' }).click()
  await ledger
    .getByLabel('Why you disagree with how obj-2 was handled')
    .fill('The draft does claim more than the checkpoint shows.')
  await ledger.getByRole('button', { name: 'Record disagreement' }).click()
  await expect(ledger.locator('.objection-dispute')).toContainText(
    'disagrees: The draft does claim more than the checkpoint shows.',
  )
  const accessibility = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
      .map((violation) => ({ rule: violation.id, targets: violation.nodes.map((n) => n.target) })),
  ).toEqual([])

  await page.goto(`/explorations/${workspace.id}?tab=brief`)
  await expect(
    page.getByRole('heading', { name: /Objections still open or disputed/ }),
  ).toBeVisible()
  await expect(page.getByText(`obj-2 on Challenge the recovery proposal ${suffix}`)).toBeVisible()
  expect(errors).toEqual([])
})
