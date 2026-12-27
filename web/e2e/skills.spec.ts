import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

async function enterDemo(page: Page, persona = 'jin') {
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

async function seriousViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  return results.violations
    .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
    .map((violation) => ({ rule: violation.id, targets: violation.nodes.map((n) => n.target) }))
}

test('skills are versioned, bound by an agent owner, and frozen into a task', async ({
  page,
  browser,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error' && message.text().includes('Pattern attribute')) {
      errors.push(message.text())
    }
  })
  const handle = `units-${Date.now().toString(36)}`
  await enterDemo(page)
  await page.getByRole('link', { name: 'Skills', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Skills', exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'New skill', exact: true }).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByLabel('Name', { exact: true }).fill('Units convention')
  await dialog.getByLabel('Skill handle', { exact: true }).fill(handle)
  await dialog.getByRole('textbox', { name: 'SKILL.md' }).fill('Report times in seconds.')
  await dialog.getByRole('button', { name: 'Publish skill', exact: true }).click()
  const card = page.locator('.skill-card', { hasText: handle })
  await expect(card).toContainText('v1')

  await card.getByRole('button', { name: `Open ${handle}` }).click()
  dialog = page.getByRole('dialog')
  await expect(dialog.getByText('Report times in seconds.')).toBeVisible()
  expect(await seriousViolations(page)).toEqual([])
  await dialog.getByRole('button', { name: 'Publish a new version' }).click()
  const editor = page.getByRole('dialog').filter({ hasText: `New version of ${handle}` })
  // Cancel discards the edit; it never publishes it.
  await editor.getByRole('textbox', { name: 'SKILL.md' }).fill('A draft to discard.')
  await editor.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(editor).toHaveCount(0)
  await expect(page.getByRole('list', { name: 'Versions' }).getByRole('listitem')).toHaveCount(1)
  await dialog.getByRole('button', { name: 'Publish a new version' }).click()
  await editor
    .getByRole('textbox', { name: 'SKILL.md' })
    .fill('Report times in seconds and name the clock.')
  await editor.getByRole('button', { name: 'Publish version', exact: true }).click()
  await expect(page.getByRole('list', { name: 'Versions' }).getByRole('listitem')).toHaveCount(2)
  await page.keyboard.press('Escape')

  // Only the agent's owner binds; each task freezes the version it is given.
  await page.getByRole('link', { name: 'People & agents', exact: true }).click()
  const agentCard = page.locator('.agent-card', { hasText: '@hongwei-agent' })
  await agentCard.getByRole('button', { name: 'Skills', exact: true }).click()
  dialog = page.getByRole('dialog')
  await dialog.getByRole('checkbox', { name: new RegExp(handle) }).check()
  await dialog.getByRole('button', { name: 'Save skills', exact: true }).click()
  await expect(agentCard.getByLabel('Skills')).toContainText(`${handle} · latest`)

  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (await page.request.get(`/v1/projects/${projects[0].id}`)).json()
  const workspace = project.workspaces.find(
    (item: { title: string }) => item.title === 'Rethinking the task scheduler',
  )
  const agent = project.agents.find((item: { handle: string }) => item.handle === 'hongwei-agent')
  const created = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
    headers: { ...headers, 'Idempotency-Key': `skills-${handle}` },
    data: {
      title: 'Check the units',
      body: 'Check the units in the selected checkpoint.',
      checkpoint_id: workspace.current_checkpoint_id,
      target_kind: 'agent',
      target_id: agent.id,
      kind: 'analysis',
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
  const receipt = page
    .getByRole('dialog')
    .getByRole('region', { name: 'Skills frozen into this task' })
  await expect(receipt).toContainText(`${handle} v2`)
  await expect(receipt).toContainText("in the model's context")
  await expect(receipt).toContainText('not evidence that the agent followed it')

  // The person who reviewed the result can turn the review into the skill's next version.
  const current = await (await page.request.get(`/v1/tasks/${task.id}`)).json()
  const reviewed = await page.request.post(`/v1/tasks/${task.id}/review`, {
    headers: { ...headers, 'If-Match': String(current.version) },
    data: { status: 'changes_requested', note: 'Also give the timezone.', criteria: [] },
  })
  expect(reviewed.ok()).toBeTruthy()
  await page.reload()
  await page.getByRole('button', { name: 'Save your review as a skill' }).click()
  const choose = page.getByRole('dialog').filter({ hasText: 'Save this review as a skill' })
  await choose
    .getByLabel('Save as')
    .selectOption({ label: `A new version of Units convention (${handle})` })
  await choose.getByRole('button', { name: 'Continue' }).click()
  const fromReview = page.getByRole('dialog').filter({ hasText: `New version of ${handle}` })
  await expect(fromReview.getByRole('textbox', { name: 'SKILL.md' })).toHaveValue(
    /Also give the timezone\./,
  )
  expect(await seriousViolations(page)).toEqual([])
  await fromReview.getByRole('button', { name: 'Publish version', exact: true }).click()
  await expect(fromReview).toHaveCount(0)
  const skills = await (await page.request.get(`/v1/projects/${projects[0].id}/skills`)).json()
  const saved = skills.find((item: { handle: string }) => item.handle === handle)
  expect(saved.latest.sequence).toBe(3)
  expect(saved.latest.provenance.kind).toBe('review')
  expect(saved.latest.provenance.task_id).toBe(task.id)

  // A colleague reads the skill but cannot publish a version of it.
  const context = await browser.newContext()
  const colleague = await context.newPage()
  await enterDemo(colleague, 'maya')
  await colleague.getByRole('link', { name: 'Skills', exact: true }).click()
  await colleague
    .locator('.skill-card', { hasText: handle })
    .getByRole('button', { name: `Open ${handle}` })
    .click()
  await expect(colleague.getByRole('dialog').getByText('name the clock')).toBeVisible()
  await expect(colleague.getByRole('button', { name: 'Publish a new version' })).toHaveCount(0)
  await context.close()

  // Leave the shared demo agent as it was.
  const unbound = await page.request.put(`/v1/agents/${agent.id}/skills`, {
    headers,
    data: { bindings: [] },
  })
  expect(unbound.ok()).toBeTruthy()
  expect(errors).toEqual([])
})
